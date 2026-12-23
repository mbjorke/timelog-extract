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

Claude project threads and the project chat, from saved ``read_thread`` /
``read_project_chat`` pages (keeps the messages a person wrote; stores the
thread title, never message text; guesses the repo from the thread's PR links
when ``--repo`` is not given)::

    python scripts/cloud_sessions_append.py --data-dir ~/.gittan \
        --from-project thread.json --session cmsg_... \
        --project "Gittan Masterplan" --title "Fix Safari export button" \
        --platforms-from events.json   # optional: device per message
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from collectors.cloud_project_threads import (  # noqa: E402
    platforms_from_events_text,
    turns_from_project_text,
)
from collectors.cloud_sessions import append_turns, turns_from_events_text  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("turns", nargs="?", default="-", help="JSONL file, or - for stdin")
    parser.add_argument("--data-dir", required=True, help="clone of the private gittan data repo")
    parser.add_argument("--from-events", action="append", default=[], metavar="FILE",
                        help="saved list_events page (repeatable); needs --session")
    parser.add_argument("--from-project", action="append", default=[], metavar="FILE",
                        help="saved read_thread / read_project_chat page (repeatable); "
                             "needs --session and --project")
    parser.add_argument("--session", default="",
                        help="session id for --from-events; thread or chat id for --from-project")
    parser.add_argument("--repo", default="", help="owner/name the session worked in")
    parser.add_argument("--project", default="", help="Claude project name (--from-project)")
    parser.add_argument("--title", default="", help="thread title (--from-project)")
    parser.add_argument("--platforms-from", action="append", default=[], metavar="FILE",
                        help="saved list_events page of the thread's (or chat's) session: "
                             "fills in which device each message came from (--from-project)")
    parser.add_argument("--author-id", default="",
                        help="keep only this member's messages (--from-project)")
    args = parser.parse_args(argv)
    if args.from_project:
        if not args.session or not args.project:
            parser.error("--from-project needs --session and --project")
        return _from_project(args)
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


def _from_project(args) -> int:
    rows, counts, paging, unreadable = [], Counter(), {}, []
    for page_file in args.from_project:
        page = turns_from_project_text(
            Path(page_file).read_text(encoding="utf-8"),
            session=args.session,
            project=args.project,
            title=args.title,
            repo=args.repo,
            author_id=args.author_id,
        )
        if not page["readable"]:
            unreadable.append(page_file)
            continue
        rows.extend(page["turns"])
        counts.update(page["repo_counts"])
        paging = {"has_more": page["has_more"], "cursor": page["cursor"]}
    if unreadable:
        # Append nothing: a sync must not move its cursor past a page it
        # could not read. Refetch those pages and run again.
        print(json.dumps({"added": 0, "unreadable": unreadable}))
        return 2
    repo = args.repo or (counts.most_common(1)[0][0] if counts else "")
    platforms = {}
    for events_file in args.platforms_from:
        platforms.update(
            platforms_from_events_text(Path(events_file).read_text(encoding="utf-8"))["platforms"]
        )
    for row in rows:
        row["repo"] = row.get("repo") or repo
        row["platform"] = row.get("platform") or platforms.get(row.get("message", ""), "")
    result = append_turns(Path(args.data_dir).expanduser(), rows)
    print(json.dumps({**result, "repo": repo, **paging}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
