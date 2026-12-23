"""`/__gittan/invoice-lines`: AI-suggested invoice text (fake command; nothing leaves the machine)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.block_edits import BlockEdit, append_block_edits, invoice_texts, load_block_edits
from core.invoice_lines import destination, parse_answer
from core.local_bridge import BridgeConfig, handle
from core.reported_time import ReportedTimeRecord, append_records

ROWS = [
    {"id": "a", "day": "2026-12-01", "project": "kettu-portal", "title": "merge dev main",
     "evidence": ["Commit: feat: search page"]},
    {"id": "b", "day": "2026-12-02", "project": "kettu-api", "title": "worker split"},
]


class ParseAnswerTests(unittest.TestCase):
    def test_reads_numbered_lines_and_leaves_gaps(self):
        answer = "Här är raderna:\n1: Sökning på kundportalen\n3) **Integration**\n2: ?\n9: finns inte"
        self.assertEqual(parse_answer(answer, 4), ["Sökning på kundportalen", None, "Integration", None])

    def test_a_date_is_not_a_line_number_and_is_dropped_from_the_text(self):
        self.assertEqual(parse_answer("1.12, Möte\n1: 01.12, Möte + integration", 1), ["Möte + integration"])

    def test_a_text_that_states_hours_or_money_is_dropped(self):
        for text in ("Integration 3,5 h", "Integration (2 timmar)", "Arbete för 95 €", "Arbete 100 EUR", "Arbete för SEK 500", "Integration, two hours", "Möte en timme", "Arbete 100 euros", "2 timmars arbete", "Arbete 500 kronors", "90 minuters möte", "Fast pris €1 345", "x" * 201):
            self.assertEqual(parse_answer(f"1: {text}", 1), [None], text)
        self.assertEqual(parse_answer("1: Migrering till API 2.0 och HTTP2", 1), ["Migrering till API 2.0 och HTTP2"])
        self.assertEqual(parse_answer("1: Två möten om sökning", 1), ["Två möten om sökning"])


class DestinationTests(unittest.TestCase):
    def test_only_a_local_ollama_counts_as_local(self):
        with patch.dict("os.environ", {"OLLAMA_HOST": ""}):
            self.assertEqual(destination(["/opt/bin/ollama", "run", "llama3.2"]), "local")
            self.assertEqual(destination(["ollama", "run", "gpt-oss:120b-cloud"]), "unknown")
        with patch.dict("os.environ", {"OLLAMA_HOST": "ai.example.com:11434"}):
            self.assertEqual(destination(["ollama", "run", "llama3.2"]), "unknown")
        self.assertEqual(destination(["claude", "-p"]), "claude")
        self.assertEqual(destination(["my-script"]), "unknown")


class InvoiceLinesBridgeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict("os.environ", {"GITTAN_SUMMARIZE_CMD": ""})
        env.start()
        self.addCleanup(env.stop)
        self.home = Path(tmp.name)
        projects = [("kettu-portal", "kettu.fi"), ("kettu-api", "kettu.fi"), ("saimaa-site", "saimaa.fi"), ("own", "")]
        config = self.home / "timelog_projects.json"
        config.write_text(json.dumps({"projects": [{"name": n, "customer": c} for n, c in projects]}))
        self.customers = self.home / "invoice" / "customers"
        self.customers.mkdir(parents=True)
        for slug in ("kettu", "saimaa"):
            (self.customers / f"{slug}.yaml").write_text(f"gittan_customer_keys:\n  - {slug}.fi\n")
            (self.customers / f"{slug}.style.md").write_text(f"Regel för {slug}")
        self.config = BridgeConfig(port=0, projects_config=config, data_dir=self.home)

    def call(self, **body):
        return handle("invoice-lines", body, self.config)

    def use_ai(self, answer: str):
        """Configure a command that saves the prompt it was given and prints ``answer``."""
        code = f"import sys; open({str(self.home / 'prompt.txt')!r}, 'w').write(sys.stdin.read()); print({answer!r})"
        (self.home / "summarize.json").write_text(json.dumps({"command": [sys.executable, "-c", code]}))

    def prompt(self) -> str:
        return (self.home / "prompt.txt").read_text()

    def accept(self, project: str, day: str, text: str):
        ref = f"{day}T0900"
        append_records([ReportedTimeRecord(day, project, 1.0, "session", "confirmed", origin_ref=[ref])], data_dir=self.home)
        self.assertTrue(self.call(action="save", lines=[{"refs": [ref], "text": text}])[1]["ok"])

    def move(self, project: str, customer: str):
        config = json.loads(self.config.projects_config.read_text())
        next(p for p in config["projects"] if p["name"] == project)["customer"] = customer
        self.config.projects_config.write_text(json.dumps(config))

    def test_status_says_whether_an_ai_is_configured(self):
        self.assertEqual(self.call(action="status")[1]["data"]["configured"], False)
        (self.home / "summarize.json").write_text('{"command": "claude -p"}')
        want = {"configured": True, "engine": "claude", "destination": "claude"}
        self.assertEqual(self.call(action="status")[1]["data"], want)

    def test_suggests_one_text_per_row_and_saves_nothing(self):
        self.use_ai("1: Sökning\n2: Integration 4 h")
        status, answer = self.call(action="suggest", rows=ROWS)
        self.assertEqual((status, answer["ok"]), (200, True))
        self.assertEqual(answer["data"]["lines"], [{"id": "a", "text": "Sökning"}, {"id": "b", "text": None}])
        self.assertEqual(load_block_edits(self.home), {})

    def test_the_prompt_learns_from_this_customer_only(self):
        self.accept("kettu-api", "2026-11-03", "Integration mot lagret")
        self.accept("saimaa-site", "2026-11-04", "Hemlig rad")
        self.use_ai("1: x")
        answer = self.call(action="suggest", rows=ROWS)[1]
        self.assertEqual(answer["data"]["learnedFrom"], {"style": True, "earlierLines": 1})
        prompt = self.prompt()
        for text in ("Regel för kettu", "- Integration mot lagret", "Underlag: Commit: feat: search page"):
            self.assertIn(text, prompt)
        for text in ("saimaa", "Hemlig rad"):
            self.assertNotIn(text, prompt)

    def test_a_moved_project_does_not_take_its_texts_to_the_new_customer(self):
        self.accept("kettu-api", "2026-11-03", "Hemlig rad")
        self.move("kettu-api", "saimaa.fi")
        # Saved again unchanged, from the draft and from the block: still the first customer's text.
        ref = "2026-11-03T0900"
        self.call(action="save", lines=[{"refs": [ref], "text": "Hemlig rad"}])
        handle("block-edits", {"action": "set", "edits": [{"ref": ref, "start": "09:00", "end": "10:00", "text": "Hemlig rad"}]}, self.config)
        self.accept("kettu-api", "2026-11-05", "Ny rad")
        self.use_ai("1: x")
        self.assertEqual(self.call(action="suggest", rows=[dict(ROWS[1], id="s", project="saimaa-site")])[0], 200)
        self.assertIn("- Ny rad", self.prompt())
        self.assertNotIn("Hemlig rad", self.prompt())
        # The first customer's other project still learns from it.
        self.call(action="suggest", rows=[ROWS[0]])
        self.assertIn("- Hemlig rad", self.prompt())
        self.assertNotIn("Ny rad", self.prompt())

    def test_a_text_without_a_known_customer_is_no_example(self):
        ref = "2026-11-03T0900"
        append_records([ReportedTimeRecord("2026-11-03", "kettu-api", 1.0, "session", "confirmed", origin_ref=[ref])], data_dir=self.home)
        append_block_edits([BlockEdit(ref, text="Gammal rad")], data_dir=self.home)
        self.use_ai("1: x")
        self.assertEqual(self.call(action="suggest", rows=ROWS)[1]["data"]["learnedFrom"]["earlierLines"], 0)
        # Nor after a move, when it is saved again unchanged.
        self.move("kettu-api", "saimaa.fi")
        self.call(action="save", lines=[{"refs": [ref], "text": "Gammal rad"}])
        row = dict(ROWS[1], project="saimaa-site")
        self.assertEqual(self.call(action="suggest", rows=[row])[1]["data"]["learnedFrom"]["earlierLines"], 0)
        self.assertEqual(invoice_texts(self.home), {("kettu-api", "2026-11-03"): "Gammal rad"})

    def test_one_customer_with_two_keys_is_one_customer(self):
        (self.customers / "kettu.yaml").write_text("gittan_customer_keys:\n  - kettu.fi\n  - own.fi\n")
        config = json.loads(self.config.projects_config.read_text())
        config["projects"][-1]["customer"] = "own.fi"
        self.config.projects_config.write_text(json.dumps(config))
        self.accept("own", "2026-11-03", "Rådgivning")
        self.use_ai("1: x")
        self.assertEqual(self.call(action="suggest", rows=[ROWS[0], dict(ROWS[1], project="own")])[0], 200)
        self.assertEqual(self.call(action="suggest", rows=ROWS)[0], 200)
        self.assertIn("- Rådgivning", self.prompt())

    def test_hours_and_prices_never_reach_the_ai(self):
        (self.customers / "kettu.style.md").write_text("Skriv kort\n- Integration 100 EUR\nAvtal €300/mån\n")
        self.accept("kettu-api", "2026-11-03", "Integration 7,5 h")
        self.accept("kettu-api", "2026-11-04", "Uppstart integration")
        self.use_ai("1: x")
        rows = [dict(ROWS[0], title="Offert 4 500 €", evidence=["Commit: quote for SEK 900", "Budget 640 euros", "82 timmars arbete"])]
        self.assertEqual(self.call(action="suggest", rows=rows)[0], 200)
        prompt = self.prompt()
        for text in ("Skriv kort", "- Uppstart integration", "Offert …", "quote for …"):
            self.assertIn(text, prompt)
        for text in ("100", "300", "7,5", "500", "900", "640", "82"):
            self.assertNotIn(text, prompt)

    def test_amounts_are_masked_in_project_names_and_before_long_text_is_cut(self):
        config = json.loads(self.config.projects_config.read_text())
        config["projects"].append({"name": "Support 95 EUR/h", "customer": "kettu.fi"})
        self.config.projects_config.write_text(json.dumps(config))
        self.use_ai("1: x")
        row = dict(ROWS[0], project="Support 95 EUR/h", title="x" * 135 + " 95 EUR", evidence=["y" * 155 + " 95 EUR"])
        self.assertEqual(self.call(action="suggest", rows=[row])[0], 200)
        self.assertIn("Support …", self.prompt())
        self.assertNotIn("95", self.prompt())

    def test_an_empty_argument_is_allowed_but_not_an_empty_program(self):
        path = self.home / "summarize.json"
        path.write_text(json.dumps({"command": ["claude", "-p", "--tools", ""]}))
        self.assertEqual(self.call(action="status")[1]["data"]["configured"], True)
        path.write_text(json.dumps({"command": ["", "-p"]}))
        self.assertEqual(self.call(action="status")[0], 400)

    def test_save_writes_nothing_when_earlier_corrections_cannot_be_read(self):
        ref = "2026-12-01T0905"
        append_block_edits([BlockEdit(ref, "09:00", "10:00")], data_dir=self.home)
        real, failed = Path.read_text, []

        def fails_once(path, *args, **kwargs):
            if path.name == "block-edits.jsonl" and not failed:
                failed.append(path)
                raise OSError("disk")
            return real(path, *args, **kwargs)

        with patch("pathlib.Path.read_text", fails_once):
            answer = self.call(action="save", lines=[{"refs": [ref], "text": "Sökning"}])[1]
        self.assertFalse(answer["ok"])
        self.assertEqual(load_block_edits(self.home)[ref], BlockEdit(ref, "09:00", "10:00"))

    def test_refuses_rows_for_two_customers_or_for_none(self):
        self.use_ai("1: x")
        for project in ("saimaa-site", "own", "unknown"):
            status, _ = self.call(action="suggest", rows=[ROWS[0], dict(ROWS[1], project=project)])
            self.assertEqual(status, 400, project)
        self.assertFalse((self.home / "prompt.txt").exists())

    def test_no_ai_and_a_failing_ai_are_said_plainly(self):
        answer = self.call(action="suggest", rows=ROWS)[1]
        self.assertEqual((answer["ok"], answer["data"]["configured"]), (False, False))
        (self.home / "summarize.json").write_text(json.dumps({"command": [sys.executable, "-c", "raise SystemExit('nope')"]}))
        answer = self.call(action="suggest", rows=ROWS)[1]
        self.assertEqual((answer["ok"], answer["data"]["configured"], answer["output"]), (False, True, "nope"))

    def test_save_puts_the_text_on_every_block_and_keeps_corrected_times(self):
        refs = ["2026-12-01T0905", "2026-12-01T1300"]
        append_records(
            [ReportedTimeRecord("2026-12-01", "kettu-portal", 3.0, "session", "confirmed", origin_ref=refs)], data_dir=self.home
        )
        append_block_edits([BlockEdit(refs[0], "09:00", "10:00", "gammal")], data_dir=self.home)
        status, answer = self.call(action="save", lines=[{"refs": refs, "text": " Sökning "}])
        self.assertEqual((status, len(answer["data"]["edits"])), (200, 2))
        self.assertEqual(load_block_edits(self.home)[refs[0]], BlockEdit(refs[0], "09:00", "10:00", "Sökning", "kettu.fi"))
        # Both blocks say the same thing, so the invoice row says it once.
        self.assertEqual(invoice_texts(self.home), {("kettu-portal", "2026-12-01"): "Sökning"})

    def test_bad_bodies_are_refused_and_write_nothing(self):
        ref = "2026-12-01T0905"
        for body in (
            {"action": "save", "lines": [{"refs": [ref], "text": "ok"}, {"refs": [ref], "text": "igen"}]},
            {"action": "save", "lines": [{"refs": [ref], "text": "ok"}, {"refs": ["nope"], "text": "x"}]},
            {"action": "save", "lines": [{"refs": [ref], "text": "två\nrader"}]},
            {"action": "save", "lines": [{"refs": [ref], "text": None}]},
            {"action": "suggest", "rows": []},
            {"action": "suggest", "rows": [ROWS[0], ROWS[0]]},
            {"action": "suggest", "rows": [dict(ROWS[0], evidence="x")]},
            {"action": "suggest", "rows": ROWS, "language": "fi"},
            {"action": "suggest", "rows": ROWS, "language": ["sv"]},
            {"action": "run"},
        ):
            self.assertEqual(self.call(**body)[0], 400, body)
        self.assertEqual(load_block_edits(self.home), {})


if __name__ == "__main__":
    unittest.main()
