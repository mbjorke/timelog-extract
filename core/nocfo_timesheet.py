"""Timesheet PDF generation and attachment wiring for NoCFO sales-invoice drafts.

Verified against NoCFO's production OpenAPI spec (``https://api-prd.nocfo.io/openapi``):
1. Upload the PDF via ``POST /v1/business/{business}/file_upload/`` (multipart,
   returning ``AttachmentInstance.id``).
2. Read the live draft immediately before linking via
   ``GET /v1/invoicing/{business}/invoice/{invoice_id}/`` (returning
   ``Invoice.attachments`` and ``Invoice.status``). NoCFO's OpenAPI spec does
   not expose ``ETag`` / ``If-Match`` conditional update headers or an
   append-only attachment endpoint, so reading live state right before ``PATCH``
   prevents an idempotent replay of ``POST`` from overwriting attachments added
   in NoCFO since the original create.
3. Link the merged list via ``PATCH /v1/invoicing/{business}/invoice/{invoice_id}/``
   with ``{"attachments": [...]}`` (``PatchedInvoiceRequest.attachments``), then
   verify the ``PATCH`` response still contains every merged ID.

Because draft creation runs first and records ``created`` in ``nocfo_oplog.jsonl``
immediately, any failure here returns a clear partial-success warning naming the
created draft ID — draft creation is never retried.
"""

from __future__ import annotations

import io
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from html import escape as html_escape
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from core.nocfo_client import (
    NocfoCredentials,
    attach_files_to_draft_invoice,
    get_draft_invoice,
    redact_credentials,
    upload_file,
)
from core.nocfo_invoice import DraftInvoice

TIMESHEET_CONTENT_TYPE = "application/pdf"
TIMESHEET_FORMAT = "pdf"
_SLUG_MAX_LEN = 60
_PDF_IMPORT_ERROR = (
    "Timesheet PDF generation requires reportlab. Install with: python3 -m pip install reportlab"
)


@dataclass(frozen=True)
class TimesheetAttachmentSpec:
    filename: str
    format: str
    content_type: str
    row_count: int
    total_hours: float
    projects: Tuple[str, ...]
    date_from: str
    date_to: str
    customer_name: str = ""

    def summary_line(self) -> str:
        row_word = "row" if self.row_count == 1 else "rows"
        return f"{self.filename} ({self.format.upper()}, {self.row_count} {row_word}, {self.total_hours:.2f} h)"

    def to_dict(
        self,
        *,
        status: str,
        attachment_id: Optional[int] = None,
        error: Optional[str] = None,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "filename": self.filename,
            "format": self.format,
            "contentType": self.content_type,
            "rowCount": self.row_count,
            "totalHours": self.total_hours,
            "projects": list(self.projects),
            "status": status,
        }
        if attachment_id is not None:
            payload["attachmentId"] = attachment_id
        if error:
            payload["error"] = error
        return payload


@dataclass(frozen=True)
class TimesheetAttachResult:
    spec: TimesheetAttachmentSpec
    status: str  # attached | failed | skipped
    attachment_id: Optional[int] = None
    error: Optional[str] = None
    warning: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return self.spec.to_dict(
            status=self.status,
            attachment_id=self.attachment_id,
            error=self.error,
        )


def _slugify(raw: str) -> str:
    normalized = unicodedata.normalize("NFKD", raw).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", normalized).strip("-").lower()
    return slug[:_SLUG_MAX_LEN].rstrip("-")


def _period_token(date_from: str, date_to: str) -> str:
    try:
        start = date.fromisoformat(date_from)
        end = date.fromisoformat(date_to)
    except ValueError:
        return f"{date_from}_{date_to}"
    if start.isocalendar()[:2] == end.isocalendar()[:2]:
        iso_year, iso_week, _ = start.isocalendar()
        return f"{iso_year}-W{iso_week:02d}"
    return f"{date_from}_{date_to}"


