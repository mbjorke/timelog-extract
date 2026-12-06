"""Tests for `gittan customers-show` / `gittan customers-set` and the line editor behind them."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from typer.testing import CliRunner

from core.cli import app
from core.customer_files import (
    CustomerChange,
    CustomerFileError,
    apply_change,
    parse_customer,
    read_customer_text,
    write_customer,
    yaml_scalar,
)

KETTU = """# Kettu, hand-written
display_name: Kettu Logistics Oy
billing_model: hourly
hourly_rate_eur: 95  # agreed 2026
address:
  street: Satamakatu 1
  city: Helsinki
gittan_customer_keys:
  - Kettu Logistics Oy
invoiced_ledger_ids:
  - kettu-hours-2026-10
"""


class CustomerFileTests(unittest.TestCase):
    def test_parse_reads_what_build_billing_reads(self):
        c = parse_customer("kettu", KETTU)
        self.assertEqual((c.display_name, c.billing_model, c.hourly_rate_eur), ("Kettu Logistics Oy", "hourly", 95.0))
        self.assertEqual(c.customer_keys, ["Kettu Logistics Oy"])
        self.assertEqual(c.invoiced_periods, ["kettu-hours-2026-10"])

    def test_edit_keeps_comments_and_unknown_keys(self):
        after = apply_change(KETTU, CustomerChange(hourly_rate_eur=99.5, add_keys=["kettu-portal"]))
        self.assertIn("# Kettu, hand-written", after)
        self.assertIn("hourly_rate_eur: 99.5 # agreed 2026", after)
        self.assertIn("  street: Satamakatu 1", after)
        self.assertIn("gittan_customer_keys:\n  - Kettu Logistics Oy\n  - kettu-portal\ninvoiced_ledger_ids:", after)
        self.assertEqual(parse_customer("kettu", after).hourly_rate_eur, 99.5)

    def test_remove_rate_and_refuse_last_key(self):
        after = apply_change(KETTU, CustomerChange(hourly_rate_eur=""))
        self.assertNotIn("hourly_rate_eur", after)
        with self.assertRaises(CustomerFileError):
            apply_change(KETTU, CustomerChange(remove_keys=["Kettu Logistics Oy"]))

    def test_refuses_shapes_it_does_not_understand(self):
        for text in ("gittan_customer_keys: [a, b]\n", "display_name:\n  nested: x\n", "hourly_rate_eur: 1\nhourly_rate_eur: 2\n"):
            with self.assertRaises(CustomerFileError, msg=text):
                apply_change(text, CustomerChange(display_name="X", hourly_rate_eur=1.0, add_keys=["k"]))

    def test_scalars_round_trip(self):
        self.assertEqual(yaml_scalar("Kettu  Logistics Oy"), "Kettu Logistics Oy")
        self.assertEqual(yaml_scalar("Studio: Saimaa"), '"Studio: Saimaa"')
        self.assertEqual(yaml_scalar("- dash"), '"- dash"')
        self.assertEqual(yaml_scalar("#1 Oy"), '"#1 Oy"')
        for bad in ("", 'a"b', "a\\b"):
            with self.assertRaises(CustomerFileError):
                yaml_scalar(bad)
        after = apply_change("", CustomerChange(display_name="Studio: Saimaa", add_keys=["Studio: Saimaa"]))
        self.assertEqual(parse_customer("s", after).display_name, "Studio: Saimaa")
        after = apply_change("", CustomerChange(display_name="Team #1 Oy", add_keys=["Team #1 Oy"]))
        self.assertEqual(parse_customer("t", after).customer_keys, ["Team #1 Oy"])
        self.assertEqual(parse_customer("t", after).display_name, "Team #1 Oy")


class ReviewFindingTests(unittest.TestCase):
    """Greptile findings on #594."""

    def test_refuses_block_and_continued_scalars(self):
        for text in ("display_name: |\n  Old Name\n", "display_name: >\n  Old\n", "display_name: Old\n  Name\n"):
            with self.assertRaises(CustomerFileError, msg=text):
                apply_change(text, CustomerChange(display_name="New"))

    def test_list_reads_and_edits_across_comments_and_blank_lines(self):
        text = "gittan_customer_keys: # billing aliases\n  - alpha # primary\n  # older names\n\n  - beta\nother: x\n"
        self.assertEqual(parse_customer("c", text).customer_keys, ["alpha", "beta"])
        after = apply_change(text, CustomerChange(remove_keys=["beta"], add_keys=["gamma"]))
        self.assertEqual(after, "gittan_customer_keys: # billing aliases\n  - alpha # primary\n  - gamma\n  # older names\n\nother: x\n")
        self.assertEqual(parse_customer("c", after).customer_keys, ["alpha", "gamma"])

    def test_comment_found_after_the_closing_quote(self):
        after = apply_change('display_name: "Team #1 Oy" # actual note\n', CustomerChange(display_name="New Oy"))
        self.assertEqual(after, "display_name: New Oy # actual note\n")
        self.assertEqual(parse_customer("c", 'display_name: "Team #1 Oy" # note\n').display_name, "Team #1 Oy")

    def test_strings_yaml_would_retype_are_quoted(self):
        for text in ("123", "true", "No", "null", "~", "1.5", "2026-01-01", "12:30"):
            self.assertEqual(yaml_scalar(text), f'"{text}"', msg=text)
        self.assertEqual(yaml_scalar("Kettu Oy"), "Kettu Oy")

    def test_refuses_continued_or_nested_list_items(self):
        for text in (
            "gittan_customer_keys:\n  - Alpha\n    Beta\n",
            "gittan_customer_keys:\n  - Alpha\n    - Beta\n",
        ):
            with self.assertRaises(CustomerFileError, msg=text):
                apply_change(text, CustomerChange(add_keys=["gamma"]))

    def test_refuses_quoted_owned_keys(self):
        for text in ('"gittan_customer_keys":\n  - a\n', "'display_name': Old\n"):
            with self.assertRaises(CustomerFileError, msg=text):
                apply_change(text, CustomerChange(display_name="New", add_keys=["b"]))

    def test_coderabbit_round_two(self):
        # Space before ':' on an owned key is refused, not duplicated.
        with self.assertRaises(CustomerFileError):
            apply_change("display_name : Old\n", CustomerChange(display_name="New"))
        # A continuation after a blank line is still a continuation.
        with self.assertRaises(CustomerFileError):
            apply_change("display_name: Old\n\n  Name\n", CustomerChange(display_name="New"))
        # A blank line before the next top-level key is fine and kept.
        self.assertEqual(
            apply_change("display_name: Old\n\nbilling_model: hourly\n", CustomerChange(display_name="New")),
            "display_name: New\n\nbilling_model: hourly\n",
        )
        # YAML single-quote escape is decoded; backslash escapes are refused.
        self.assertEqual(parse_customer("c", "display_name: 'O''Brien Ltd'\n").display_name, "O'Brien Ltd")
        self.assertEqual(parse_customer("c", "display_name: 'O''Brien #1 Ltd' # note\n").display_name, "O'Brien #1 Ltd")
        with self.assertRaises(CustomerFileError):
            parse_customer("c", 'display_name: "Tab\\tCo"\n')
        # Customer keys keep inner spaces so they match the project value exactly.
        after = apply_change("gittan_customer_keys:\n  - a\n", CustomerChange(add_keys=["Customer  A"]))
        self.assertEqual(parse_customer("c", after).customer_keys, ["a", "Customer  A"])
        # A blank key does not count as the customer's last key.
        with self.assertRaises(CustomerFileError):
            apply_change('gittan_customer_keys:\n  - a\n  - ""\n', CustomerChange(remove_keys=["a"]))

    def test_keeps_crlf_and_missing_final_newline(self):
        text = "# note\r\ndisplay_name: Old\r\nhourly_rate_eur: 90"
        after = apply_change(text, CustomerChange(display_name="New"))
        self.assertEqual(after, "# note\r\ndisplay_name: New\r\nhourly_rate_eur: 90")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.yaml"
            path.write_bytes(text.encode())
            self.assertEqual(read_customer_text(path), text)
            write_customer(path, after)
            self.assertEqual(path.read_bytes(), after.encode())


class CustomersCommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.dir = self.home / "invoice" / "customers"
        self.dir.mkdir(parents=True)
        (self.dir / "kettu.yaml").write_text(KETTU, encoding="utf-8")
        self.projects = self.home / "timelog_projects.json"
        self.projects.write_text(json.dumps({"projects": [
            {"name": "kettu-portal", "customer": "Kettu Logistics Oy"},
            {"name": "saimaa-site", "customer": "Saimaa Studio Oy"},
        ]}), encoding="utf-8")
        self.env = patch.dict(os.environ, {"GITTAN_HOME": str(self.home)})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def run_cli(self, *args):
        return CliRunner().invoke(app, [*args, "--projects-config", str(self.projects)])

    def test_show_json_lists_projects_per_customer(self):
        result = self.run_cli("customers-show", "--json")
        self.assertEqual(result.exit_code, 0, msg=result.output)
        out = json.loads(result.output)
        self.assertEqual(out["customers"][0]["projects"], ["kettu-portal"])
        self.assertEqual(out["customers"][0]["invoiced_periods"], 1)

    def test_set_rate_writes_backup_outside_the_glob(self):
        result = self.run_cli("customers-set", "kettu", "--hourly-rate", "99,50", "--json")
        self.assertEqual(result.exit_code, 0, msg=result.output)
        self.assertEqual(json.loads(result.output)["customer"]["hourly_rate_eur"], 99.5)
        self.assertEqual([p.name for p in self.dir.glob("*.yaml")], ["kettu.yaml"])
        self.assertEqual(len(list((self.dir / ".backup").glob("kettu.*.yaml"))), 1)
        self.run_cli("customers-set", "kettu", "--hourly-rate", "100")
        self.assertEqual(len(list((self.dir / ".backup").glob("kettu.*.yaml"))), 2)  # same second, own file

    def test_create_new_customer_with_name_as_key(self):
        result = self.run_cli("customers-set", "saimaa", "--create", "--name", "Saimaa Studio Oy", "--hourly-rate", "85", "--json")
        self.assertEqual(result.exit_code, 0, msg=result.output)
        out = json.loads(result.output)
        self.assertTrue(out["created"])
        self.assertEqual(out["customer"]["customer_keys"], ["Saimaa Studio Oy"])
        self.assertEqual(out["customer"]["projects"], ["saimaa-site"])
        self.assertEqual((self.dir / "saimaa.yaml").read_text(encoding="utf-8"),
                         "display_name: Saimaa Studio Oy\nhourly_rate_eur: 85\ngittan_customer_keys:\n  - Saimaa Studio Oy\n")

    def test_dry_run_and_refusals_write_nothing(self):
        result = self.run_cli("customers-set", "kettu", "--name", "New", "--dry-run")
        self.assertIn("Would save", result.output)
        cases = [
            ("customers-set", "Kettu", "--name", "x"),          # bad slug
            ("customers-set", "../x", "--name", "x"),
            ("customers-set", "kettu"),                          # nothing to change
            ("customers-set", "kettu", "--hourly-rate", "-5"),
            ("customers-set", "kettu", "--hourly-rate", "1.234"),
            ("customers-set", "nope", "--name", "x"),            # missing, no --create
            ("customers-set", "nope", "--create", "--hourly-rate", "5"),  # create without name
            ("customers-set", "kettu", "--name", 'a"b'),
        ]
        for args in cases:
            self.assertNotEqual(self.run_cli(*args).exit_code, 0, msg=str(args))
        self.assertEqual((self.dir / "kettu.yaml").read_text(encoding="utf-8"), KETTU)
        self.assertFalse((self.dir / "nope.yaml").exists())
        self.assertFalse((self.dir / ".backup").exists())


if __name__ == "__main__":
    unittest.main()
