"""Minimal NoCFO REST client: create a sales-invoice DRAFT and attach its timesheet PDF.

Gittan proposes, the user approves, NoCFO does the accounting. This client
exposes only draft-safe writes — ``POST /v1/invoicing/{business}/invoice/``
(creates in ``DRAFT`` status), ``POST /v1/business/{business}/file_upload/``
(uploads the timesheet PDF), and ``PATCH /v1/invoicing/{business}/invoice/{id}/``
restricted strictly to ``{"attachments": [...]}`` (draft-only; NoCFO returns
HTTP 423 if locked) — plus reads used to verify the token, copy a product, and
check the receiver contact before that write. It deliberately has **no**
accept, send, mark-paid or delete call: a human accepts and sends the invoice
inside NoCFO.

Endpoint shapes follow NoCFO's own open-source toolkit (``nocfo-cli`` on PyPI)
and the request schemas in NoCFO's published OpenAPI document
(``https://api-prd.nocfo.io/openapi``):
base ``https://api-prd.nocfo.io``, header ``Authorization: Token <token>``, a
personal token created at login.nocfo.io. Credentials come from the
environment (``NOCFO_API_TOKEN``, ``NOCFO_BUSINESS``, optional
``NOCFO_BASE_URL``) — the same variable names ``nocfo-cli`` reads — or from CLI
flags. Tokens are never written to disk by Gittan.
"""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass
from typing import Any, Dict, Optional, Sequence, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request

from core.http_security import build_https_opener

DEFAULT_BASE_URL = "https://api-prd.nocfo.io"
ENV_TOKEN = "NOCFO_API_TOKEN"
ENV_BUSINESS = "NOCFO_BUSINESS"
ENV_BASE_URL = "NOCFO_BASE_URL"
_TIMEOUT_SECONDS = 20
# Shown in the exception text only. The body is parsed in full first, so a long
# 412 still yields every field_errors key.
_ERROR_DETAIL_LIMIT = 500


class NocfoHttpError(RuntimeError):
    """NoCFO answered with an HTTP error status."""

    def __init__(self, message: str, status: int, body: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message)
        self.status = status
        self.body = body

    def field_error_keys(self) -> list:
        """Keys of a ``field_errors`` object, in response order. Empty when absent."""
        errors = self.body.get("field_errors") if isinstance(self.body, dict) else None
        if not isinstance(errors, dict):
            return []
        return [str(key) for key in errors]

    @property
    def definitely_not_created(self) -> bool:
        """True only for a 4xx that means the request was refused as sent.

        5xx (the server may have created the draft before failing), 408
        (timeout) and 409 (the same Idempotency-Key is still processing) leave
        the outcome unknown.
        """
        return 400 <= self.status < 500 and self.status not in (408, 409)


@dataclass(frozen=True)
class NocfoCredentials:
    api_token: str
    business: str  # NoCFO business slug, as used in API paths
    base_url: str = DEFAULT_BASE_URL

    def __repr__(self) -> str:  # never leak the token or business slug into logs/tracebacks
        return f"NocfoCredentials(business='***', base_url={self.base_url!r})"


_MIN_BARE_REDACT_LEN = 4


def redact_credentials(text: str, creds: Optional[NocfoCredentials]) -> str:
    """Scrub ``NOCFO_API_TOKEN`` and ``NOCFO_BUSINESS`` from messages/logs."""
    if not text or creds is None:
        return text
    cleaned = text
    if creds.api_token:
        for prefix in ("Token ", "Bearer "):
            cleaned = cleaned.replace(f"{prefix}{creds.api_token}", f"{prefix}[REDACTED]")
        if len(creds.api_token) >= _MIN_BARE_REDACT_LEN:
            encoded_tok = quote(creds.api_token, safe="")
            if encoded_tok and encoded_tok != creds.api_token:
                cleaned = cleaned.replace(encoded_tok, "[REDACTED]")
            cleaned = cleaned.replace(creds.api_token, "[REDACTED]")
    if creds.business:
        encoded = quote(creds.business, safe="")
        for seg in dict.fromkeys(s for s in (encoded, creds.business) if s):
            cleaned = cleaned.replace(f"/{seg}/", "/{business}/")
            if len(seg) >= _MIN_BARE_REDACT_LEN:
                cleaned = cleaned.replace(seg, "{business}")
    return cleaned


def resolve_nocfo_credentials(
    token: Optional[str] = None,
    business: Optional[str] = None,
    base_url: Optional[str] = None,
) -> Optional[NocfoCredentials]:
    """Flags win over environment; ``None`` when token or business is missing."""
    resolved_token = (token or os.environ.get(ENV_TOKEN) or "").strip()
    resolved_business = (business or os.environ.get(ENV_BUSINESS) or "").strip()
    resolved_base = (base_url or os.environ.get(ENV_BASE_URL) or DEFAULT_BASE_URL).strip().rstrip("/")
    if not resolved_token or not resolved_business:
        return None
    return NocfoCredentials(resolved_token, resolved_business, resolved_base)


