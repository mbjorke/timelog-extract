"""What the assistant needs to write to one customer the way the person usually does.

Read-only, for the one customer an invoice basis is for. Everything stays in the
person's own Gittan folder, next to the customer file:

- ``<slug>.report.md``: rules for the email and the day list, in the person's words:
  who it goes to, the greeting, what a fixed fee covers, how hours are rounded.
  Hours stay, since such rules need them; sums with a currency become "…".
- ``<slug>.style.md``: wording of invoice lines. Lines with hours or money are left
  out here too, as ``core/invoice_lines.py`` promises.
- Lines the person accepted for this customer before.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

from core.customer_files import customers_dir, load_customers
from core.invoice_lines import earlier_lines, style_notes, without_prices

_LOGGER = logging.getLogger(__name__)

MAX_REPORT_CHARS = 12000


def _shown(path: Path) -> str:
    """The path with ``~`` for the home folder, so the person's user name stays here."""
    try:
        return f"~/{path.relative_to(Path.home()).as_posix()}"
    except (ValueError, RuntimeError):
        return str(path)


def _report_rules(path: Path) -> Dict[str, Any]:
    try:
        text = without_prices(path.read_text(encoding="utf-8")).strip()
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as exc:
        # The file name and the error text name the customer, so neither is logged.
        _LOGGER.warning("Could not read a customer report file (%s)", type(exc).__name__)
        return {"problem": "The rules for this customer could not be read. Tell the person before writing."}
    if len(text) > MAX_REPORT_CHARS:
        # Half a rule can bill the wrong thing, so say that some are missing.
        return {
            "report_rules": text[:MAX_REPORT_CHARS],
            "problem": f"The rules are longer than {MAX_REPORT_CHARS} characters and the end is missing. Tell the person before writing.",
        }
    return {"report_rules": text} if text else {}


def writing_for(customer_keys: Iterable[str], data_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Rules and earlier lines for the customer with these keys; {} when they are not one customer."""
    keys = {key for key in customer_keys if key}
    if not keys:
        return {}
    customers, _problems = load_customers(data_dir)
    owners = [c for c in customers if keys & set(c.customer_keys)]
    if not owners:
        # No customer file, so no place for rules. One key is still one customer.
        lines = earlier_lines(sorted(keys), data_dir) if len(keys) == 1 else []
        return {"earlier_lines": lines} if lines else {}
    if len(owners) > 1 or keys - set(owners[0].customer_keys):
        return {}
    [owner] = owners
    path = customers_dir(data_dir) / f"{owner.slug}.report.md"
    out: Dict[str, Any] = {"rules_file": _shown(path), **_report_rules(path)}
    style = style_notes(owner.slug, data_dir)
    if style:
        out["line_style"] = style
    lines = earlier_lines(owner.customer_keys, data_dir)
    if lines:
        out["earlier_lines"] = lines
    return out
