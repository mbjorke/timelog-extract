"""Week summary via the person's own AI command (fake command in tests; nothing leaves the machine)."""

from __future__ import annotations

import json
import os
import shlex
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.summarize import SummarizeError, build_prompt, configured_command, summarize

ROWS = [
    {"date": "2026-11-23", "project": "kettu-portal", "hours": 3.5, "tag": "#TECH", "title": "Intake form | validation"},
    {"date": "2026-11-24", "project": "saimaa-site", "hours": 2, "tag": "#DESIGN", "title": "Hero layout"},
]
# Echoes the prompt's "Total:" line back, so the test sees what the command was given.
FAKE = f"{shlex.quote(sys.executable)} -c " + shlex.quote(
    "import sys; t=sys.stdin.read(); print([l for l in t.splitlines() if l.startswith('Total:')][0])"
)


class PromptTests(unittest.TestCase):
    def test_prompt_holds_rows_and_total(self):
        prompt = build_prompt({"range": "v48", "rows": ROWS})
        self.assertIn("Total: 5.50 h", prompt)
        self.assertIn("2026-11-23 | kettu-portal | 3.50h | #TECH | Intake form / validation", prompt)
        self.assertIn("decimalkomma", prompt)
        self.assertIn("golv, inte ett tak", prompt)
        self.assertIn("floor, not a ceiling", build_prompt({"rows": ROWS, "language": "en"}))

    def test_evidence_lines_go_under_their_row_without_links(self):
        rows = [dict(ROWS[0], evidence=[
            "Commit: feat: refine setup wizard mapping flow",
            "Truman's Funnel (44f28b4c…) — https://44f28b4c.lovableproject.com/",
            "Commit: feat: refine setup wizard mapping flow",
        ]), ROWS[1]]
        prompt = build_prompt({"rows": rows, "purpose": "invoice"})
        self.assertIn("    Underlag: Commit: feat: refine setup wizard mapping flow", prompt)
        self.assertIn("    Underlag: Truman's Funnel (44f28b4c…)\n", prompt)
        self.assertNotIn("lovableproject.com", prompt)
        self.assertEqual(prompt.count("refine setup wizard"), 1)
        self.assertIn("citera det inte rakt av", prompt)
        self.assertNotIn("Underlag", build_prompt({"rows": ROWS}))

    def test_evidence_is_capped_and_checked(self):
        rows = [dict(ROWS[0], evidence=[f"Commit {i}" for i in range(50)])]
        self.assertEqual(build_prompt({"rows": rows}).count("    Underlag:"), 12)
        with self.assertRaises(SummarizeError):
            build_prompt({"rows": [dict(ROWS[0], evidence="not a list")]})

    def test_invoice_text_is_for_the_customer(self):
        prompt = build_prompt({"range": "v48", "rows": ROWS, "purpose": "invoice"})
        self.assertIn("fakturatext", prompt)
        self.assertIn("Skriv inga belopp", prompt)
        self.assertNotIn("Att granska", prompt)
        self.assertIn("Consulting work", build_prompt({"rows": ROWS, "language": "en", "purpose": "invoice"}))
        with self.assertRaises(SummarizeError):
            build_prompt({"rows": ROWS, "purpose": "poem"})

    def test_bad_bodies(self):
        for body in ({}, {"rows": []}, {"rows": [{"hours": 99}]}, {"rows": [{"hours": True}]}, {"rows": ROWS, "language": "fi"}, {"rows": ROWS, "language": ["sv"]}):
            with self.assertRaises(SummarizeError, msg=body):
                build_prompt(body)


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.env = patch.dict(os.environ, {"GITTAN_HOME": str(self.home)})
        self.env.start()
        os.environ.pop("GITTAN_SUMMARIZE_CMD", None)

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_not_configured(self):
        answer = summarize({"rows": ROWS})
        self.assertFalse(answer["ok"])
        self.assertFalse(answer["configured"])

    def test_env_command_runs_with_prompt_on_stdin(self):
        with patch.dict(os.environ, {"GITTAN_SUMMARIZE_CMD": FAKE}):
            answer = summarize({"rows": ROWS})
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(answer["text"], "Total: 5.50 h")

    def test_config_file(self):
        (self.home / "summarize.json").write_text(json.dumps({"command": ["ollama", "run", "llama3.2"]}))
        self.assertEqual(configured_command(), ["ollama", "run", "llama3.2"])
        (self.home / "summarize.json").write_text('{"command": 5}')
        with self.assertRaises(SummarizeError):
            configured_command()

    def test_unreadable_command_is_an_error_not_a_crash(self):
        with patch.dict(os.environ, {"GITTAN_SUMMARIZE_CMD": "ollama 'run"}):
            with self.assertRaises(SummarizeError):
                summarize({"rows": ROWS})

    def test_missing_program(self):
        with patch.dict(os.environ, {"GITTAN_SUMMARIZE_CMD": "no-such-ai-program-xyz"}):
            answer = summarize({"rows": ROWS})
        self.assertFalse(answer["ok"])
        self.assertIn("not found", answer["error"])

    def test_failure_shows_what_the_command_said(self):
        def error_from(code):
            command = f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}"
            with patch.dict(os.environ, {"GITTAN_SUMMARIZE_CMD": command}):
                answer = summarize({"rows": ROWS})
            self.assertFalse(answer["ok"])
            return answer["error"]

        # claude -p writes its own errors on stdout and leaves stderr empty.
        self.assertEqual(error_from("print('Session expired'); raise SystemExit(1)"), "Session expired")
        self.assertEqual(error_from("import sys; print('part'); sys.exit('Broken')"), "Broken")
        self.assertIn("exit code 3", error_from("raise SystemExit(3)"))


if __name__ == "__main__":
    unittest.main()
