#!/usr/bin/env python3
"""Append Claude Code cloud-session turns to the gittan data repo.

Run by the scheduled cloud sync (docs/runbooks/device-session-capture.md →
"Phone and web sessions"). Reads JSON lines — one per message the operator
typed, ``{"at", "session", "platform", "repo"}`` — from a file or stdin, and
appends the new ones to ``<data dir>/cloud-sessions/YYYY-MM.jsonl``. Idempotent:
a turn already on file is skipped.

    python scripts/cloud_sessions_append.py turns.jsonl --data-dir ~/.gittan

Or straight from saved ``list_events`` pages, so message text never has to be
copied by hand (prints ``has_more`` / ``first_id`` for paging backwards)::

    python scripts/cloud_sessions_append.py --data-dir ~/.gittan \
        --from-events page.json --session session_01... --repo owner/name
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from collectors.cloud_sessions import append_turns, turns_from_events_text  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("turns", nargs="?", default="-", help="JSONL file, or - for stdin")
    parser.add_argument("--data-dir", required=True, help="clone of the private gittan data repo")
    parser.add_argument("--from-events", action="append", default=[], metavar="FILE",
                        help="saved list_events page (repeatable); needs --session")
    parser.add_argument("--session", default="", help="session id for --from-events")
    parser.add_argument("--repo", default="", help="owner/name the session worked in")
    args = parser.parse_args(argv)
    if args.from_events:
        if not args.session:
            parser.error("--from-events needs --session")
        rows, paging = [], {}
        for page_file in args.from_events:
            page = turns_from_events_text(
                Path(page_file).read_text(encoding="utf-8"), session=args.session, repo=args.repo
            )
            rows.extend(page["turns"])
            paging = {"has_more": page["has_more"], "first_id": page["first_id"]}
        result = append_turns(Path(args.data_dir).expanduser(), rows)
        print(json.dumps({**result, **paging}))
        return 0
    text = sys.stdin.read() if args.turns == "-" else Path(args.turns).read_text(encoding="utf-8")
    rows = []
    for number, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as exc:
            print(f"line {number}: not JSON ({exc.msg}), skipped", file=sys.stderr)
    result = append_turns(Path(args.data_dir).expanduser(), rows)
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
