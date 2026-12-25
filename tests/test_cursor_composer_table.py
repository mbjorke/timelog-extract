"""Cursor's chat list in its own table, where it moved from ``ItemTable`` in 2026."""

import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from collectors.cursor_composer import (
    _read_composer_headers,
    collect_cursor_composer_sessions,
    cursor_state_db_path,
)
from collectors.cursor_transcripts import collect_cursor_transcripts

AT = datetime(2026, 12, 7, 9, 0, tzinfo=timezone.utc)
DAY = (AT - timedelta(hours=9), AT + timedelta(hours=14))


def _classify(text, _profiles):
    return "Portal" if "portal" in str(text) else "Uncategorized"


def _make_event(source, ts, detail, project, anchors=None):
    return {"source": source, "timestamp": ts, "detail": detail, "project": project, "anchors": anchors or {}}


class ComposerTableTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.db = cursor_state_db_path(self.home)
        self.db.parent.mkdir(parents=True)
        with sqlite3.connect(self.db) as conn:
            conn.execute("CREATE TABLE ItemTable (key TEXT PRIMARY KEY, value TEXT)")
            conn.execute(
                "CREATE TABLE composerHeaders (composerId TEXT PRIMARY KEY, workspaceId TEXT, createdAt INTEGER,"
                " lastUpdatedAt INTEGER, isArchived INTEGER, isSubagent INTEGER, recency INTEGER, checkpointAt INTEGER,"
                " value TEXT, subagentTypeName TEXT)"
            )
        conn.close()

    def chat(self, chat_id, *, subagent=0, **fields):
        ms = int(AT.timestamp() * 1000)
        uri = {"$mid": 1, "fsPath": "/work/portal", "path": "/work/portal", "scheme": "file"}
        value = {
            "type": "head", "composerId": chat_id, "createdAt": ms, "lastUpdatedAt": ms, "isDraft": False,
            "workspaceIdentifier": {"id": "0" * 32, "uri": uri}, **fields,
        }
        with sqlite3.connect(self.db) as conn:
            conn.execute(
                "INSERT INTO composerHeaders (composerId, isSubagent, value) VALUES (?, ?, ?)",
                (chat_id, subagent, json.dumps(value)),
            )
        conn.close()

    def events(self):
        return collect_cursor_composer_sessions([], *DAY, self.home, _classify, _make_event)

    def test_only_chats_a_person_wrote_in_are_work(self):
        self.chat("typed", name="Offer page")
        self.chat("sub", name="Explore", subagent=1, subagentInfo={"parentComposerId": "typed"})
        self.chat("flagged", name="Explore", subagent=1)
        self.chat("draft", name="Draft", isDraft=True)
        self.chat("empty")
        events = self.events()
        self.assertEqual({(e["anchors"]["label"], e["project"]) for e in events}, {("Offer page", "Portal")})

    def test_a_broken_row_hides_nothing_else(self):
        self.chat("typed", name="Offer page")
        with sqlite3.connect(self.db) as conn:
            conn.execute("INSERT INTO composerHeaders (composerId, value) VALUES ('x', 'not json'), ('y', NULL)")
        conn.close()
        self.assertEqual([c["composerId"] for c in _read_composer_headers(self.db)], ["typed"])

    def test_the_old_key_is_read_while_the_table_is_empty(self):
        old = {"allComposers": [{"composerId": "old", "name": "Old chat"}]}
        with sqlite3.connect(self.db) as conn:
            conn.execute("INSERT INTO ItemTable VALUES ('composer.composerHeaders', ?)", (json.dumps(old),))
        conn.close()
        self.assertEqual([c["composerId"] for c in _read_composer_headers(self.db)], ["old"])
        self.chat("new", name="New chat")
        self.assertEqual([c["composerId"] for c in _read_composer_headers(self.db)], ["new"])

    def test_transcripts_get_the_chats_name_and_leave_out_subagents(self):
        self.chat("typed", name="Offer page")
        self.chat("sub", name="Explore", subagent=1)
        for chat_id in ("typed", "sub"):
            path = self.home / ".cursor/projects/work-portal/agent-transcripts" / chat_id / f"{chat_id}.jsonl"
            path.parent.mkdir(parents=True)
            text = f"<timestamp>Monday, Dec 7, 2026, 9:00 AM (UTC)</timestamp>\n<user_query>{chat_id}</user_query>"
            path.write_text(json.dumps({"role": "user", "message": {"content": [{"type": "text", "text": text}]}}))
        events, chats = collect_cursor_transcripts(
            [], *DAY, self.home, timezone.utc, _classify, _make_event, "Cursor (agent)"
        )
        self.assertEqual(chats, {"typed"})
        self.assertEqual([(e["detail"], e["project"]) for e in events], [("Offer page", "Portal")])


if __name__ == "__main__":
    unittest.main()
