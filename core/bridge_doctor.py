"""``GET /__gittan/doctor``: ``gittan doctor --json`` for the web view's health card.

Read-only. Runs offline by default (no GitHub/NoCFO calls) so the card is quick
and makes no network request; ``?live=1`` adds the live API checks.
"""

from __future__ import annotations

import json
from typing import Callable
from urllib.parse import parse_qsl

Runner = Callable[[list[str]], tuple[bool, str]]


def doctor_args(query: str) -> list[str]:
    params = dict(parse_qsl(query or "", keep_blank_values=True))
    live = params.get("live") in ("1", "true")
    return ["doctor", "--json"] + ([] if live else ["--offline"])


def run_doctor(runner: Runner, query: str) -> tuple[int, dict]:
    ok, output = runner(doctor_args(query))
    data = None
    if ok:
        try:
            data = json.loads(output)
        except ValueError:
            data = None
    good = ok and isinstance(data, dict)
    return 200, {"ok": good, "data": data, "output": "" if good else output[:500]}
