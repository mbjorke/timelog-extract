"""Bridge operation for `/__gittan/invoice-lines` (AI-suggested invoice text per project and day).

- ``status``: which AI is configured and where a prompt to it goes.
- ``suggest``: one text per row from that AI (``core/invoice_lines.py``). Saves nothing.
- ``save``: the texts the person accepted, stored on every block they cover.
  Corrected clock times on those blocks are kept.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.block_edits import (
    BlockEdit,
    append_block_edits,
    block_edits_path,
    load_block_edits,
    with_customers,
)
from core.bridge_block_edits import edits_snapshot
from core.bridge_reported import MAX_ORIGIN_REFS, BadRequest, parse_day, parse_text
from core.invoice_lines import (
    MAX_LINES,
    InvoiceLinesError,
    LineItem,
    destination,
    parse_answer,
    suggest_prompt,
)
from core.summarize import SummarizeError, configured_command, run_ai


def _objects(value: object, label: str) -> List[dict]:
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_LINES or not all(isinstance(v, dict) for v in value):
        raise BadRequest(f"{label} must be a list of 1-{MAX_LINES} objects")
    return value


def _parse_rows(value: object) -> List[LineItem]:
    items = []
    for row in _objects(value, "rows"):
        title, evidence = row.get("title", ""), row.get("evidence") or []
        if not isinstance(title, str) or not isinstance(evidence, list) or not all(isinstance(e, str) for e in evidence):
            raise BadRequest("title must be a string and evidence a list of strings")
        items.append(
            LineItem(parse_text(row.get("id"), "id"), parse_day(row.get("day"), "day"),
                     parse_text(row.get("project"), "project"), title, evidence)
        )
    if len({item.id for item in items}) != len(items):
        raise BadRequest("each id may appear once")
    return items


def _parse_lines(value: object) -> Dict[str, Optional[str]]:
    """Text per block ref."""
    out: Dict[str, Optional[str]] = {}
    for line in _objects(value, "lines"):
        refs, text = line.get("refs"), line.get("text")
        if not isinstance(refs, list) or not 1 <= len(refs) <= MAX_ORIGIN_REFS:
            raise BadRequest(f"refs must be a list of 1-{MAX_ORIGIN_REFS} block refs")
        if not isinstance(text, str):
            raise BadRequest("text must be a string")
        for ref in refs:
            try:
                BlockEdit(ref, text=text.strip() or None)
            except ValueError as exc:
                raise BadRequest(str(exc)) from None
            if ref in out:
                raise BadRequest("each ref may appear once")
            out[ref] = text.strip() or None
    return out


def _status(data_dir: Optional[Path]) -> Dict[str, Any]:
    command = configured_command(data_dir)
    if command is None:
        return {"configured": False, "engine": None, "destination": None}
    return {"configured": True, "engine": Path(command[0]).name, "destination": destination(command)}


def handle_invoice_lines(
    body: dict, *, billing: Callable[[], dict], data_dir: Optional[Path], lock: threading.Lock
) -> Tuple[int, dict]:
    action = body.get("action")
    try:
        if action == "status":
            return 200, {"ok": True, "data": _status(data_dir), "output": ""}
        if action == "suggest":
            items = _parse_rows(body.get("rows"))
            status = _status(data_dir)
            prompt, learned = suggest_prompt(items, billing(), language=body.get("language", "sv"), data_dir=data_dir)
            answer = run_ai(prompt, data_dir)
            if not answer["ok"]:
                return 200, {"ok": False, "data": status, "output": answer["error"]}
            texts = parse_answer(answer["text"], len(items))
            lines = [{"id": item.id, "text": text} for item, text in zip(items, texts)]
            return 200, {"ok": True, "data": {**status, "lines": lines, "learnedFrom": learned}, "output": ""}
        if action == "save":
            texts_by_ref = _parse_lines(body.get("lines"))
            customers = billing().get("projectToCustomer") or {}
            with lock:
                # load_block_edits treats an unreadable store as empty, which would drop corrected times here.
                if block_edits_path(data_dir).exists():
                    block_edits_path(data_dir).read_bytes()
                now = load_block_edits(data_dir)
                edits = [
                    BlockEdit(ref, now[ref].start if ref in now else None, now[ref].end if ref in now else None, text)
                    for ref, text in texts_by_ref.items()
                ]
                append_block_edits(with_customers(edits, customers, data_dir=data_dir), data_dir=data_dir)
            return 200, {"ok": True, "data": edits_snapshot(data_dir), "output": ""}
    except (BadRequest, InvoiceLinesError, SummarizeError) as exc:
        return 400, {"error": str(exc)}
    except OSError as exc:
        return 200, {"ok": False, "data": None, "output": f"Could not save the invoice text: {exc}"}
    return 400, {"error": "action must be status, suggest or save"}