def business_path(business: str) -> str:
    return f"/v1/business/{quote(business, safe='')}/"


def product_path(business: str, product_id: int) -> str:
    return f"/v1/invoicing/{quote(business, safe='')}/product/{int(product_id)}/"


def draft_invoice_path(business: str) -> str:
    return f"/v1/invoicing/{quote(business, safe='')}/invoice/"


def invoice_detail_path(business: str, invoice_id: int | str) -> str:
    return f"/v1/invoicing/{quote(business, safe='')}/invoice/{int(invoice_id)}/"


def file_upload_path(business: str) -> str:
    return f"/v1/business/{quote(business, safe='')}/file_upload/"


def _sanitize_header_param(value: str) -> str:
    return value.replace("\\", "_").replace('"', "_").replace("\r", "").replace("\n", "")


def _encode_multipart_form_data(
    fields: Dict[str, str],
    files: Dict[str, Tuple[str, bytes, str]],
) -> Tuple[bytes, str]:
    """Encode a minimal RFC 2046 ``multipart/form-data`` request body."""
    boundary = f"----gittan-{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    for name, value in fields.items():
        safe_name = _sanitize_header_param(name)
        chunks.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{safe_name}"\r\n\r\n'
            f"{value}\r\n".encode("utf-8")
        )
    for field_name, (filename, content, content_type) in files.items():
        safe_field = _sanitize_header_param(field_name)
        safe_filename = _sanitize_header_param(filename)
        safe_ctype = _sanitize_header_param(content_type or "application/octet-stream")
        chunks.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{safe_field}"; filename="{safe_filename}"\r\n'
            f"Content-Type: {safe_ctype}\r\n\r\n".encode("utf-8")
        )
        chunks.append(content)
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def _open_request(
    creds: NocfoCredentials,
    method: str,
    path: str,
    data: Optional[bytes],
    content_type: str,
    extra_headers: Optional[Dict[str, str]] = None,
    timeout: Optional[float] = None,
) -> Any:
    headers = {
        "Authorization": f"Token {creds.api_token}",
        "Accept": "application/json",
        "Content-Type": content_type,
        "User-Agent": "gittan-nocfo-draft",
    }
    headers.update(extra_headers or {})
    req = Request(f"{creds.base_url}{path}", data=data, method=method, headers=headers)
    opener = build_https_opener("NoCFO")
    safe_path = redact_credentials(path, creds)
    effective_timeout = _TIMEOUT_SECONDS if timeout is None else timeout
    try:
        with opener.open(req, timeout=effective_timeout) as resp:
            raw = resp.read().decode("utf-8") or "null"
    except HTTPError as exc:
        raw = ""
        try:
            raw = exc.read().decode("utf-8")
        except Exception:  # noqa: BLE001 - best-effort error detail
            pass
        body = None
        if raw:
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, dict):
                body = parsed
        detail = redact_credentials(raw[:_ERROR_DETAIL_LIMIT], creds)
        raise NocfoHttpError(
            f"NoCFO {method} {safe_path} failed: HTTP {exc.code} {detail}".strip(),
            exc.code,
            body=body,
        ) from None
    except URLError as exc:
        reason = redact_credentials(str(exc.reason), creds)
        raise RuntimeError(f"NoCFO {method} {safe_path} failed: {reason}") from None
    except (TimeoutError, OSError) as exc:
        reason = redact_credentials(str(exc) or type(exc).__name__, creds)
        raise RuntimeError(f"NoCFO {method} {safe_path} failed: {reason}") from None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        raise RuntimeError(f"NoCFO {method} {safe_path} returned invalid JSON") from None


def _request(
    creds: NocfoCredentials,
    method: str,
    path: str,
    body: Optional[Dict[str, Any]] = None,
    extra_headers: Optional[Dict[str, str]] = None,
    timeout: Optional[float] = None,
) -> Any:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    return _open_request(creds, method, path, data, "application/json", extra_headers, timeout=timeout)


def _request_multipart(
    creds: NocfoCredentials,
    path: str,
    fields: Dict[str, str],
    files: Dict[str, Tuple[str, bytes, str]],
    extra_headers: Optional[Dict[str, str]] = None,
) -> Any:
    data, content_type = _encode_multipart_form_data(fields, files)
    return _open_request(creds, "POST", path, data, content_type, extra_headers)


def verify_business_access(
    creds: NocfoCredentials,
    *,
    timeout: Optional[float] = None,
) -> Dict[str, Any]:
    """Read the business record (read-only); raises if the token cannot see this business."""
    path = business_path(creds.business)
    parsed = _request(creds, "GET", path) if timeout is None else _request(creds, "GET", path, timeout=timeout)
    if not isinstance(parsed, dict):
        raise RuntimeError("NoCFO returned an unexpected response for the business lookup")
    return parsed


