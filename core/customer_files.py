"""Read and edit the operator's customer files (``<gittan data dir>/invoice/customers/*.yaml``).

These files are the billing layer: display name, hourly rate, billing model,
which project ``customer`` values belong to the customer, and which periods are
already invoiced. They are hand-written YAML and may hold more than Gittan uses,
including comments, so this module never rewrites a file wholesale. It edits
only the top-level keys it owns, line by line, and refuses when one of those
keys is written in a shape it does not understand rather than guess.

Deliberately not a YAML parser (Gittan has no YAML dependency). It reads exactly
what ``briox-buddy/dev/build-billing.mjs`` reads: ``key: scalar`` and ``key:``
followed by ``- item`` lines.
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

from core.config import gittan_data_dir

SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_PLAIN_SAFE = re.compile(r"[^\s\"'#&*!|>%@`{}\[\],:?-][^\"#\n\\]*")


# Plain strings a YAML parser would read as another type (number, bool, null, date, time).
_YAML_TYPED = re.compile(
    r"(?i:true|false|yes|no|on|off|y|n|null|~)|[-+.\d].*",
)


class CustomerFileError(ValueError):
    """A customer file or value this module will not touch."""


@dataclass
class Customer:
    slug: str
    display_name: Optional[str] = None
    billing_model: Optional[str] = None
    hourly_rate_eur: Optional[float] = None
    customer_keys: list[str] = field(default_factory=list)
    invoiced_periods: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "slug": self.slug,
            "display_name": self.display_name,
            "billing_model": self.billing_model,
            "hourly_rate_eur": self.hourly_rate_eur,
            "customer_keys": list(self.customer_keys),
            "invoiced_periods": list(self.invoiced_periods),
        }


def customers_dir(data_dir: Optional[Path] = None) -> Path:
    return (data_dir or gittan_data_dir()) / "invoice" / "customers"


def _unquote(raw: str) -> str:
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] == "'":
        return raw[1:-1].replace("''", "'")
    if len(raw) >= 2 and raw[0] == raw[-1] == '"':
        if "\\" in raw:
            raise CustomerFileError("a double-quoted value with \\ escapes; write it without escapes")
        return raw[1:-1]
    return raw


def _key_line(lines: list[str], key: str) -> Optional[int]:
    quoted = re.compile(rf"""^(["']){re.escape(key)}\1[ \t]*:""")
    if any(quoted.match(line) for line in lines):
        raise CustomerFileError(f"{key} is written as a quoted key; write it without quotes")
    spaced = re.compile(rf"^{re.escape(key)}[ \t]+:")
    if any(spaced.match(line) for line in lines):
        raise CustomerFileError(f"{key} has a space before its ':'; write it as '{key}:'")
    pattern = re.compile(rf"^{re.escape(key)}:(?:[ \t]|$)")
    hits = [i for i, line in enumerate(lines) if pattern.match(line)]
    if len(hits) > 1:
        raise CustomerFileError(f"{key} appears {len(hits)} times")
    return hits[0] if hits else None


def _split_comment(raw: str) -> tuple[str, Optional[str]]:
    """(value, comment text after '#') for the part after ``key:``. A ``#`` inside quotes is value."""
    raw = raw.strip()
    start = 0
    if raw[:1] == '"':
        close = raw.find('"', 1)
        start = close + 1 if close > 0 else 0
    elif raw[:1] == "'":
        # In single quotes, '' is an escaped apostrophe, not the closing quote.
        close = 1
        while True:
            close = raw.find("'", close)
            if close < 0 or raw[close + 1 : close + 2] != "'":
                break
            close += 2
        start = close + 1 if close > 0 else 0
    if raw[start:].startswith("#") and start == 0:
        return "", raw[1:]
    cut = raw.find(" #", start)
    if cut < 0:
        cut = raw.find("\t#", start)
    if cut < 0:
        return raw, None
    return raw[:cut].rstrip(), raw[cut:].lstrip()[1:]


def _is_item(line: str) -> bool:
    return bool(re.match(r"^[ \t]*-[ \t]*\S", line))


def _is_note(line: str) -> bool:
    """Blank or comment-only line."""
    return not line.strip() or line.lstrip().startswith("#")


def _scalar_line(lines: list[str], key: str) -> Optional[int]:
    """Line of a one-line ``key: value``. Refuses block (``|``, ``>``, nested) and continued values."""
    i = _key_line(lines, key)
    if i is None:
        return None
    value, _ = _split_comment(lines[i].split(":", 1)[1])
    if value == "" or value[:1] in "|>":
        raise CustomerFileError(f"{key} is a block, not a one-line value")
    # The next content line, past blank and comment lines: indented means the value continues.
    j = i + 1
    while j < len(lines) and _is_note(lines[j]):
        j += 1
    if j < len(lines) and lines[j][:1] in (" ", "\t"):
        raise CustomerFileError(f"{key} continues on the next line; write it on one line")
    return i


def _scalar(lines: list[str], key: str) -> Optional[str]:
    i = _scalar_line(lines, key)
    if i is None:
        return None
    return _value(lines[i].split(":", 1)[1])


def _value(raw: str) -> str:
    """One scalar: a quoted value up to its closing quote, else up to a ` #` comment."""
    value, _ = _split_comment(raw)
    return _unquote(value)


def _list_span(lines: list[str], key: str) -> Optional[tuple[int, int]]:
    """(key line, end exclusive) of a ``key:`` + ``- item`` block, or None if absent."""
    i = _key_line(lines, key)
    if i is None:
        return None
    if _split_comment(lines[i].split(":", 1)[1])[0] != "":
        raise CustomerFileError(f"{key} has an inline value; expected a list of '- item' lines")
    # Items may be separated by blank or comment lines; the list ends at the last item.
    end = i + 1
    j = i + 1
    indent: Optional[str] = None
    while j < len(lines):
        line = lines[j]
        if _is_item(line):
            lead = line[: len(line) - len(line.lstrip())]
            if indent is None:
                indent = lead
            if lead != indent or line.lstrip()[1:].strip()[:1] in ("|", ">", "{", "["):
                raise CustomerFileError(f"{key} has an item this editor does not understand")
            end = j + 1
        elif not _is_note(line):
            if line[:1] in (" ", "\t") and indent is not None:
                # An indented line after an item continues that item (or nests under it).
                raise CustomerFileError(f"{key} has an item that continues on the next line")
            break
        j += 1
    return i, end


def _list(lines: list[str], key: str) -> list[str]:
    span = _list_span(lines, key)
    if span is None:
        return []
    return [_item_value(line) for line in lines[span[0] + 1 : span[1]] if _is_item(line)]


def _item_value(line: str) -> str:
    return _value(re.sub(r"^[ \t]*-[ \t]*", "", line))


def parse_customer(slug: str, text: str) -> Customer:
    lines = text.splitlines()
    rate_raw = _scalar(lines, "hourly_rate_eur")
    rate: Optional[float] = None
    if rate_raw is not None:
        try:
            rate = float(rate_raw)
        except ValueError as exc:
            raise CustomerFileError("hourly_rate_eur is not a number") from exc
    return Customer(
        slug=slug,
        display_name=_scalar(lines, "display_name"),
        billing_model=_scalar(lines, "billing_model"),
        hourly_rate_eur=rate,
        customer_keys=_list(lines, "gittan_customer_keys"),
        invoiced_periods=_list(lines, "invoiced_ledger_ids"),
    )


def load_customers(data_dir: Optional[Path] = None) -> tuple[list[Customer], list[str]]:
    """All parseable customers, plus one message per file that could not be read."""
    folder = customers_dir(data_dir)
    if not folder.is_dir():
        return [], []
    customers: list[Customer] = []
    problems: list[str] = []
    for path in sorted(folder.glob("*.yaml")):
        try:
            customers.append(parse_customer(path.stem, path.read_text(encoding="utf-8")))
        except (OSError, UnicodeDecodeError, CustomerFileError) as exc:
            problems.append(f"{path.name}: {exc}")
    return customers, problems


def yaml_scalar(value: str, *, collapse: bool = True) -> str:
    """A one-line value both YAML and the briox-buddy reader read back unchanged.

    ``collapse`` folds runs of spaces (display names). Customer keys pass False:
    they must match a project's ``customer`` value exactly.
    """
    text = " ".join(str(value).split()) if collapse else str(value).strip()
    if re.search(r"[\t\r\n]", text):
        raise CustomerFileError("value must be on one line")
    if not text:
        raise CustomerFileError("value cannot be empty")
    if any(ch in text for ch in "\"\\") or len(text) > 200:
        raise CustomerFileError('names may not contain " or \\ and are at most 200 characters')
    if _PLAIN_SAFE.fullmatch(text) and ": " not in text and not text.endswith(":") and not _YAML_TYPED.fullmatch(text):
        return text
    return f'"{text}"'


def format_rate(rate: float) -> str:
    return f"{rate:.2f}".rstrip("0").rstrip(".")


def _set_scalar(lines: list[str], key: str, rendered: Optional[str]) -> None:
    i = _scalar_line(lines, key)
    if rendered is None:
        if i is not None:
            del lines[i]
        return
    new = f"{key}: {rendered}"
    if i is None:
        lines.append(new)
    else:
        _, comment = _split_comment(lines[i].split(":", 1)[1])
        lines[i] = f"{new} #{comment}" if comment is not None else new


def _edit_list(lines: list[str], key: str, add: list[str], remove: set[str]) -> None:
    """Drop items whose value is in ``remove`` and append ``add`` after the last item.
    The heading, other items and every comment or blank line stay as they are."""
    span = _list_span(lines, key)
    if span is None:
        lines.extend([f"{key}:"] + [f"  - {yaml_scalar(item, collapse=False)}" for item in add])
        return
    head, end = span
    body = lines[head + 1 : end]
    items = [line for line in body if _is_item(line)]
    indent = re.match(r"^([ \t]*)-", items[0]).group(1) if items else "  "
    kept = [line for line in body if not (_is_item(line) and _item_value(line).strip() in remove)]
    last = max((n for n, line in enumerate(kept) if _is_item(line)), default=-1)
    kept[last + 1 : last + 1] = [f"{indent}- {yaml_scalar(item, collapse=False)}" for item in add]
    lines[head + 1 : end] = kept


@dataclass
class CustomerChange:
    display_name: Optional[str] = None
    billing_model: Optional[str] = None
    #: None = leave, "" = remove the rate, float = set
    hourly_rate_eur: Optional[float | str] = None
    add_keys: list[str] = field(default_factory=list)
    remove_keys: list[str] = field(default_factory=list)

    def empty(self) -> bool:
        return (
            self.display_name is None and self.billing_model is None and self.hourly_rate_eur is None
            and not self.add_keys and not self.remove_keys
        )


def read_customer_text(path: Path) -> str:
    """File text with its own line endings kept (no newline translation)."""
    with open(path, encoding="utf-8", newline="") as handle:
        return handle.read()


def apply_change(text: str, change: CustomerChange) -> str:
    """Edit owned keys; untouched lines, line endings and the final newline stay as they were."""
    newline = "\r\n" if "\r\n" in text else "\n"
    final = text.endswith(("\n", "\r")) or text == ""
    lines = text.splitlines()
    if change.display_name is not None:
        _set_scalar(lines, "display_name", yaml_scalar(change.display_name))
    if change.billing_model is not None:
        _set_scalar(lines, "billing_model", yaml_scalar(change.billing_model))
    if change.hourly_rate_eur == "":
        _set_scalar(lines, "hourly_rate_eur", None)
    elif change.hourly_rate_eur is not None:
        _set_scalar(lines, "hourly_rate_eur", format_rate(float(change.hourly_rate_eur)))
    if change.add_keys or change.remove_keys:
        current = _list(lines, "gittan_customer_keys")
        drop = {k.strip() for k in change.remove_keys}
        kept = [k for k in current if k.strip() and k.strip() not in drop]
        add: list[str] = []
        for key in change.add_keys:
            if key not in kept and key not in add:
                add.append(key)
        if not kept and not add:
            raise CustomerFileError("a customer needs at least one customer key, or no project can bill to it")
        _edit_list(lines, "gittan_customer_keys", add, drop)
    return newline.join(lines) + (newline if final else "")


def write_customer(path: Path, text: str) -> Optional[Path]:
    """Atomic write; returns the backup path when an existing file was replaced."""
    path.parent.mkdir(parents=True, exist_ok=True)
    backup = None
    if path.is_file():
        ts = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")
        folder = path.parent / ".backup"
        folder.mkdir(exist_ok=True)
        # Unique per save, so two saves in one second never overwrite a backup.
        fd, name = tempfile.mkstemp(dir=folder, prefix=f"{path.stem}.{ts}.", suffix=".yaml")
        os.close(fd)
        backup = Path(name)
        shutil.copy2(path, backup)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp_", suffix=".yaml")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return backup


def billing_layer(config_payload: dict, data_dir: Optional[Path] = None) -> dict:
    """Customers with their rates, and which customer each project is billed to."""
    customers, problems = load_customers(data_dir)
    project_to_customer: dict[str, str] = {}
    for profile in config_payload.get("projects", []):
        if not isinstance(profile, dict):
            continue
        customer = str(profile.get("customer") or "").strip()
        if not customer:
            continue
        for key in (profile.get("name"), profile.get("project_id"), profile.get("canonical_project")):
            if key:
                project_to_customer[str(key)] = customer
    return {
        "schema_version": "1",
        "customers": [c.as_dict() for c in customers],
        "projectToCustomer": project_to_customer,
        "problems": problems,
    }
