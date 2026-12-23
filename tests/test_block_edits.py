"""`/__gittan/block-edits`: corrected time and invoice text for one block."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from core.block_edits import (
    BLOCK_EDITS_FILE,
    BlockEdit,
    append_block_edits,
    invoice_texts,
    load_block_edits,
)
from core.local_bridge import BridgeConfig, handle
from core.nocfo_invoice import NocfoMapping, build_drafts
from core.reported_time import ReportedTimeRecord, append_records

REF = "2026-12-01T0905"


class BlockEditsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.config = BridgeConfig(port=0, projects_config=self.home / "timelog_projects.json", data_dir=self.home)

    def call(self, **body):
        return handle("block-edits", body, self.config)

    def confirm(self, project: str, refs: list, state: str = "confirmed"):
        append_records(
            [ReportedTimeRecord("2026-12-01", project, 2.0, "session", state, origin_ref=refs)], data_dir=self.home
        )

    def test_set_then_show_keeps_the_latest_correction(self):
        self.call(action="set", edits=[{"ref": REF, "start": "09:00", "end": "10:00"}])
        status, answer = self.call(
            action="set", edits=[{"ref": REF, "start": "09:00", "end": "11:30", "text": " Search page "}]
        )
        self.assertEqual((status, answer["ok"]), (200, True))
        want = [{"ref": REF, "start": "09:00", "end": "11:30", "text": "Search page"}]
        self.assertEqual(self.call(action="show")[1]["data"]["edits"], want)
        self.assertEqual(self.call(action="show", **{"from": "2026-12-02"})[1]["data"]["edits"], [])
        self.assertEqual(len((self.home / BLOCK_EDITS_FILE).read_text().splitlines()), 2)

    def test_an_item_with_only_a_ref_undoes_the_correction(self):
        self.call(action="set", edits=[{"ref": REF, "text": "Search page"}])
        self.call(action="set", edits=[{"ref": REF, "text": "  "}])
        self.assertEqual(load_block_edits(self.home), {})

    def test_one_bad_item_writes_nothing(self):
        good = {"ref": REF, "text": "ok"}
        for bad in (
            {"ref": "2026-13-01T0900", "text": "x"},
            {"ref": "2026-12-01-1", "text": "x"},
            {"ref": None, "text": "x"},
            {"ref": "2026-12-02T0900", "start": "09:00"},
            {"ref": "2026-12-02T0900", "start": "11:00", "end": "09:00"},
            {"ref": "2026-12-02T0900", "start": "9:00", "end": "24:00"},
            {"ref": "2026-12-02T0900", "text": "two\nlines"},
            {"ref": "2026-12-02T0900", "text": 5},
            {"ref": "2026-12-02T0900", "text": "\ud800"},
            {"ref": REF, "text": "same ref twice"},
        ):
            with self.subTest(bad=bad):
                self.assertEqual(self.call(action="set", edits=[good, bad])[0], 400)
        self.assertFalse((self.home / BLOCK_EDITS_FILE).exists())

    def test_a_cut_off_line_costs_only_itself(self):
        path = self.home / BLOCK_EDITS_FILE
        path.write_text('{"ref": "2026-12-0', encoding="utf-8")
        append_block_edits([BlockEdit(REF, text="Search page")], data_dir=self.home)
        self.assertEqual(load_block_edits(self.home)[REF].text, "Search page")

    def test_a_pasted_line_separator_stays_inside_its_record(self):
        for mark in ("\u2028", "\u2029", "\u0085"):
            with self.subTest(mark=mark):
                self.call(action="set", edits=[{"ref": REF, "text": f"Search{mark}page"}])
                self.assertEqual(load_block_edits(self.home)[REF].text, f"Search{mark}page")

    @unittest.skipIf(os.name == "nt", "POSIX permissions")
    def test_the_file_is_private_also_when_it_was_not_before(self):
        path = self.home / BLOCK_EDITS_FILE
        path.touch(mode=0o644)
        append_block_edits([BlockEdit(REF, text="Search page")], data_dir=self.home)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_a_text_two_projects_could_own_reaches_neither(self):
        append_block_edits([BlockEdit(REF, text="Search page")], data_dir=self.home)
        self.confirm("alpha", [REF])
        self.confirm("beta", [REF])
        self.assertEqual(invoice_texts(self.home), {})

    def test_text_follows_the_records_the_hours_came_from(self):
        append_block_edits([BlockEdit(REF, text="Search page")], data_dir=self.home)
        self.confirm("alpha", [REF])
        self.assertEqual(invoice_texts(self.home, records=[]), {})

    def test_invoice_row_uses_the_text_of_confirmed_blocks(self):
        append_block_edits(
            [BlockEdit(REF, text="Search page"), BlockEdit("2026-12-01T1300", text="Filters"),
             BlockEdit("2026-12-01T1000", text="Menu")], data_dir=self.home
        )
        self.confirm("alpha", [REF, "2026-12-01T1300"])
        self.confirm("beta", ["2026-12-01T1000", "2026-12-01T1500"])
        self.confirm("gamma", [REF], state="dismissed")
        day = "2026-12-01"
        texts = invoice_texts(self.home)
        self.assertEqual(texts, {("alpha", day): "Search page, Filters", ("beta", day): "beta: Menu"})
        drafts, _ = build_drafts({("alpha", day): 2.0, ("delta", day): 1.0},
                                 {"alpha": NocfoMapping(1, 2), "delta": NocfoMapping(1, 2)}, day, day, texts=texts)
        rows = drafts[0].payload({2: {}})["rows"]
        self.assertEqual([r["description"] for r in rows], [f"{day} · Search page, Filters", f"{day} · delta"])


if __name__ == "__main__":
    unittest.main()
