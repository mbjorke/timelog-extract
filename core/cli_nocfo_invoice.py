"""`gittan nocfo-invoice` — create NoCFO sales-invoice DRAFTS from approved hours.

Gittan proposes, the user approves, NoCFO does the accounting:

- only confirmed/edited reported time is used (``gittan reported review`` first);
- ``--dry-run`` previews the rows offline and makes no network call;
- a real run reads the receiver contact and the NoCFO products, lists every
  missing invoicing field before asking, prints the exact payload, then asks;
- every draft needs an interactive yes (default No);
- the invoice is created in NoCFO's DRAFT state; accepting and sending it is
  done by a human inside NoCFO. Gittan has no accept/send call at all.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from pathlib import Path
from typing import Annotated, Optional

import typer

from core.block_edits import invoice_texts
from core.cli_app import app
from core.config import default_projects_config_option, load_projects_config_payload
from core.customer_files import billing_layer
from core.invoiced_time import (
    InvoicedTimeError,
    customer_of,
    invoiced_hours,
    refs_by_project_day,
    still_to_invoice,
    where_invoiced,
)
from core.nocfo_client import (
    ENV_BUSINESS,
    ENV_TOKEN,
    NOCFO_CLI_CONFIG_DISPLAY,
    NocfoHttpError,
    attach_files_to_draft_invoice,
    create_draft_invoice,
    get_contact,
    get_draft_invoice,
    get_product,
    inspect_nocfo_credentials,
    missing_credentials_message,
    redact_credentials,
    upload_file,
)
from core.nocfo_invoice import (
    DEFAULT_PAYMENT_DAYS,
    PRODUCT_ROW_FIELDS,
    NocfoOplogError,
    NocfoOpRow,
    blocking_markers,
    blocking_op,
    build_drafts,
    build_mapping,
    missing_receiver_fields,
    op_period,
    oplog_lock,
    payload_hash,
    record_invoiced_draft,
    record_op,
)
from core.nocfo_timesheet import attach_timesheet_to_draft, build_timesheet_spec
from core.reported_time import load_records, reported_hours_by_project_day


def _print_draft(draft, *, customer_name: Optional[str] = None, attach_timesheet: bool = True) -> None:
    typer.echo(
        f"Draft for NoCFO contact {draft.contact_id}: {len(draft.rows)} row(s), "
        f"{draft.total_hours:.2f} h ({draft.date_from} – {draft.date_to})"
    )
    for row, _product in draft.rows:
        typer.echo(f"  {row.day}  {row.project}  {row.hours:.2f} h" + (f"  {row.text}" if row.text else ""))
    if attach_timesheet:
        spec = build_timesheet_spec(draft, customer_name=customer_name)
        typer.echo(f"  Attachment: {spec.summary_line()}")


def _placeholder_products(drafts) -> dict:
    """Offline stand-ins for the product fields a real run reads from NoCFO."""
    ids = {pid for d in drafts for pid in d.product_ids}
    return {
        pid: {key: f"<from NoCFO product {pid}>" for key in (*PRODUCT_ROW_FIELDS, "vat_exclusive_amount")}
        for pid in ids
    }


def _blocking_or_exit(business: str) -> dict:
    try:
        return blocking_markers(business)
    except NocfoOplogError as exc:
        raise typer.BadParameter(str(exc))


def _missing_receiver_message(contact_id: int, fields: list) -> str:
    listed = ", ".join(fields)
    return (f"Not created: NoCFO contact {contact_id} is missing {listed}. "
            "Fix them on the contact in NoCFO, then run this again. Nothing was sent.")


def _rejection_message(exc: NocfoHttpError) -> str:
    """A 412 names the field_errors keys. Other refusals keep the error text."""
    keys = exc.field_error_keys()
    if exc.status == 412 and keys:
        return f"Failed (NoCFO rejected it, nothing created): {', '.join(keys)}"
    return f"Failed (NoCFO rejected it, nothing created): {exc}"


def _skip_reason(prior) -> str:
    if prior.status == "pending":
        return (f"Skipped: an earlier attempt on {prior.created_at} did not finish, so a draft may "
                "exist in NoCFO. Check NoCFO, then use --force-new if there is none.")
    return (f"Skipped: draft {prior.invoice_id} already created for this contact ({op_period(prior)}) "
            f"on {prior.created_at}. Use --force-new to create another.")


@app.command("nocfo-invoice")
def nocfo_invoice(
    date_from: Annotated[datetime, typer.Option("--from", formats=["%Y-%m-%d"], help="First day of the billing period (YYYY-MM-DD)")],
    date_to: Annotated[datetime, typer.Option("--to", formats=["%Y-%m-%d"], help="Last day of the billing period (YYYY-MM-DD)")],
    project: Annotated[Optional[str], typer.Option(help="Only invoice this project")] = None,
    projects_config: Annotated[str, typer.Option(help="JSON config file")] = default_projects_config_option(),
    payment_days: Annotated[int, typer.Option("--payment-days", min=0, help="Payment term in days")] = DEFAULT_PAYMENT_DAYS,
    dry_run: Annotated[bool, typer.Option(help="Preview offline; no network call")] = False,
    force_new: Annotated[bool, typer.Option("--force-new", help="Create a draft even if one exists (or may exist) for this contact and period")] = False,
    attach_timesheet: Annotated[bool, typer.Option("--attach-timesheet/--no-attach-timesheet", help="Attach a generated timesheet PDF to each draft")] = True,
    nocfo_api_token: Annotated[Optional[str], typer.Option(help=f"NoCFO personal API token (default: ${ENV_TOKEN}, or {NOCFO_CLI_CONFIG_DISPLAY} from `nocfo auth configure`)")] = None,
    nocfo_business: Annotated[Optional[str], typer.Option(help=f"NoCFO business slug (default: ${ENV_BUSINESS})")] = None,
):
    """Create NoCFO sales-invoice DRAFTS from approved (confirmed) hours. Never accepts or sends."""
    start, end = date_from.strftime("%Y-%m-%d"), date_to.strftime("%Y-%m-%d")
    if start > end:
        raise typer.BadParameter("--from must be on or before --to")

    payload = load_projects_config_payload(Path(projects_config).expanduser())
    mapping = build_mapping(payload.get("projects", []))
    records = load_records()
    approved = reported_hours_by_project_day(records=records)
    try:
        already = {} if force_new else invoiced_hours()
    except InvoicedTimeError as exc:
        raise typer.BadParameter(str(exc))
    drafts, unmapped = build_drafts(
        still_to_invoice(approved, already), mapping, start, end,
        project_filter=project, texts=invoice_texts(records=records), refs=refs_by_project_day(records),
    )

    for name, hours in sorted(unmapped.items()):
        typer.echo(f"Not invoiced (no nocfo_contact_id/nocfo_product_id): {name} {hours:.2f} h")
    if not drafts and already:
        holding = where_invoiced(start, end, None if project is None else [project])
        if holding:
            typer.echo(f"Every approved hour in this period is already invoiced: {', '.join(holding)}. "
                       "Use --force-new to create another draft of them.")
            return
    if not drafts:
        typer.echo("No approved hours to invoice in this period.")
        typer.echo("Next: approve hours with `gittan reported review`, and map projects with "
                   "`nocfo_contact_id` + `nocfo_product_id` in timelog_projects.json.")
        return

    if dry_run:
        placeholders = _placeholder_products(drafts)
        for draft in drafts:
            _print_draft(draft, attach_timesheet=attach_timesheet)
            typer.echo(json.dumps(draft.payload(placeholders, payment_days), indent=2, ensure_ascii=False))
        typer.echo("Dry run: nothing was sent to NoCFO. The receiver is not checked. "
                   "A real run reads the contact and lists every missing invoicing detail before asking, "
                   "and reads name, unit, price and VAT from each NoCFO product.")
        return

    cred_status = inspect_nocfo_credentials(nocfo_api_token, nocfo_business)
    creds = cred_status.credentials
    if creds is None:
        raise typer.BadParameter(missing_credentials_message(cred_status, include_cli_flags=True))

    seen = _blocking_or_exit(creds.business)
    # Only read products for drafts that can still be created, so a deleted
    # product behind an already-invoiced period cannot block the others.
    to_create = [d for d in drafts if force_new or blocking_op(seen, d) is None]
    products = {}
    for pid in sorted({pid for d in to_create for pid in d.product_ids}):
        try:
            products[pid] = get_product(creds, pid)
        except Exception as exc:  # noqa: BLE001 - read failure: nothing was written
            raise typer.BadParameter(f"Could not read NoCFO product {pid}: {redact_credentials(str(exc), creds)}")
    contacts = {}
    for cid in sorted({d.contact_id for d in to_create}):
        try:
            contacts[cid] = get_contact(creds, cid)
        except Exception as exc:  # noqa: BLE001 - read failure: nothing was written
            raise typer.BadParameter(f"Could not read NoCFO contact {cid}: {redact_credentials(str(exc), creds)}")

    created = skipped = failed = attached = attachment_failed = 0
    for draft in drafts:
        contact = contacts.get(draft.contact_id)
        contact_name = str((contact or {}).get("name") or "").strip() or None
        _print_draft(draft, customer_name=contact_name, attach_timesheet=attach_timesheet)
        prior = blocking_op(seen, draft)
        if prior and not force_new:
            typer.echo(_skip_reason(prior))
            skipped += 1
            continue
        missing = missing_receiver_fields(contacts[draft.contact_id])
        if missing:
            typer.echo(_missing_receiver_message(draft.contact_id, missing))
            skipped += 1
            continue
        body = draft.payload(products, payment_days)
        typer.echo(json.dumps(body, indent=2, ensure_ascii=False))
        if not typer.confirm("Create this invoice as a DRAFT in NoCFO?", default=False):
            skipped += 1
            continue
        body_hash = payload_hash(body)

        def op(status: str, invoice_id: str = "") -> NocfoOpRow:
            return NocfoOpRow(
                marker=draft.marker, business=creds.business, invoice_id=invoice_id,
                contact_id=draft.contact_id, status=status,
                total_hours=draft.total_hours, payload_hash=body_hash, idempotency_key=key,
            )

        # Re-read and claim under a cross-process lock shared with `gittan serve`:
        # another run (CLI or bridge) may have started or created this draft meanwhile.
        try:
            with oplog_lock():
                prior = blocking_op(_blocking_or_exit(creds.business), draft)
                if prior and not force_new:
                    typer.echo(_skip_reason(prior))
                    skipped += 1
                    continue
                if not force_new and invoiced_hours() != already:
                    typer.echo("Skipped: hours were invoiced while you decided. Nothing was sent. Run this again.")
                    skipped += 1
                    continue
                # Retrying an unfinished attempt with the same body reuses its key, so
                # NoCFO replays the first draft (within 24 h) instead of creating another.
                if prior and prior.status == "pending" and prior.payload_hash == body_hash and prior.idempotency_key:
                    key = prior.idempotency_key
                else:
                    key = str(uuid.uuid4())
                record_op(op("pending"))  # durable before the POST, so a lost response still blocks a repeat
        except InvoicedTimeError as exc:
            raise typer.BadParameter(str(exc))
        except OSError as exc:
            raise typer.BadParameter(f"Could not write the local NoCFO op-log ({exc}); nothing was sent.")
        try:
            response = create_draft_invoice(creds, body, idempotency_key=key)
        except NocfoHttpError as exc:
            failed += 1
            if exc.definitely_not_created:
                try:
                    with oplog_lock():
                        record_op(op("rejected"))
                except OSError as op_exc:
                    typer.echo(
                        f"Warning: could not record rejection in the local op-log ({op_exc}); "
                        "the attempt stays marked pending until resolved."
                    )
                typer.echo(redact_credentials(_rejection_message(exc), creds))
            else:
                typer.echo(
                    f"Failed with an unknown outcome: {redact_credentials(str(exc), creds)}. "
                    "A draft may exist in NoCFO; check there before re-running (then use --force-new if there is none)."
                )
            continue
        except Exception as exc:  # noqa: BLE001 - outcome unknown: keep it pending
            failed += 1
            typer.echo(
                f"Failed with an unknown outcome: {redact_credentials(str(exc), creds)}. "
                "A draft may exist in NoCFO; check there before re-running (then use --force-new if there is none)."
            )
            continue
        invoice_id = str(response.get("id"))
        created += 1
        typer.echo(f"Created NoCFO draft invoice id={invoice_id} (status {response.get('status', 'DRAFT')}).")
        try:
            customer = customer_of([r.project for r, _ in draft.rows], billing_layer(payload))
            record_invoiced_draft(draft, body, invoice_id, customer)
            already = invoiced_hours()
        except (OSError, InvoicedTimeError) as exc:
            typer.echo(f"Warning: could not remember which hours draft {invoice_id} holds ({exc}). The period stays blocked instead.")
        try:
            with oplog_lock():
                record_op(op("created", invoice_id))
        except OSError as exc:
            typer.echo(f"Warning: could not record draft {invoice_id} in the local op-log ({exc}); "
                       "it stays marked pending, so this period is still protected from a repeat.")
        if attach_timesheet:
            att = attach_timesheet_to_draft(
                creds,
                draft,
                invoice_id,
                customer_name=contact_name,
                idempotency_key=key,
                upload_fn=upload_file,
                get_invoice_fn=get_draft_invoice,
                attach_fn=attach_files_to_draft_invoice,
            )
            if att.status == "attached":
                attached += 1
                typer.echo(
                    f"Attached timesheet PDF {att.spec.filename} "
                    f"(file id={att.attachment_id}) to draft {invoice_id}."
                )
            else:
                attachment_failed += 1
                if att.warning:
                    typer.echo(att.warning)

    summary = f"NoCFO summary: created={created}, skipped={skipped}, failed={failed}"
    if attached or attachment_failed:
        summary += f", attached={attached}, attachment_failed={attachment_failed}"
    typer.echo(summary)
    if created:
        typer.echo("Next: open the draft in NoCFO, check rows and VAT, then accept and send it there.")
