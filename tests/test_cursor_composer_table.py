"""Cursor's chat list in its own table, where it moved from ``ItemTable`` in 2026."""

import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from collectors.cursor import collect_cursor
from collectors.cursor_composer import (
    _read_composer_headers,
    cursor_state_db_path,
)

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
            conn.execute("CREATE TABLE cursorDiskKV (key TEXT PRIMARY KEY, value TEXT)")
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

    def messages(self, chat_id, *messages):
        """(minutes after nine, text, extra fields) each."""
        headers, rows = [], []
        for number, (minute, text, *extra) in enumerate(messages):
            bubble = {"type": 1, "text": text, "createdAt": (AT + timedelta(minutes=minute)).isoformat(), **(extra or [{}])[0]}
            headers.append({"bubbleId": f"m{number}", "type": bubble["type"]})
            rows.append((f"bubbleId:{chat_id}:m{number}", json.dumps(bubble)))
        rows.append((f"composerData:{chat_id}", json.dumps({"fullConversationHeadersOnly": headers})))
        with sqlite3.connect(self.db) as conn:
            conn.executemany("INSERT INTO cursorDiskKV VALUES (?, ?)", rows)
        conn.close()

    def transcript(self, chat_id, *texts):
        path = self.home / ".cursor/projects/work-portal/agent-transcripts" / chat_id / f"{chat_id}.jsonl"
        path.parent.mkdir(parents=True)
        rows = [{"role": "user", "message": {"content": [{"type": "text", "text": text}]}} for text in texts]
        path.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")

    def events(self):
        """(chat's name, minutes after nine) for everything the Cursor source gives."""
        found = collect_cursor([], *DAY, self.home, timezone.utc, _classify, _make_event)
        self.assertNotIn("SECRET", str(found))
        return sorted((e["anchors"]["label"], round((e["timestamp"] - AT).total_seconds() / 60)) for e in found)

    def test_only_what_a_person_wrote_is_work(self):
        self.chat("typed", name="Offer page")
        self.messages("typed", (0, "SECRET a"), (3, "answer", {"type": 2}), (20, "SECRET b"), (30, "x", {"isSimulatedMsg": True}))
        for chat_id, fields in {
            "sub": {"name": "Explore", "subagentInfo": {"parentComposerId": "typed"}},
            "flagged": {"name": "Explore", "subagent": 1},
            "draft": {"name": "Draft", "isDraft": True},
            "unnamed": {},
        }.items():
            self.chat(chat_id, **fields)
            self.messages(chat_id, (40, chat_id))
        self.chat("empty", name="Opened and closed")
        self.assertEqual(self.events(), [("Offer page", 0), ("Offer page", 20)])

    def test_copies_in_a_fork_and_times_from_a_rewrite_are_left_out(self):
        self.chat("first", name="First")
        self.messages("first", (0, "a"), (10, "b"))
        self.chat("fork", name="Fork", createdAt=int(AT.timestamp() * 1000) + 1)
        self.messages("fork", (50, "a"), (50, "b"), (60, "a"))
        self.chat("rewritten", name="Rewritten", createdAt=int(AT.timestamp() * 1000) + 2)
        self.messages("rewritten", *((100, f"m{n}") for n in range(9)), (120, "later"))
        self.assertEqual(self.events(), [("First", 0), ("First", 10), ("Fork", 60), ("Rewritten", 120)])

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

    def test_a_transcripts_own_times_go_first_without_what_cursor_wrote(self):
        self.chat("typed", name="Offer page")
        self.chat("sub", name="Explore", subagent=1)
        self.messages("typed", (1, "hello  there"), (2, "Continue the plan", {"isSimulatedMsg": True}))
        timed = "<timestamp>Monday, Dec 7, 2026, 9:{:02d} AM (UTC)</timestamp>\n<user_query>\n{}\n</user_query>"
        self.transcript("typed", timed.format(0, "hello there"), timed.format(2, "Continue the plan"))
        self.transcript("sub", timed.format(5, "explore"))
        self.assertEqual(self.events(), [("Offer page", 0)])

    def test_an_old_transcript_without_times_gets_them_from_the_database(self):
        self.chat("typed", name="Offer page")
        self.messages("typed", (7, "hello"))
        self.transcript("typed", "<user_query>hello</user_query>")
        self.assertEqual(self.events(), [("Offer page", 7)])

    def test_a_chat_that_went_on_after_transcripts_got_times_keeps_its_older_prompts(self):
        self.chat("typed", name="Offer page")
        self.messages("typed", (0, "first"), (20, "second"), (60, "third"))
        timed = "<timestamp>Monday, Dec 7, 2026, 10:01 AM (UTC)</timestamp>\n<user_query>third</user_query>"
        self.transcript("typed", "<user_query>first</user_query>", "<user_query>second</user_query>", timed)
        self.assertEqual(self.events(), [("Offer page", 0), ("Offer page", 20), ("Offer page", 61)])

    def projects(self):
        def classify(text, _profiles):
            return next((p for word, p in (("shop", "Shop"), ("portal", "Portal")) if word in str(text)), "Uncategorized")

        return [e["project"] for e in collect_cursor([], *DAY, self.home, timezone.utc, classify, _make_event)]

    def test_the_folder_goes_before_repos_and_branches(self):
        repos = [{"repoPath": "/work/portal", "branches": [{"branchName": "like-the-shop"}]}]
        self.chat("typed", name="Offer page", trackedGitRepos=repos)
        self.messages("typed", (0, "a"))
        self.assertEqual(self.projects(), ["Portal"])

    def test_the_transcripts_folder_is_used_when_the_table_has_none(self):
        repos = [{"repoPath": "/work/portal"}, {"repoPath": "/work/shop"}]
        self.chat("typed", name="Offer page", trackedGitRepos=repos, workspaceIdentifier={})
        self.messages("typed", (0, "a"))
        self.transcript("typed", "<user_query>a</user_query>")
        self.assertEqual(self.projects(), ["Portal"])

    def test_repos_still_tell_the_project_when_the_folder_does_not(self):
        uri = {"fsPath": "/work/misc"}
        self.chat("typed", name="Offer page", trackedGitRepos=[{"repoPath": "/work/shop"}], workspaceIdentifier={"uri": uri})
        self.messages("typed", (0, "a"))
        self.assertEqual(self.projects(), ["Shop"])


if __name__ == "__main__":
    unittest.main()
