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
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        return raw[1:-1]
    return raw


def _key_line(lines: list[str], key: str) -> Optional[int]:
    pattern = re.compile(rf"^{re.escape(key)}:(?:[ \t]|$)")
    hits = [i for i, line in enumerate(lines) if pattern.match(line)]
    if len(hits) > 1:
        raise CustomerFileError(f"{key} appears {len(hits)} times")
    return hits[0] if hits else None


def _scalar(lines: list[str], key: str) -> Optional[str]:
    i = _key_line(lines, key)
    if i is None:
        return None
    value = lines[i].split(":", 1)[1].strip()
    if value == "":
        raise CustomerFileError(f"{key} is a block, not a scalar")
    return _value(value)


def _value(raw: str) -> str:
    """One scalar: a quoted value up to its closing quote, else up to a ` #` comment."""
    raw = raw.strip()
    if raw[:1] in ("\"", "'"):
        end = raw.find(raw[0], 1)
        if end > 0:
            return raw[1:end]
    return _unquote(raw.split(" #", 1)[0])


def _list_span(lines: list[str], key: str) -> Optional[tuple[int, int]]:
    """(key line, end exclusive) of a ``key:`` + ``- item`` block, or None if absent."""
    i = _key_line(lines, key)
    if i is None:
        return None
    if lines[i].split(":", 1)[1].split(" #", 1)[0].strip() != "":
        raise CustomerFileError(f"{key} has an inline value; expected a list of '- item' lines")
    end = i + 1
    while end < len(lines) and re.match(r"^[ \t]*-[ \t]*\S", lines[end]):
        end += 1
    return i, end


def _list(lines: list[str], key: str) -> list[str]:
    span = _list_span(lines, key)
    if span is None:
        return []
    return [_value(re.sub(r"^[ \t]*-[ \t]*", "", line)) for line in lines[span[0] + 1 : span[1]]]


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


def yaml_scalar(value: str) -> str:
    """A one-line value both YAML and the briox-buddy reader read back unchanged."""
    text = " ".join(str(value).split())
    if not text:
        raise CustomerFileError("value cannot be empty")
    if any(ch in text for ch in "\"\\") or len(text) > 200:
        raise CustomerFileError('names may not contain " or \\ and are at most 200 characters')
    if _PLAIN_SAFE.fullmatch(text) and ": " not in text and not text.endswith(":"):
        return text
    return f'"{text}"'


def format_rate(rate: float) -> str:
    return f"{rate:.2f}".rstrip("0").rstrip(".")


def _set_scalar(lines: list[str], key: str, rendered: Optional[str]) -> None:
    i = _key_line(lines, key)
    if i is not None and lines[i].split(":", 1)[1].strip() == "":
        raise CustomerFileError(f"{key} is a block, not a scalar")
    if rendered is None:
        if i is not None:
            del lines[i]
        return
    new = f"{key}: {rendered}"
    if i is None:
        lines.append(new)
    else:
        comment = lines[i].split(" #", 1)[1] if " #" in lines[i] else None
        lines[i] = f"{new} #{comment}" if comment is not None else new


def _set_list(lines: list[str], key: str, items: list[str]) -> None:
    span = _list_span(lines, key)
    block = [f"{key}:"] + [f"  - {yaml_scalar(item)}" for item in items]
    if span is None:
        lines.extend(block)
    else:
        lines[span[0] : span[1]] = block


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


def apply_change(text: str, change: CustomerChange) -> str:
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
        keys = _list(lines, "gittan_customer_keys")
        drop = {k.strip() for k in change.remove_keys}
        keys = [k for k in keys if k.strip() not in drop]
        for key in change.add_keys:
            if key not in keys:
                keys.append(key)
        if not keys:
            raise CustomerFileError("a customer needs at least one customer key, or no project can bill to it")
        _set_list(lines, "gittan_customer_keys", keys)
    return "\n".join(lines) + "\n"


def write_customer(path: Path, text: str) -> Optional[Path]:
    """Atomic write; returns the backup path when an existing file was replaced."""
    path.parent.mkdir(parents=True, exist_ok=True)
    backup = None
    if path.is_file():
        ts = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")
        backup = path.parent / ".backup" / f"{path.stem}.{ts}.yaml"
        backup.parent.mkdir(exist_ok=True)
        shutil.copy2(path, backup)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp_", suffix=".yaml")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return backup
