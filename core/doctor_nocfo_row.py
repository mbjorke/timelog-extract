"""Read-only NoCFO health check rows for ``gittan doctor``.

Checks credential presence/format, live API reachability and business invoicing
readiness, configured project mappings, mapped NoCFO products (VAT/price), and
mapped contact invoice readiness (missing address / business ID / HTTP 412 risk).

Invariants:
- Strictly read-only: only ``GET`` lookups against NoCFO (never creates,
  mutates, accepts, or sends anything).
- Strict credential hygiene: ``NOCFO_API_TOKEN`` and ``NOCFO_BUSINESS`` are
  always scrubbed via :func:`core.nocfo_client.redact_credentials` and never
  emitted in table rows, structured dicts/JSON, logs, or error strings.
- Non-invasive by default: when neither NoCFO env vars nor NoCFO project
  mappings are present in ``auto`` mode, reports ``Not configured`` with zero
  network calls.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import quote, urlparse

from rich import markup
from rich.table import Table

from core.config import load_projects_config_payload
from core.nocfo_client import (
    DEFAULT_BASE_URL,
    ENV_BASE_URL,
    ENV_BUSINESS,
    ENV_TOKEN,
    NocfoCredentials,
    NocfoHttpError,
    get_contact,
    get_product,
    inspect_nocfo_credentials,
    redact_credentials,
    verify_business_access,
)
from core.nocfo_invoice import missing_receiver_fields
from outputs.terminal_theme import FAIL_ICON, NA_ICON, OK_ICON, STYLE_MUTED, WARN_ICON

_DOCTOR_TIMEOUT_SECONDS = 10.0
_MIN_BARE_REDACT_LEN = 4


@dataclass(frozen=True)
class NocfoDoctorRow:
    label: str
    status: str  # "ok" | "warn" | "fail" | "na"
    detail: str

    def to_dict(self) -> Dict[str, str]:
        return {"source": self.label, "status": self.status, "detail": self.detail}


@dataclass(frozen=True)
class NocfoDoctorReport:
    configured: bool
    mode: str
    offline: bool
    business_status: str  # "ok" | "warn" | "fail" | "na" | "skipped"
    rows: Tuple[NocfoDoctorRow, ...]
    mapped_projects: int = 0
    ready_contacts: int = 0
    total_contacts: int = 0
    valid_products: int = 0
    total_products: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "configured": self.configured,
            "mode": self.mode,
            "offline": self.offline,
            "business_status": self.business_status,
            "mapped_projects": self.mapped_projects,
            "ready_contacts": self.ready_contacts,
            "total_contacts": self.total_contacts,
            "valid_products": self.valid_products,
            "total_products": self.total_products,
            "rows": [row.to_dict() for row in self.rows],
        }


@dataclass(frozen=True)
class _MappedProject:
    name: str
    contact_id: int
    product_id: int


@dataclass(frozen=True)
class _ContactReadiness:
    contact_id: int
    ready: bool
    issue: Optional[str] = None
    einvoice_ready: bool = False
    email_ready: bool = False


def _scrub_secret_variants(text: str, raw_token: str, raw_business: str, raw_base_url: str) -> str:
    """Scrub partial/unstripped env secrets and any URL userinfo before returning text."""
    cleaned = text
    stripped_token = raw_token.strip()
    stripped_business = raw_business.strip()
    if stripped_token or stripped_business:
        cleaned = redact_credentials(
            cleaned,
            NocfoCredentials(stripped_token, stripped_business, raw_base_url.strip() or DEFAULT_BASE_URL),
        )
    # If a misconfigured token carried a "Token " / "Bearer " prefix, scrub the suffix too.
    lower_tok = stripped_token.lower()
    for prefix in ("token ", "bearer "):
        if lower_tok.startswith(prefix):
            inner = stripped_token[len(prefix) :].strip()
            if inner:
                cleaned = redact_credentials(
                    cleaned,
                    NocfoCredentials(inner, stripped_business, DEFAULT_BASE_URL),
                )
    for raw_secret, placeholder in ((raw_token, "[REDACTED]"), (raw_business, "{business}")):
        if raw_secret and len(raw_secret) >= _MIN_BARE_REDACT_LEN:
            cleaned = cleaned.replace(raw_secret, placeholder)
            enc = quote(raw_secret, safe="")
            if enc and enc != raw_secret:
                cleaned = cleaned.replace(enc, placeholder)
    stripped_base = raw_base_url.strip()
    if stripped_base:
        try:
            parsed = urlparse(stripped_base)
            userinfo_parts: Tuple[Optional[str], ...] = (parsed.password, parsed.username)
        except ValueError:
            userinfo_parts = ()
        for part in userinfo_parts:
            if part and len(part) >= _MIN_BARE_REDACT_LEN:
                cleaned = cleaned.replace(part, "[REDACTED]")
        if "@" in stripped_base and "://" in stripped_base:
            after_scheme = stripped_base.split("://", 1)[1]
            authority = after_scheme.split("/", 1)[0]
            if "@" in authority:
                userinfo = authority.rsplit("@", 1)[0]
                for part in (userinfo, *userinfo.split(":")):
                    if part and len(part) >= _MIN_BARE_REDACT_LEN:
                        cleaned = cleaned.replace(part, "[REDACTED]")
    return cleaned


def _redact_text(
    text: str,
    *,
    creds: Optional[NocfoCredentials],
    raw_token: str,
    raw_business: str,
    raw_base_url: str,
) -> str:
    if not text:
        return text
    cleaned = redact_credentials(text, creds) if creds is not None else text
    return _scrub_secret_variants(cleaned, raw_token, raw_business, raw_base_url)


def _validate_credentials_format(creds: NocfoCredentials) -> List[str]:
    """Validate token, business slug, and base URL syntax without echoing secret values."""
    issues: List[str] = []

    base = creds.base_url
    if any(ch.isspace() for ch in base):
        issues.append(f"{ENV_BASE_URL} must not contain whitespace")
    else:
        try:
            parsed = urlparse(base)
            scheme = (parsed.scheme or "").lower()
            hostname = parsed.hostname
            _ = parsed.port
            has_userinfo = bool(parsed.username or parsed.password)
        except ValueError:
            issues.append(f"{ENV_BASE_URL} must be a valid https:// URL")
        else:
            if scheme == "http":
                issues.append(f"{ENV_BASE_URL} must use https:// (insecure http:// is refused)")
            elif scheme != "https" or not hostname:
                issues.append(f"{ENV_BASE_URL} must be a valid https:// URL")
            elif has_userinfo:
                issues.append(f"{ENV_BASE_URL} must not contain embedded userinfo credentials")

    tok = creds.api_token
    if tok.lower().startswith(("token ", "bearer ")) or any(ch.isspace() for ch in tok):
        issues.append(
            f"{ENV_TOKEN} must be a raw token without whitespace or a 'Token '/'Bearer ' prefix"
        )

    biz = creds.business
    if "://" in biz or any(ch.isspace() for ch in biz) or any(ch in biz for ch in ("/", "\\", "?", "#")):
        issues.append(f"{ENV_BUSINESS} must be a business slug (no spaces, slashes, or URL)")

    return issues


def _parse_positive_int(value: Any) -> Optional[int]:
    if value in (None, "") or isinstance(value, bool):
        return None
    if isinstance(value, float) and not value.is_integer():
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _inspect_project_mappings(
    projects: Sequence[Dict[str, Any]],
) -> Tuple[List[_MappedProject], List[str], int]:
    """Inspect project profiles for valid NoCFO mappings and local config issues."""
    mapped: List[_MappedProject] = []
    issues: List[str] = []
    nocfo_project_count = 0
    for profile in projects or []:
        if not isinstance(profile, dict):
            continue
        if not bool(profile.get("enabled", True)):
            continue
        name = str(profile.get("name") or "").strip() or "<unnamed>"
        raw_contact = profile.get("nocfo_contact_id")
        raw_product = profile.get("nocfo_product_id")
        raw_customer = profile.get("nocfo_customer_id")
        raw_bare_product = profile.get("product_id")

        has_contact = raw_contact not in (None, "")
        has_product = raw_product not in (None, "")
        has_customer_typo = raw_customer not in (None, "")
        has_bare_product = raw_bare_product not in (None, "")

        if has_contact or has_product or has_customer_typo:
            nocfo_project_count += 1

        if has_customer_typo:
            if not has_contact:
                issues.append(f"{name} uses 'nocfo_customer_id' (rename to 'nocfo_contact_id')")
            else:
                issues.append(f"{name} has unused 'nocfo_customer_id' alongside 'nocfo_contact_id'")

        if has_bare_product and (has_contact or has_customer_typo) and not has_product:
            issues.append(f"{name} uses 'product_id' (rename to 'nocfo_product_id')")

        if not has_contact and not has_product:
            continue

        contact_id = _parse_positive_int(raw_contact) if has_contact else None
        product_id = _parse_positive_int(raw_product) if has_product else None

        if has_contact and contact_id is None:
            issues.append(f"{name} has invalid nocfo_contact_id (expected positive integer)")
        if has_product and product_id is None:
            issues.append(f"{name} has invalid nocfo_product_id (expected positive integer)")
        if has_contact and not has_product:
            issues.append(f"{name} has nocfo_contact_id without nocfo_product_id")
        elif has_product and not has_contact:
            issues.append(f"{name} has nocfo_product_id without nocfo_contact_id")
        elif contact_id is not None and product_id is not None:
            mapped.append(_MappedProject(name=name, contact_id=contact_id, product_id=product_id))

    return mapped, issues, nocfo_project_count


def _is_finite_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(value)


def _validate_product_record(product: Dict[str, Any]) -> List[str]:
    """Validate NoCFO Product fields required for InvoiceRowRequest (OpenAPI Product schema)."""
    missing_or_invalid: List[str] = []
    if not str(product.get("name") or "").strip():
        missing_or_invalid.append("name")
    if not str(product.get("unit") or "").strip():
        missing_or_invalid.append("unit")

    vat_excl = product.get("vat_exclusive_amount")
    raw_amount = product.get("amount")
    unit_price = vat_excl if vat_excl is not None else raw_amount
    if not _is_finite_number(unit_price) or unit_price < 0:
        missing_or_invalid.append("vat_exclusive_amount/amount")

    vat_rate = product.get("vat_rate")
    if not _is_finite_number(vat_rate) or not (0 <= vat_rate <= 100):
        missing_or_invalid.append("vat_rate")
    elif vat_rate > 0 and vat_excl is None:
        missing_or_invalid.append("vat_exclusive_amount")

    vat_code = product.get("vat_code")
    if isinstance(vat_code, bool) or not isinstance(vat_code, int) or vat_code <= 0:
        missing_or_invalid.append("vat_code")

    return missing_or_invalid


def _assess_contact_readiness(
    contact_id: int,
    contact: Dict[str, Any],
    project_names: Sequence[str],
) -> _ContactReadiness:
    """Assess receiver invoice readiness from OpenAPI Contact fields (HTTP 412 precheck)."""
    proj_note = f" ({', '.join(project_names)})" if project_names else ""
    einvoice_ready = bool(contact.get("can_be_invoiced_via_einvoice"))
    email_ready = bool(contact.get("can_be_invoiced_via_email"))

    if contact.get("is_invoicing_enabled") is False:
        return _ContactReadiness(
            contact_id=contact_id,
            ready=False,
            issue=f"contact {contact_id}{proj_note} has invoicing disabled in NoCFO (HTTP 412 risk)",
            einvoice_ready=einvoice_ready,
            email_ready=email_ready,
        )

    missing = missing_receiver_fields(contact)
    if missing:
        return _ContactReadiness(
            contact_id=contact_id,
            ready=False,
            issue=(
                f"contact {contact_id}{proj_note} missing {', '.join(missing)} "
                "(HTTP 412 risk — update contact in NoCFO)"
            ),
            einvoice_ready=einvoice_ready,
            email_ready=email_ready,
        )

    if contact.get("can_be_invoiced") is False:
        return _ContactReadiness(
            contact_id=contact_id,
            ready=False,
            issue=(
                f"contact {contact_id}{proj_note} reports can_be_invoiced=false "
                "(HTTP 412 risk — check contact in NoCFO)"
            ),
            einvoice_ready=einvoice_ready,
            email_ready=email_ready,
        )

    return _ContactReadiness(
        contact_id=contact_id,
        ready=True,
        einvoice_ready=einvoice_ready,
        email_ready=email_ready,
    )


def _load_projects_for_doctor(
    projects_config: Optional[Path],
    projects: Optional[Sequence[Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    if projects is not None:
        return [p for p in projects if isinstance(p, dict)]
    if projects_config is None:
        return []
    try:
        payload = load_projects_config_payload(projects_config)
    except (OSError, ValueError):
        return []
    raw_projects = payload.get("projects")
    if not isinstance(raw_projects, list):
        return []
    return [p for p in raw_projects if isinstance(p, dict)]


def _format_business_row(business: Dict[str, Any]) -> Tuple[str, str]:
    """Summarize verified OpenAPI Business readiness fields without echoing business slug."""
    lock_reason = str(business.get("billing_lock_reason") or "").strip()
    can_invoice = business.get("can_invoice")
    has_address = business.get("has_business_address")
    einvoicing = business.get("einvoicing_enabled")
    country = str(business.get("country") or "").strip().upper()

    meta_parts: List[str] = []
    if country:
        meta_parts.append(country)
    if isinstance(einvoicing, bool):
        meta_parts.append("e-invoicing on" if einvoicing else "e-invoicing off")
    meta_suffix = f" ({', '.join(meta_parts)})" if meta_parts else ""

    if lock_reason:
        return "warn", f"API reachable, but business has billing lock: {lock_reason}{meta_suffix}"
    if can_invoice is False:
        return "warn", f"API reachable, but invoicing is disabled on this business (can_invoice=false){meta_suffix}"
    if has_address is False:
        return "warn", f"API reachable, but business address is missing in NoCFO{meta_suffix}"
    return "ok", f"API reachable — invoicing ready{meta_suffix}"


def _describe_api_failure(exc: Exception, *, target: str) -> str:
    if isinstance(exc, NocfoHttpError):
        if exc.status == 401:
            return f"Authentication failed (HTTP 401) — check {ENV_TOKEN}"
        if exc.status == 403:
            return f"Access denied (HTTP 403) — token lacks access to configured {target}"
        if exc.status == 404:
            if target == "business":
                return f"Business not found (HTTP 404) — check {ENV_BUSINESS}"
            return f"{target} not found (HTTP 404)"
        return f"API error on {target} (HTTP {exc.status})"
    return f"API unreachable ({str(exc) or type(exc).__name__})"


def run_nocfo_doctor_check(
    *,
    nocfo_mode: str = "auto",
    projects_config: Optional[Path] = None,
    projects: Optional[Sequence[Dict[str, Any]]] = None,
    offline: bool = False,
    timeout: float = _DOCTOR_TIMEOUT_SECONDS,
    verify_business_fn: Optional[Callable[..., Dict[str, Any]]] = None,
    get_product_fn: Optional[Callable[..., Dict[str, Any]]] = None,
    get_contact_fn: Optional[Callable[..., Dict[str, Any]]] = None,
) -> NocfoDoctorReport:
    """Run read-only NoCFO health checks and return a redacted structured report."""
    mode = (nocfo_mode or "auto").strip().lower()
    if mode == "off":
        return NocfoDoctorReport(
            configured=False,
            mode=mode,
            offline=offline,
            business_status="na",
            rows=(NocfoDoctorRow("NoCFO", "na", "Disabled (off); enable with --nocfo on"),),
        )

    raw_token = os.environ.get(ENV_TOKEN) or ""
    raw_business = os.environ.get(ENV_BUSINESS) or ""
    raw_base_url = os.environ.get(ENV_BASE_URL) or ""
    cred_status = inspect_nocfo_credentials()
    creds = cred_status.credentials

    def redact(text: str) -> str:
        return _redact_text(
            text,
            creds=creds,
            raw_token=raw_token,
            raw_business=raw_business,
            raw_base_url=raw_base_url,
        )

    raw_projects = _load_projects_for_doctor(projects_config, projects)
    mapped_projects, local_mapping_issues, nocfo_project_count = _inspect_project_mappings(raw_projects)

    has_any_env = bool(
        raw_token.strip()
        or raw_business.strip()
        or raw_base_url.strip()
        or creds is not None
        or cred_status.token_source is not None
        or cred_status.config_warning
    )
    has_any_mapping = bool(mapped_projects or local_mapping_issues)

    if mode == "auto" and not has_any_env and not has_any_mapping:
        return NocfoDoctorReport(
            configured=False,
            mode=mode,
            offline=offline,
            business_status="na",
            rows=(
                NocfoDoctorRow(
                    "NoCFO",
                    "na",
                    f"Not configured (auto); set {ENV_TOKEN} and {ENV_BUSINESS}",
                ),
            ),
        )

    rows: List[NocfoDoctorRow] = []
    unique_contact_ids = sorted({m.contact_id for m in mapped_projects})
    unique_product_ids = sorted({m.product_id for m in mapped_projects})

    if creds is None:
        missing_vars = list(cred_status.missing)
        if not has_any_env and has_any_mapping and mode == "auto":
            detail = (
                f"Mappings found for {nocfo_project_count} project(s), "
                f"but {ENV_TOKEN} and {ENV_BUSINESS} are not set"
            )
            biz_status = "warn"
        elif len(missing_vars) == 1:
            if missing_vars[0] == ENV_BUSINESS and cred_status.token_source == "nocfo_cli":
                detail = f"Missing {ENV_BUSINESS} (token found via nocfo auth)"
            else:
                present_var = ENV_BUSINESS if missing_vars[0] == ENV_TOKEN else ENV_TOKEN
                detail = f"Missing {missing_vars[0]} ({present_var} is set)"
            biz_status = "fail"
        else:
            detail = f"Missing {ENV_TOKEN} and {ENV_BUSINESS}"
            biz_status = "fail"
        if ENV_TOKEN in missing_vars and cred_status.config_warning:
            detail = f"{detail} — {cred_status.config_warning}"
        rows.append(NocfoDoctorRow("NoCFO", biz_status, redact(detail)))
        if local_mapping_issues:
            rows.append(
                NocfoDoctorRow("NoCFO mappings", "warn", redact("; ".join(local_mapping_issues)))
            )
        return NocfoDoctorReport(
            configured=True,
            mode=mode,
            offline=offline,
            business_status=biz_status,
            rows=tuple(rows),
            mapped_projects=len(mapped_projects),
            total_contacts=len(unique_contact_ids),
            total_products=len(unique_product_ids),
        )

    format_issues = _validate_credentials_format(creds)
    if format_issues:
        rows.append(NocfoDoctorRow("NoCFO", "fail", redact("; ".join(format_issues))))
        if local_mapping_issues:
            rows.append(
                NocfoDoctorRow("NoCFO mappings", "warn", redact("; ".join(local_mapping_issues)))
            )
        return NocfoDoctorReport(
            configured=True,
            mode=mode,
            offline=offline,
            business_status="fail",
            rows=tuple(rows),
            mapped_projects=len(mapped_projects),
            total_contacts=len(unique_contact_ids),
            total_products=len(unique_product_ids),
        )

    if offline:
        rows.append(
            NocfoDoctorRow(
                "NoCFO",
                "ok",
                redact("Credentials present; live API check skipped (--offline)"),
            )
        )
        if local_mapping_issues:
            rows.append(
                NocfoDoctorRow("NoCFO mappings", "warn", redact("; ".join(local_mapping_issues)))
            )
        elif mapped_projects:
            rows.append(
                NocfoDoctorRow(
                    "NoCFO mappings",
                    "ok",
                    redact(
                        f"{len(mapped_projects)} project(s) mapped "
                        f"({len(unique_contact_ids)} contact(s), {len(unique_product_ids)} product(s)); "
                        "remote readiness skipped (--offline)"
                    ),
                )
            )
        else:
            rows.append(
                NocfoDoctorRow(
                    "NoCFO mappings",
                    "na",
                    "No projects mapped yet — add nocfo_contact_id and nocfo_product_id in timelog_projects.json",
                )
            )
        return NocfoDoctorReport(
            configured=True,
            mode=mode,
            offline=True,
            business_status="skipped",
            rows=tuple(rows),
            mapped_projects=len(mapped_projects),
            total_contacts=len(unique_contact_ids),
            total_products=len(unique_product_ids),
        )

    # Live read-only GET checks
    business_fn = verify_business_fn or verify_business_access
    product_fn = get_product_fn or get_product
    contact_fn = get_contact_fn or get_contact

    try:
        business = business_fn(creds, timeout=timeout)
    except Exception as exc:  # noqa: BLE001 - doctor never crashes on remote API errors
        rows.append(
            NocfoDoctorRow("NoCFO", "fail", redact(_describe_api_failure(exc, target="business")))
        )
        if local_mapping_issues:
            rows.append(
                NocfoDoctorRow("NoCFO mappings", "warn", redact("; ".join(local_mapping_issues)))
            )
        return NocfoDoctorReport(
            configured=True,
            mode=mode,
            offline=False,
            business_status="fail",
            rows=tuple(rows),
            mapped_projects=len(mapped_projects),
            total_contacts=len(unique_contact_ids),
            total_products=len(unique_product_ids),
        )

    biz_status, biz_detail = _format_business_row(business)
    rows.append(NocfoDoctorRow("NoCFO", biz_status, redact(biz_detail)))

    if not mapped_projects and not local_mapping_issues:
        rows.append(
            NocfoDoctorRow(
                "NoCFO mappings",
                "na",
                "No projects mapped yet — add nocfo_contact_id and nocfo_product_id in timelog_projects.json",
            )
        )
        return NocfoDoctorReport(
            configured=True,
            mode=mode,
            offline=False,
            business_status=biz_status,
            rows=tuple(rows),
        )

    # Validate mapped products (VAT/rate/price) via read-only GET
    product_issues: List[str] = list(local_mapping_issues)
    valid_products = 0
    for pid in unique_product_ids:
        try:
            product = product_fn(creds, pid, timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            product_issues.append(_describe_api_failure(exc, target=f"product {pid}"))
            continue
        bad_fields = _validate_product_record(product)
        if bad_fields:
            product_issues.append(f"product {pid} missing/invalid {', '.join(bad_fields)}")
        else:
            valid_products += 1

    if product_issues:
        rows.append(
            NocfoDoctorRow("NoCFO mappings", "warn", redact("; ".join(product_issues)))
        )
    else:
        rows.append(
            NocfoDoctorRow(
                "NoCFO mappings",
                "ok",
                redact(
                    f"{len(mapped_projects)} project(s) mapped; "
                    f"{valid_products}/{len(unique_product_ids)} product(s) valid (VAT/price OK)"
                ),
            )
        )

    # Validate mapped contacts (recipient invoice readiness / HTTP 412 precheck) via read-only GET
    if not unique_contact_ids:
        return NocfoDoctorReport(
            configured=True,
            mode=mode,
            offline=False,
            business_status=biz_status,
            rows=tuple(rows),
            mapped_projects=len(mapped_projects),
            valid_products=valid_products,
            total_products=len(unique_product_ids),
        )

    projects_by_contact: Dict[int, List[str]] = {}
    for item in mapped_projects:
        projects_by_contact.setdefault(item.contact_id, []).append(item.name)

    contact_issues: List[str] = []
    ready_contacts = 0
    einvoice_ready_count = 0
    email_ready_count = 0

    for cid in unique_contact_ids:
        project_names = projects_by_contact.get(cid, [])
        try:
            contact = contact_fn(creds, cid, timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            proj_note = f" ({', '.join(project_names)})" if project_names else ""
            contact_issues.append(_describe_api_failure(exc, target=f"contact {cid}{proj_note}"))
            continue
        assessment = _assess_contact_readiness(cid, contact, project_names)
        if assessment.ready:
            ready_contacts += 1
            if assessment.einvoice_ready:
                einvoice_ready_count += 1
            if assessment.email_ready:
                email_ready_count += 1
        elif assessment.issue:
            contact_issues.append(assessment.issue)

    delivery_parts: List[str] = []
    if einvoice_ready_count:
        delivery_parts.append(f"{einvoice_ready_count} e-invoice")
    if email_ready_count:
        delivery_parts.append(f"{email_ready_count} email")
    delivery_suffix = f" ({', '.join(delivery_parts)})" if delivery_parts else ""

    if contact_issues:
        summary_prefix = f"{ready_contacts}/{len(unique_contact_ids)} contact(s) invoice-ready"
        rows.append(
            NocfoDoctorRow(
                "NoCFO recipients",
                "warn",
                redact(f"{summary_prefix}; {'; '.join(contact_issues)}"),
            )
        )
    else:
        rows.append(
            NocfoDoctorRow(
                "NoCFO recipients",
                "ok",
                redact(f"{ready_contacts}/{len(unique_contact_ids)} contact(s) invoice-ready{delivery_suffix}"),
            )
        )

    return NocfoDoctorReport(
        configured=True,
        mode=mode,
        offline=False,
        business_status=biz_status,
        rows=tuple(rows),
        mapped_projects=len(mapped_projects),
        ready_contacts=ready_contacts,
        total_contacts=len(unique_contact_ids),
        valid_products=valid_products,
        total_products=len(unique_product_ids),
    )


def add_nocfo_doctor_rows(
    table: Table,
    *,
    nocfo_mode: str = "auto",
    projects_config: Optional[Path] = None,
    projects: Optional[Sequence[Dict[str, Any]]] = None,
    offline: bool = False,
    ok_icon: str = OK_ICON,
    warn_icon: str = WARN_ICON,
    fail_icon: str = FAIL_ICON,
    na_icon: str = NA_ICON,
    style_muted: str = STYLE_MUTED,
    timeout: float = _DOCTOR_TIMEOUT_SECONDS,
) -> NocfoDoctorReport:
    """Run read-only NoCFO checks and append diagnostic rows to the doctor table."""
    report = run_nocfo_doctor_check(
        nocfo_mode=nocfo_mode,
        projects_config=projects_config,
        projects=projects,
        offline=offline,
        timeout=timeout,
    )
    icons = {
        "ok": ok_icon,
        "warn": warn_icon,
        "fail": fail_icon,
        "na": na_icon,
    }
    for row in report.rows:
        icon = icons.get(row.status, na_icon)
        escaped = markup.escape(row.detail)
        table.add_row(row.label, icon, f"[{style_muted}]{escaped}[/{style_muted}]")
    return report
