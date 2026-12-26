import base64
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from core.data_backup import ROOT, make_backup
from core.invoiced_time import Invoiced, InvoicedRow, invoiced_hours, record_invoiced
from core.local_bridge import BridgeConfig, handle


class DataBackupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.data = self.root / "home"
        self.put("timelog_projects.json", '{"projects": []}')
        self.put("reported/2026-11.jsonl", "{}\n")
        self.put("invoice/customers/kettu.yaml", "slug: kettu\n")

    def put(self, rel, text="x"):
        path = self.data / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def names(self, content):
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            return {n.removeprefix(f"{ROOT}/") for n in z.namelist() if "README" not in n}

    def test_keys_remade_files_and_links_stay_out(self):
        for rel in ("nocfo.json", "nocfo.json.bak", "github.json", "integrations.json", "lovable.json", "serve-token",
                    "open-hive.html", "summarize.json", "backups/integrations.json", ".nocfo-ab12.json", ".git/config",
                    "cache/serve/a.json", "hive/index.html"):
            self.put(rel, "secret")
        self.put("lovable/history.json")
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "id_rsa").write_text("secret", encoding="utf-8")
        (self.data / "link").symlink_to(outside)
        (self.data / "file-link").symlink_to(outside / "id_rsa")
        content, count = make_backup(self.data)
        self.assertEqual(
            self.names(content),
            {"timelog_projects.json", "reported/2026-11.jsonl", "invoice/customers/kettu.yaml", "lovable/history.json"},
        )
        self.assertEqual(count, 4)

    def test_a_project_list_kept_elsewhere_comes_along(self):
        (self.data / "timelog_projects.json").unlink()
        config = self.root / "elsewhere.json"
        config.write_text("{}", encoding="utf-8")
        self.assertIn("timelog_projects.json", self.names(make_backup(self.data, config)[0]))

    def test_the_copy_restores_what_was_invoiced(self):
        row = InvoicedRow(project="kettu-portal", day="2026-11-24", hours=3.5, text="Form", rate=95.0, refs=())
        record_invoiced(Invoiced(to="file", customer="kettu", customer_name="Kettu", date_from="2026-11-01",
                                 date_to="2026-11-30", rows=(row,)), self.data)
        config = BridgeConfig(port=0, projects_config=str(self.data / "timelog_projects.json"), data_dir=self.data)
        status, reply = handle("backup", {}, config)
        self.assertEqual((status, reply["ok"], reply["data"]["files"]), (200, True, 4))
        with zipfile.ZipFile(io.BytesIO(base64.b64decode(reply["data"]["base64"]))) as z:
            z.extractall(self.root / "new")
        restored = self.root / "new" / ROOT
        self.assertEqual(invoiced_hours(restored), {("kettu-portal", "2026-11-24"): 3.5})
        self.assertEqual(json.loads((restored / "timelog_projects.json").read_text()), {"projects": []})


if __name__ == "__main__":
    unittest.main()
