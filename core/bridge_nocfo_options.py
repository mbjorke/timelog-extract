"""Bridge route ``nocfo-options``: the contacts and products a person can pick from.

Linking a customer to NoCFO needs a contact id and a product id, numbers NoCFO
does not show in an obvious place. This read-only list lets hive offer names
instead. It answers with ids, names, prices and which invoicing details a contact
still lacks, never with addresses or business ids.
"""

from __future__ import annotations

from pathlib import Path
from time import monotonic
from typing import Any, Dict, Optional

from core.nocfo_client import (
    NocfoHttpError,
    inspect_nocfo_credentials,
    list_contacts,
    list_products,
)
from core.nocfo_invoice import missing_receiver_fields

# For both lists together: the person is waiting in front of an empty picker.
_TIMEOUT_SECONDS = 20.0


def _name(record: Dict[str, Any]) -> str:
    return str(record.get("name") or "").strip() or f"#{record.get('id')}"


def _has_id(record: Dict[str, Any]) -> bool:
    return isinstance(record.get("id"), int) and not isinstance(record.get("id"), bool)


def _price(product: Dict[str, Any]) -> Optional[float]:
    """The unit price without VAT, chosen the way a draft row chooses it."""
    for key in ("vat_exclusive_amount", "amount"):
        value = product.get(key)
        if value is not None:
            try:
                return float(value)
            except (TypeError, ValueError):
                return None
    return None


def nocfo_options(data_dir: Optional[Path]) -> Dict[str, Any]:
    from core.nocfo_store import nocfo_store_path

    creds = inspect_nocfo_credentials(gittan_store_path=nocfo_store_path(data_dir)).credentials
    if creds is None:
        return {"ok": False, "data": {"code": "missing_credentials"}}
    try:
        deadline = monotonic() + _TIMEOUT_SECONDS
        contacts, more_contacts = list_contacts(creds, deadline=deadline)
        products, more_products = list_products(creds, deadline=deadline)
    except NocfoHttpError as exc:
        return {"ok": False, "data": {"code": "nocfo_read_error", "httpStatus": exc.status}}
    except (RuntimeError, OSError, ValueError):
        return {"ok": False, "data": {"code": "nocfo_read_error"}}
    return {
        "ok": True,
        "data": {
            "code": "ok",
            "contacts": sorted(
                (
                    {"id": c["id"], "name": _name(c), "missingFields": missing_receiver_fields(c)}
                    for c in contacts
                    if _has_id(c)
                ),
                key=lambda c: c["name"].lower(),
            ),
            "products": sorted(
                (
                    {"id": p["id"], "name": _name(p), "unit": str(p.get("unit") or ""), "price": _price(p)}
                    for p in products
                    if _has_id(p)
                ),
                key=lambda p: p["name"].lower(),
            ),
            "truncated": more_contacts or more_products,
        },
    }