def _resolved_customer_label(draft: DraftInvoice, customer_name: Optional[str]) -> str:
    candidate = (customer_name or "").strip() or (draft.customer_name or "").strip()
    if candidate:
        return candidate
    projects = sorted({row.project for row, _ in draft.rows})
    if len(projects) == 1:
        return projects[0]
    return ""


def build_timesheet_spec(
    draft: DraftInvoice,
    *,
    customer_name: Optional[str] = None,
) -> TimesheetAttachmentSpec:
    """Build deterministic attachment metadata for one draft invoice."""
    projects = tuple(sorted({row.project for row, _ in draft.rows}))
    label = _resolved_customer_label(draft, customer_name)
    slug = _slugify(label) or f"contact-{draft.contact_id}"
    period = _period_token(draft.date_from, draft.date_to)
    filename = f"timesheet-{period}-{slug}.pdf"
    return TimesheetAttachmentSpec(
        filename=filename,
        format=TIMESHEET_FORMAT,
        content_type=TIMESHEET_CONTENT_TYPE,
        row_count=len(draft.rows),
        total_hours=draft.total_hours,
        projects=projects,
        date_from=draft.date_from,
        date_to=draft.date_to,
        customer_name=label,
    )


def render_timesheet_pdf_bytes(
    draft: DraftInvoice,
    *,
    customer_name: Optional[str] = None,
) -> bytes:
    """Render a clean A4 timesheet PDF in memory matching the draft's approved rows."""
    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.lib.units import inch
        from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    except ImportError as exc:
        raise RuntimeError(_PDF_IMPORT_ERROR) from exc

    spec = build_timesheet_spec(draft, customer_name=customer_name)
    buf = io.BytesIO()
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "TimesheetTitle",
        parent=styles["Heading1"],
        fontName="Helvetica-Bold",
        fontSize=16,
        leading=20,
        spaceAfter=10,
    )
    heading_style = ParagraphStyle(
        "TimesheetHeading",
        parent=styles["Heading2"],
        fontName="Helvetica-Bold",
        fontSize=11,
        leading=15,
        spaceBefore=12,
        spaceAfter=6,
    )
    body_style = ParagraphStyle(
        "TimesheetBody",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=10,
        leading=14,
    )

    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        rightMargin=54,
        leftMargin=54,
        topMargin=54,
        bottomMargin=54,
        title=f"Timesheet {spec.date_from} - {spec.date_to}",
        author="Gittan",
    )

    customer_display = spec.customer_name or f"NoCFO contact #{draft.contact_id}"
    projects_display = ", ".join(spec.projects) if spec.projects else "—"
    row_word = "row" if spec.row_count == 1 else "rows"

    elements: List[Any] = [
        Paragraph("Timesheet report", title_style),
        Paragraph(f"<b>Customer:</b> {html_escape(customer_display)}", body_style),
        Paragraph(
            f"<b>Period:</b> {html_escape(draft.date_from)} to {html_escape(draft.date_to)}",
            body_style,
        ),
        Paragraph(f"<b>Invoicing date:</b> {html_escape(draft.invoicing_date)}", body_style),
        Paragraph(f"<b>Projects:</b> {html_escape(projects_display)}", body_style),
        Paragraph(
            f"<b>Approved total:</b> {draft.total_hours:.2f} hours ({spec.row_count} {row_word})",
            body_style,
        ),
        Paragraph(
            "<i>Generated from confirmed reported time in Gittan. Matches the attached invoice draft rows.</i>",
            body_style,
        ),
        Spacer(1, 12),
    ]

    hours_by_project: Dict[str, float] = defaultdict(float)
    for row, _ in draft.rows:
        hours_by_project[row.project] = round(hours_by_project[row.project] + row.hours, 2)

    project_rows = [
        [
            Paragraph("<b>Project</b>", body_style),
            Paragraph("<b>Approved hours</b>", body_style),
        ]
    ]
    for project_name in sorted(hours_by_project):
        project_rows.append(
            [
                Paragraph(html_escape(project_name), body_style),
                Paragraph(f"{hours_by_project[project_name]:.2f} h", body_style),
            ]
        )
    project_rows.append(
        [
            Paragraph("<b>Total</b>", body_style),
            Paragraph(f"<b>{draft.total_hours:.2f} h</b>", body_style),
        ]
    )

    project_table = Table(project_rows, colWidths=[4.8 * inch, 1.3 * inch])
    project_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F3F4F6")),
                ("ALIGN", (1, 0), (1, -1), "RIGHT"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LINEBELOW", (0, 0), (-1, -2), 0.4, colors.lightgrey),
                ("LINEABOVE", (0, -1), (-1, -1), 0.9, colors.black),
                ("TOPPADDING", (0, 0), (-1, -1), 7),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
            ]
        )
    )
    elements.append(Paragraph("Summary by project", heading_style))
    elements.append(project_table)
    elements.append(Spacer(1, 14))

    daily_rows = [
        [
            Paragraph("<b>Date</b>", body_style),
            Paragraph("<b>Project</b>", body_style),
            Paragraph("<b>Hours</b>", body_style),
        ]
    ]
    for row, _ in sorted(draft.rows, key=lambda pair: (pair[0].day, pair[0].project)):
        daily_rows.append(
            [
                Paragraph(html_escape(row.day), body_style),
                Paragraph(html_escape(row.project), body_style),
                Paragraph(f"{row.hours:.2f} h", body_style),
            ]
        )
    daily_rows.append(
        [
            Paragraph("<b>Total</b>", body_style),
            Paragraph("", body_style),
            Paragraph(f"<b>{draft.total_hours:.2f} h</b>", body_style),
        ]
    )

    daily_table = Table(daily_rows, colWidths=[1.3 * inch, 3.5 * inch, 1.3 * inch])
    daily_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F9FAFB")),
                ("ALIGN", (2, 0), (2, -1), "RIGHT"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LINEBELOW", (0, 0), (-1, -2), 0.3, colors.lightgrey),
                ("LINEABOVE", (0, -1), (-1, -1), 0.9, colors.black),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    elements.append(Paragraph("Daily breakdown", heading_style))
    elements.append(daily_table)

    doc.build(elements)
    return buf.getvalue()


def _parse_attachment_ids(invoice_payload: Any, *, context: str) -> List[int]:
    """Strictly parse ``Invoice.attachments`` as a deduplicated list of integer IDs.

    Fails closed (raises ``RuntimeError``) when ``attachments`` is missing or
    has an unexpected shape so callers never overwrite unknown live attachments
    with an empty or stale list.
    """
    if not isinstance(invoice_payload, dict) or "attachments" not in invoice_payload:
        raise RuntimeError(f"{context} response missing 'attachments' field")
    raw = invoice_payload["attachments"]
    if not isinstance(raw, list):
        raise RuntimeError(f"{context} returned non-list 'attachments' field ({type(raw).__name__})")
    ids: List[int] = []
    for item in raw:
        if isinstance(item, bool) or not isinstance(item, int):
            raise RuntimeError(
                f"{context} returned non-integer attachment id ({type(item).__name__})"
            )
        if item not in ids:
            ids.append(item)
    return ids


def attach_timesheet_to_draft(
    creds: NocfoCredentials,
    draft: DraftInvoice,
    invoice_id: str,
    *,
    customer_name: Optional[str] = None,
    idempotency_key: Optional[str] = None,
    upload_fn: Callable[..., Dict[str, Any]] = upload_file,
    get_invoice_fn: Callable[[NocfoCredentials, int | str], Dict[str, Any]] = get_draft_invoice,
    attach_fn: Callable[[NocfoCredentials, int | str, Sequence[int]], Dict[str, Any]] = attach_files_to_draft_invoice,
) -> TimesheetAttachResult:
    """Generate, upload, and link the timesheet PDF to an already-created draft.

    Reads the draft's live ``attachments`` via ``GET`` right before ``PATCH``
    (NoCFO exposes no ``ETag`` / ``If-Match`` conditional update header) so an
    idempotent replay of ``POST`` cannot clobber attachments added in NoCFO
    after creation, and verifies the ``PATCH`` response retains every merged ID.

    Never raises: on failure returns ``status='failed'`` with a clear
    partial-success warning naming ``invoice_id`` so callers never retry draft
    creation.
    """
    spec = build_timesheet_spec(draft, customer_name=customer_name)
    try:
        pdf_bytes = render_timesheet_pdf_bytes(draft, customer_name=customer_name)
    except Exception as exc:  # noqa: BLE001
        err = redact_credentials(str(exc), creds)
        return TimesheetAttachResult(
            spec=spec,
            status="failed",
            error=err,
            warning=(
                f"Warning: draft invoice {invoice_id} was created, but generating the timesheet PDF "
                f"({spec.filename}) failed: {err}. Open draft {invoice_id} in NoCFO to attach it "
                "manually; do not re-create the draft."
            ),
        )

    upload_key = f"{idempotency_key}:timesheet" if idempotency_key else None
    try:
        uploaded = upload_fn(
            creds,
            filename=spec.filename,
            content=pdf_bytes,
            content_type=spec.content_type,
            idempotency_key=upload_key,
        )
        raw_file_id = uploaded.get("id") if isinstance(uploaded, dict) else None
        if raw_file_id in (None, "") or isinstance(raw_file_id, bool):
            raise RuntimeError("NoCFO file upload response missing file id")
        file_id = int(raw_file_id)
    except Exception as exc:  # noqa: BLE001
        err = redact_credentials(str(exc), creds)
        return TimesheetAttachResult(
            spec=spec,
            status="failed",
            error=err,
            warning=(
                f"Warning: draft invoice {invoice_id} was created, but uploading the timesheet PDF "
                f"({spec.filename}) failed: {err}. Open draft {invoice_id} in NoCFO to attach it "
                "manually; do not re-create the draft."
            ),
        )

    try:
        live_invoice = get_invoice_fn(creds, invoice_id)
        live_status = live_invoice.get("status") if isinstance(live_invoice, dict) else None
        if live_status is not None and str(live_status).upper() != "DRAFT":
            raise RuntimeError(
                f"NoCFO invoice {invoice_id} is no longer in DRAFT status ({live_status})"
            )
        live_ids = _parse_attachment_ids(live_invoice, context=f"NoCFO GET draft {invoice_id}")
    except Exception as exc:  # noqa: BLE001
        err = redact_credentials(str(exc), creds)
        return TimesheetAttachResult(
            spec=spec,
            status="failed",
            attachment_id=file_id,
            error=err,
            warning=(
                f"Warning: draft invoice {invoice_id} was created and {spec.filename} was uploaded "
                f"(file id={file_id}), but reading the live draft's existing attachments failed: {err}. "
                f"Skipped PATCH to avoid overwriting existing attachments; open draft {invoice_id} in "
                f"NoCFO to attach file {file_id} manually; do not re-create the draft."
            ),
        )

    if file_id in live_ids:
        return TimesheetAttachResult(
            spec=spec,
            status="attached",
            attachment_id=file_id,
        )

    merged_ids = [*live_ids, file_id]

    try:
        patched = attach_fn(creds, invoice_id, merged_ids)
        returned_ids = _parse_attachment_ids(patched, context=f"NoCFO PATCH draft {invoice_id}")
        missing_ids = [aid for aid in merged_ids if aid not in returned_ids]
        if missing_ids:
            raise RuntimeError(
                f"PATCH response missing expected attachment id(s): {', '.join(str(i) for i in missing_ids)}"
            )
    except Exception as exc:  # noqa: BLE001
        err = redact_credentials(str(exc), creds)
        return TimesheetAttachResult(
            spec=spec,
            status="failed",
            attachment_id=file_id,
            error=err,
            warning=(
                f"Warning: draft invoice {invoice_id} was created and {spec.filename} was uploaded "
                f"(file id={file_id}), but linking it to draft {invoice_id} failed: {err}. "
                f"Open draft {invoice_id} in NoCFO to verify attachments and attach file {file_id} "
                "manually; do not re-create the draft."
            ),
        )

    return TimesheetAttachResult(
        spec=spec,
        status="attached",
        attachment_id=file_id,
    )
