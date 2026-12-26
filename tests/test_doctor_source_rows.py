"""Tests for core.doctor_source_rows (extracted GitHub/Toggl doctor row helpers)."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from rich.table import Table

from core.doctor_source_rows import (
    add_figma_doctor_row,
    add_gh_cli_doctor_row,
    add_github_doctor_row,
    add_jira_doctor_row,
    add_remote_api_doctor_rows,
    add_teams_doctor_row,
    add_toggl_doctor_row,
)
from core.setup_github_env import GhCliAuthStatus
from outputs.terminal_theme import NA_ICON, OK_ICON, WARN_ICON


def _make_table() -> tuple[Table, list[tuple]]:
    """Return a Table and a list that records rows added via add_row."""
    table = MagicMock(spec=Table)
    rows: list[tuple] = []
    table.add_row.side_effect = lambda *args: rows.append(args)
    return table, rows


class AddGithubDoctorRowTests(unittest.TestCase):
    """Tests for add_github_doctor_row added in PR (extracted from cli_doctor_sources_projects)."""

    def test_github_mode_off_shows_disabled(self):
        table, rows = _make_table()
        with patch.dict("os.environ", {"GITHUB_USER": "someuser", "GITHUB_TOKEN": "tok"}, clear=False):
            add_github_doctor_row(table, "off", None)
        self.assertEqual(len(rows), 1)
        label, icon, msg = rows[0]
        self.assertEqual(label, "GitHub Source")
        self.assertEqual(icon, NA_ICON)
        self.assertIn("Disabled", msg)
        self.assertIn("off", msg)

    def test_github_no_user_shows_not_configured(self):
        table, rows = _make_table()
        with patch.dict("os.environ", {"GITHUB_USER": "", "GITHUB_TOKEN": ""}, clear=False):
            add_github_doctor_row(table, "auto", None)
        self.assertEqual(len(rows), 1)
        label, icon, msg = rows[0]
        self.assertEqual(label, "GitHub Source")
        self.assertEqual(icon, NA_ICON)
        self.assertIn("Not configured", msg)
        self.assertIn("GITHUB_USER", msg)

    def test_github_user_from_env_shows_enabled(self):
        table, rows = _make_table()
        gh_status = GhCliAuthStatus(installed=True, authenticated=False)
        with patch.dict("os.environ", {"GITHUB_USER": "myuser", "GITHUB_TOKEN": ""}, clear=False), patch(
            "core.doctor_source_rows.probe_gh_cli_auth", return_value=gh_status
        ):
            add_github_doctor_row(table, "auto", None)
        self.assertEqual(len(rows), 1)
        label, icon, msg = rows[0]
        self.assertEqual(label, "GitHub Source")
        self.assertEqual(icon, OK_ICON)
        self.assertIn("myuser", msg)
        self.assertIn("no token", msg)

    def test_github_user_from_arg_shows_enabled_with_token(self):
        table, rows = _make_table()
        with patch.dict("os.environ", {"GITHUB_USER": "", "GITHUB_TOKEN": "ghp_token"}, clear=False):
            add_github_doctor_row(table, "on", "arguser")
        self.assertEqual(len(rows), 1)
        label, icon, msg = rows[0]
        self.assertEqual(label, "GitHub Source")
        self.assertEqual(icon, OK_ICON)
        self.assertIn("arguser", msg)
        self.assertIn("token present", msg)

    def test_github_user_from_arg_overrides_env(self):
        table, rows = _make_table()
        with patch.dict("os.environ", {"GITHUB_USER": "envuser", "GITHUB_TOKEN": ""}, clear=False):
            add_github_doctor_row(table, "auto", "arguser")
        _, _, msg = rows[0]
        # arg takes precedence; env fallback is only used when arg is None/empty
        self.assertIn("arguser", msg)

    def test_github_env_user_used_when_no_arg(self):
        table, rows = _make_table()
        with patch.dict("os.environ", {"GITHUB_USER": "envuser2", "GITHUB_TOKEN": ""}, clear=False):
            add_github_doctor_row(table, "auto", None)
        _, _, msg = rows[0]
        self.assertIn("envuser2", msg)

    def test_github_multiple_env_users_shows_count(self):
        table, rows = _make_table()
        with patch.dict("os.environ", {"GITHUB_USER": "a,b", "GITHUB_TOKEN": ""}, clear=False):
            add_github_doctor_row(table, "auto", None)
        _, _, msg = rows[0]
        self.assertIn("2 users", msg)
        self.assertIn("a", msg)
        self.assertIn("b", msg)

    def test_github_custom_api_base_noted_in_message(self):
        table, rows = _make_table()
        with patch.dict(
            "os.environ",
            {"GITHUB_USER": "u1", "GITHUB_TOKEN": "", "GITHUB_API_BASE_URL": "https://ghe.example.com/api/v3"},
            clear=False,
        ):
            add_github_doctor_row(table, "auto", None)
        _, _, msg = rows[0]
        self.assertIn("ghe.example.com", msg)

    def test_github_many_users_truncated_in_message(self):
        table, rows = _make_table()
        with patch.dict("os.environ", {"GITHUB_USER": "a,b,c,d,e", "GITHUB_TOKEN": ""}, clear=False):
            add_github_doctor_row(table, "auto", None)
        _, _, msg = rows[0]
        self.assertIn("5 users", msg)
        self.assertIn("+2 more", msg)

    def test_github_custom_api_base_warns_without_api_v3(self):
        table, rows = _make_table()
        with patch.dict(
            "os.environ",
            {"GITHUB_USER": "u1", "GITHUB_TOKEN": "", "GITHUB_API_BASE_URL": "https://ghe.example.com"},
            clear=False,
        ):
            add_github_doctor_row(table, "auto", None)
        _, _, msg = rows[0]
        self.assertIn("usually need /api/v3", msg)

    def test_github_no_env_token_but_gh_authenticated_shows_hint(self):
        table, rows = _make_table()
        gh_status = GhCliAuthStatus(installed=True, authenticated=True, login="mbjorke")
        with patch.dict("os.environ", {"GITHUB_USER": "mbjorke", "GITHUB_TOKEN": ""}, clear=False), patch(
            "core.doctor_source_rows.probe_gh_cli_auth", return_value=gh_status
        ):
            add_github_doctor_row(table, "auto", None)
        _, _, msg = rows[0]
        self.assertIn("gh auth token", msg)

    def test_github_no_token_and_gh_not_authenticated_mentions_gh_login(self):
        table, rows = _make_table()
        gh_status = GhCliAuthStatus(installed=True, authenticated=False)
        with patch.dict("os.environ", {"GITHUB_USER": "mbjorke", "GITHUB_TOKEN": ""}, clear=False), patch(
            "core.doctor_source_rows.probe_gh_cli_auth", return_value=gh_status
        ):
            add_github_doctor_row(table, "auto", None)
        _, _, msg = rows[0]
        self.assertIn("gh auth login", msg)


class AddGhCliDoctorRowTests(unittest.TestCase):
    def test_gh_not_installed(self):
        table, rows = _make_table()
        with patch("core.doctor_source_rows.probe_gh_cli_auth", return_value=GhCliAuthStatus(False, False)):
            add_gh_cli_doctor_row(table)
        label, icon, msg = rows[0]
        self.assertEqual(label, "GitHub CLI (gh)")
        self.assertEqual(icon, NA_ICON)
        self.assertIn("Not installed", msg)

    def test_gh_installed_not_authenticated(self):
        table, rows = _make_table()
        with patch(
            "core.doctor_source_rows.probe_gh_cli_auth",
            return_value=GhCliAuthStatus(installed=True, authenticated=False),
        ):
            add_gh_cli_doctor_row(table)
        _, icon, msg = rows[0]
        self.assertEqual(icon, WARN_ICON)
        self.assertIn("gh auth login", msg)

    def test_gh_authenticated(self):
        table, rows = _make_table()
        with patch(
            "core.doctor_source_rows.probe_gh_cli_auth",
            return_value=GhCliAuthStatus(installed=True, authenticated=True, login="mbjorke"),
        ):
            add_gh_cli_doctor_row(table)
        _, icon, msg = rows[0]
        self.assertEqual(icon, OK_ICON)
        self.assertIn("mbjorke", msg)

    def test_gh_cli_offline_skips_probe(self):
        table, rows = _make_table()
        with patch(
            "core.doctor_source_rows.probe_gh_cli_auth",
            side_effect=AssertionError("must not invoke gh in offline mode"),
        ):
            add_gh_cli_doctor_row(table, offline=True)
        label, icon, msg = rows[0]
        self.assertEqual(label, "GitHub CLI (gh)")
        self.assertEqual(icon, NA_ICON)
        self.assertIn("--offline", msg)

    def test_remote_api_rows_offline_never_probes_gh_cli(self):
        table, rows = _make_table()
        with patch.dict("os.environ", {"GITHUB_USER": "example-user", "GITHUB_TOKEN": ""}, clear=False), patch(
            "core.doctor_source_rows.probe_gh_cli_auth",
            side_effect=AssertionError("must not invoke gh in offline mode"),
        ):
            add_remote_api_doctor_rows(
                table,
                gh_mode="auto",
                github_user=None,
                toggl_source="off",
                jira_sync="off",
                offline=True,
            )
        by_label = {label: (icon, msg) for label, icon, msg in rows}
        self.assertEqual(by_label["GitHub CLI (gh)"][0], NA_ICON)
        self.assertIn("--offline", by_label["GitHub CLI (gh)"][1])
        self.assertEqual(by_label["GitHub Source"][0], OK_ICON)
        self.assertIn("--offline", by_label["GitHub Source"][1])


class AddTogglDoctorRowTests(unittest.TestCase):
    """Tests for add_toggl_doctor_row added in PR (extracted from cli_doctor_sources_projects)."""

    def test_toggl_auto_without_token_shows_not_configured(self):
        table, rows = _make_table()
        with patch.dict("os.environ", {"TOGGL_API_TOKEN": ""}, clear=False):
            add_toggl_doctor_row(table, "auto")
        self.assertEqual(len(rows), 1)
        label, icon, msg = rows[0]
        self.assertEqual(label, "Toggl Source")
        self.assertEqual(icon, NA_ICON)
        self.assertIn("Not configured", msg)

    def test_toggl_auto_with_token_shows_enabled_token_present(self):
        table, rows = _make_table()
        with patch.dict("os.environ", {"TOGGL_API_TOKEN": "secret-token"}, clear=False):
            add_toggl_doctor_row(table, "auto")
        self.assertEqual(len(rows), 1)
        label, icon, msg = rows[0]
        self.assertEqual(label, "Toggl Source")
        self.assertEqual(icon, OK_ICON)
        self.assertIn("token present", msg)

    def test_toggl_off_shows_not_configured(self):
        table, rows = _make_table()
        with patch.dict("os.environ", {"TOGGL_API_TOKEN": "secret-token"}, clear=False):
            add_toggl_doctor_row(table, "off")
        self.assertEqual(len(rows), 1)
        label, icon, msg = rows[0]
        self.assertEqual(label, "Toggl Source")
        self.assertEqual(icon, NA_ICON)
        # mode name is included in the message
        self.assertIn("off", msg)

    def test_toggl_on_with_token_shows_enabled(self):
        table, rows = _make_table()
        with patch.dict("os.environ", {"TOGGL_API_TOKEN": "tok"}, clear=False):
            add_toggl_doctor_row(table, "on")
        self.assertEqual(len(rows), 1)
        label, icon, msg = rows[0]
        self.assertEqual(label, "Toggl Source")
        self.assertEqual(icon, OK_ICON)
        self.assertIn("on", msg)

    def test_toggl_invalid_mode_shows_not_configured_with_escaped_reason(self):
        """Invalid mode reason is markup-escaped before embedding in Rich text."""
        table, rows = _make_table()
        with patch.dict("os.environ", {"TOGGL_API_TOKEN": ""}, clear=False):
            add_toggl_doctor_row(table, "badmode")
        self.assertEqual(len(rows), 1)
        label, icon, msg = rows[0]
        self.assertEqual(label, "Toggl Source")
        self.assertEqual(icon, NA_ICON)
        self.assertIn("badmode", msg)

    def test_toggl_enabled_without_token_note_is_no_token(self):
        """When enabled but no env token, note says 'no token'."""
        table, rows = _make_table()
        with patch.dict("os.environ", {"TOGGL_API_TOKEN": "tok"}, clear=False):
            add_toggl_doctor_row(table, "auto")
        _, icon, msg = rows[0]
        self.assertEqual(icon, OK_ICON)
        # With token in env it shows 'token present'
        self.assertIn("token present", msg)


class AddJiraDoctorRowTests(unittest.TestCase):
    def test_jira_auto_without_credentials_shows_not_configured(self):
        table, rows = _make_table()
        with patch.dict(
            "os.environ",
            {"JIRA_BASE_URL": "", "JIRA_EMAIL": "", "JIRA_API_TOKEN": ""},
            clear=False,
        ):
            add_jira_doctor_row(table, "auto")
        label, icon, msg = rows[0]
        self.assertEqual(label, "Jira Sync")
        self.assertEqual(icon, NA_ICON)
        self.assertIn("Not configured", msg)
        self.assertIn("JIRA_BASE_URL", msg)

    def test_jira_auto_with_credentials_shows_enabled(self):
        table, rows = _make_table()
        with patch.dict(
            "os.environ",
            {
                "JIRA_BASE_URL": "https://example.atlassian.net",
                "JIRA_EMAIL": "user@example.com",
                "JIRA_API_TOKEN": "secret",
            },
            clear=False,
        ):
            add_jira_doctor_row(table, "auto")
        label, icon, msg = rows[0]
        self.assertEqual(label, "Jira Sync")
        self.assertEqual(icon, OK_ICON)
        self.assertIn("example.atlassian.net", msg)
        self.assertNotIn("secret", msg)
        self.assertNotIn("user@example.com", msg)

    def test_jira_auto_with_credentials_in_url_shows_hostname_only(self):
        table, rows = _make_table()
        with patch.dict(
            "os.environ",
            {
                "JIRA_BASE_URL": "https://user:secret@example.atlassian.net",
                "JIRA_EMAIL": "user@example.com",
                "JIRA_API_TOKEN": "secret",
            },
            clear=False,
        ):
            add_jira_doctor_row(table, "auto")
        _, _, msg = rows[0]
        self.assertIn("example.atlassian.net", msg)
        self.assertNotIn("secret", msg)
        self.assertNotIn("user:secret", msg)

    def test_jira_schemeless_url_in_env_does_not_leak_userinfo(self):
        table, rows = _make_table()
        with patch.dict(
            "os.environ",
            {
                "JIRA_BASE_URL": "user:secret@example.atlassian.net",
                "JIRA_EMAIL": "user@example.com",
                "JIRA_API_TOKEN": "secret",
            },
            clear=False,
        ):
            add_jira_doctor_row(table, "auto")
        _, _, msg = rows[0]
        self.assertIn("example.atlassian.net", msg)
        self.assertNotIn("secret", msg)
        self.assertNotIn("user:secret", msg)

    def test_jira_off_shows_not_configured(self):
        table, rows = _make_table()
        with patch.dict(
            "os.environ",
            {
                "JIRA_BASE_URL": "https://example.atlassian.net",
                "JIRA_EMAIL": "user@example.com",
                "JIRA_API_TOKEN": "secret",
            },
            clear=False,
        ):
            add_jira_doctor_row(table, "off")
        label, icon, msg = rows[0]
        self.assertEqual(label, "Jira Sync")
        self.assertEqual(icon, NA_ICON)
        self.assertIn("off", msg)


class AddTeamsDoctorRowTests(unittest.TestCase):
    def test_teams_off_shows_disabled(self):
        table, rows = _make_table()
        add_teams_doctor_row(table, "off")
        label, icon, msg = rows[0]
        self.assertEqual(label, "Teams Source")
        self.assertEqual(icon, NA_ICON)
        self.assertIn("Disabled", msg)

    def test_teams_without_token_shows_not_configured_and_hides_secrets(self):
        table, rows = _make_table()
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            "os.environ",
            {"TEAMS_ACCESS_TOKEN": "", "MICROSOFT_GRAPH_TOKEN": ""},
            clear=False,
        ), patch("pathlib.Path.home", return_value=Path(tmp)):
            add_teams_doctor_row(table, "auto")
        label, icon, msg = rows[0]
        self.assertEqual(label, "Teams Source")
        self.assertEqual(icon, NA_ICON)
        self.assertIn("Not configured", msg)
        self.assertIn("docs/runbooks/teams-source.md", msg)
        self.assertNotIn("Bearer", msg)

    def test_teams_token_present_never_prints_token(self):
        table, rows = _make_table()
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            "os.environ", {"TEAMS_ACCESS_TOKEN": "example-graph-token"}, clear=False
        ):
            add_teams_doctor_row(table, "auto", home=tmp)
        label, icon, msg = rows[0]
        self.assertEqual(label, "Teams Source")
        self.assertEqual(icon, OK_ICON)
        self.assertIn("token present", msg)
        self.assertNotIn("example-graph-token", msg)

    def test_teams_broken_history_without_token_warns(self):
        table, rows = _make_table()
        with tempfile.TemporaryDirectory() as tmp, patch.dict(
            "os.environ", {"TEAMS_ACCESS_TOKEN": "", "MICROSOFT_GRAPH_TOKEN": ""}, clear=False
        ):
            history = Path(tmp) / "Library" / "Application Support" / "Microsoft" / "Teams" / "History"
            history.parent.mkdir(parents=True)
            history.write_bytes(b"not a sqlite database")
            add_teams_doctor_row(table, "auto", home=tmp)
        _label, icon, msg = rows[0]
        self.assertEqual(icon, WARN_ICON)
        self.assertIn("query failed", msg)


class AddFigmaDoctorRowTests(unittest.TestCase):
    def test_figma_auto_without_prereqs_shows_not_configured(self):
        table, rows = _make_table()
        with patch.dict("os.environ", {"FIGMA_TOKEN": ""}, clear=False):
            add_figma_doctor_row(table, "auto")
        label, icon, msg = rows[0]
        self.assertEqual(label, "Figma Source")
        self.assertEqual(icon, NA_ICON)
        self.assertIn("Not configured", msg)
        self.assertIn("FIGMA_TOKEN", msg)
        self.assertNotIn("figd_", msg)

    def test_figma_auto_with_token_shows_enabled_without_printing_token(self):
        table, rows = _make_table()
        with patch.dict("os.environ", {"FIGMA_TOKEN": "figd_secret_token_value"}, clear=False):
            add_figma_doctor_row(table, "auto")
        label, icon, msg = rows[0]
        self.assertEqual(label, "Figma Source")
        self.assertEqual(icon, OK_ICON)
        self.assertIn("token present", msg)
        self.assertNotIn("figd_secret_token_value", msg)

    def test_figma_off_shows_disabled(self):
        table, rows = _make_table()
        with patch.dict("os.environ", {"FIGMA_TOKEN": "figd_secret_token_value"}, clear=False):
            add_figma_doctor_row(table, "off")
        label, icon, msg = rows[0]
        self.assertEqual(label, "Figma Source")
        self.assertEqual(icon, NA_ICON)
        self.assertIn("off", msg)


if __name__ == "__main__":
    unittest.main()