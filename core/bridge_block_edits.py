"""Bridge operation for `/__gittan/block-edits` (time and invoice text of one block).

``show`` lists the corrections in force, ``set`` appends new ones to
``block-edits.jsonl`` (``core/block_edits.py``). Every item is checked before any
is written. The observed evidence and ``timelog_projects.json`` are never touched.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.block_edits import BlockEdit, append_block_edits, load_block_edits, with_customers
from core.bridge_reported import BadRequest, parse_day

MAX_EDITS = 50


def _parse_edits(value: object) -> List[BlockEdit]:
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_EDITS:
        raise BadRequest(f"edits must be a list of 1-{MAX_EDITS} items")
    out: List[BlockEdit] = []
    for item in value:
        if not isinstance(item, dict):
            raise BadRequest("each edit must be an object with ref and start/end or text")
        text = item.get("text")
        if isinstance(text, str):
            text = text.strip() or None
        try:
            out.append(BlockEdit(item.get("ref"), item.get("start"), item.get("end"), text))
        except ValueError as exc:
            raise BadRequest(str(exc)) from None
    if len({e.ref for e in out}) != len(out):
        raise BadRequest("each ref may appear once")
    return out


def edits_snapshot(data_dir: Optional[Path], start: Optional[str] = None, end: Optional[str] = None) -> Dict[str, Any]:
    edits = [
        {"ref": e.ref, "start": e.start, "end": e.end, "text": e.text}
        for _ref, e in sorted(load_block_edits(data_dir).items())
        if (start is None or e.day >= start) and (end is None or e.day <= end)
    ]
    return {"edits": edits}


def handle_block_edits(
    body: dict, *, billing: Callable[[], dict], data_dir: Optional[Path], lock: threading.Lock
) -> Tuple[int, dict]:
    action = body.get("action")
    try:
        if action == "show":
            start = parse_day(body["from"], "from") if body.get("from") is not None else None
            end = parse_day(body["to"], "to") if body.get("to") is not None else None
            return 200, {"ok": True, "data": edits_snapshot(data_dir, start, end), "output": ""}
        if action == "set":
            edits = _parse_edits(body.get("edits"))
            customers = (billing().get("projectToCustomer") or {}) if any(e.text for e in edits) else {}
            with lock:
                edits = with_customers(edits, customers, data_dir=data_dir)
                append_block_edits(edits, data_dir=data_dir)
            return 200, {"ok": True, "data": edits_snapshot(data_dir), "output": ""}
    except BadRequest as exc:
        return 400, {"error": str(exc)}
    except OSError as exc:
        return 200, {"ok": False, "data": None, "output": f"Could not save the block: {exc}"}
    return 400, {"error": "action must be show or set"}