def get_product(
    creds: NocfoCredentials,
    product_id: int,
    *,
    timeout: Optional[float] = None,
) -> Dict[str, Any]:
    """Read one invoicing product (name, unit, price, VAT) — read-only."""
    path = product_path(creds.business, product_id)
    parsed = _request(creds, "GET", path) if timeout is None else _request(creds, "GET", path, timeout=timeout)
    if not isinstance(parsed, dict):
        raise RuntimeError(f"NoCFO returned an unexpected response for product {product_id}")
    return parsed


def contact_path(business: str, contact_id: int) -> str:
    return f"/v1/business/{quote(business, safe='')}/contacts/{int(contact_id)}/"


def get_contact(
    creds: NocfoCredentials,
    contact_id: int,
    *,
    timeout: Optional[float] = None,
) -> Dict[str, Any]:
    """Read one contact (invoicing address and type) — read-only.

    ``GET /v1/business/{business}/contacts/{id}/`` (NoCFO Contact - Retrieve).
    """
    path = contact_path(creds.business, contact_id)
    parsed = _request(creds, "GET", path) if timeout is None else _request(creds, "GET", path, timeout=timeout)
    if not isinstance(parsed, dict):
        raise RuntimeError(f"NoCFO returned an unexpected response for contact {contact_id}")
    return parsed


def get_draft_invoice(creds: NocfoCredentials, invoice_id: int | str) -> Dict[str, Any]:
    """Read one sales invoice's live state — read-only.

    ``GET /v1/invoicing/{business}/invoice/{invoice_id}/`` (NoCFO Invoice -
    Retrieve). Used immediately before PATCHing ``attachments`` so an
    idempotent replay of ``POST`` can never overwrite attachments added in
    NoCFO after the original create.
    """
    parsed = _request(creds, "GET", invoice_detail_path(creds.business, invoice_id))
    if not isinstance(parsed, dict):
        raise RuntimeError(f"NoCFO returned an unexpected response for invoice {invoice_id}")
    return parsed


def create_draft_invoice(
    creds: NocfoCredentials,
    payload: Dict[str, Any],
    idempotency_key: Optional[str] = None,
) -> Dict[str, Any]:
    """Create one sales invoice in DRAFT status and return NoCFO's response.

    Refuses a payload that tries to set a status: drafts only. With an
    ``idempotency_key`` (NoCFO's optional ``Idempotency-Key`` header, kept 24 h
    for 2xx responses), a retry of the same body replays the first response
    instead of creating a second draft.
    """
    if "status" in payload:
        raise ValueError("Gittan only creates NoCFO drafts; payload must not set 'status'")
    headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
    parsed = _request(creds, "POST", draft_invoice_path(creds.business), payload, headers)
    if not isinstance(parsed, dict) or parsed.get("id") in (None, ""):
        raise RuntimeError("NoCFO response missing invoice id")
    return parsed


def upload_file(
    creds: NocfoCredentials,
    *,
    filename: str,
    content: bytes,
    content_type: str = "application/pdf",
    idempotency_key: Optional[str] = None,
) -> Dict[str, Any]:
    """Upload one file attachment via ``POST /v1/business/{business}/file_upload/``.

    Follows NoCFO's ``FileUploadRequestRequest`` multipart schema (same format
    as ``nocfo-cli``). Returns the stored ``AttachmentInstance`` dict including
    its integer ``id``.
    """
    clean_name = filename.strip()
    if not clean_name or len(clean_name) > 256:
        raise ValueError("Filename must be 1..256 characters")
    if not content:
        raise ValueError("File content must not be empty")
    headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
    parsed = _request_multipart(
        creds,
        file_upload_path(creds.business),
        fields={"name": clean_name, "type": content_type},
        files={"file": (clean_name, content, content_type)},
        extra_headers=headers,
    )
    if not isinstance(parsed, dict) or parsed.get("id") in (None, ""):
        raise RuntimeError("NoCFO file upload response missing file id")
    return parsed


def attach_files_to_draft_invoice(
    creds: NocfoCredentials,
    invoice_id: int | str,
    attachment_ids: Sequence[int],
) -> Dict[str, Any]:
    """Link uploaded file IDs to an editable sales-invoice DRAFT.

    Uses ``PATCH /v1/invoicing/{business}/invoice/{invoice_id}/``
    (``PatchedInvoiceRequest.attachments``). Strictly patches only the
    ``attachments`` field — never sets status, never accepts or sends.
    """
    deduped: list[int] = []
    for raw_id in attachment_ids:
        if isinstance(raw_id, bool):
            raise ValueError("attachment_ids must be integers")
        aid = int(raw_id)
        if aid not in deduped:
            deduped.append(aid)
    if not deduped:
        raise ValueError("attachment_ids must not be empty")
    parsed = _request(
        creds,
        "PATCH",
        invoice_detail_path(creds.business, invoice_id),
        {"attachments": deduped},
    )
    if not isinstance(parsed, dict):
        raise RuntimeError(f"NoCFO returned an unexpected response when attaching files to draft {invoice_id}")
    return parsed
