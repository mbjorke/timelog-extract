"""The person's own commits as a source: a new user's git work is in the first report."""

import json
import os
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from rich.table import Table

from collectors.local_commits import collect_local_commits, commit_repos, local_commits_enabled
from core.bridge_intent import intent_show
from core.config import load_projects_config_payload
from core.doctor_git_commits_row import add_git_commits_row
from core.doctor_json import fix_for, table_checks
from core.events import make_event
from core.git_tool import git_available
from core.onboarding import FirstCustomer, apply_first_customer

DAY = datetime(2026, 12, 21, tzinfo=timezone.utc)
ME = "nora@example.com"


@unittest.skipUnless(git_available(), "needs git")
class LocalCommitsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        env = mock.patch.dict(
            os.environ, {"HOME": str(self.home), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
        )
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("GITTAN_HOME", None)

    def git(self, repo, *args, **env):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env={**os.environ, **env})

    def repo(self, rel, email=ME, remote=""):
        path = self.home / rel
        path.mkdir(parents=True)
        self.git(path, "init", "-q", "-b", "main")
        if email:
            self.git(path, "config", "user.email", email)
            self.git(path, "config", "user.name", "Nora")
        if remote:
            self.git(path, "remote", "add", "origin", remote)
        return path

    def commit(self, repo, subject, hour, author=ME, rewritten=None):
        at = (DAY + timedelta(hours=hour)).isoformat()
        self.git(
            repo, "commit", "-q", "--allow-empty", "-m", subject,
            GIT_AUTHOR_DATE=at, GIT_AUTHOR_EMAIL=author, GIT_COMMITTER_DATE=(rewritten or DAY + timedelta(hours=hour)).isoformat(),
            GIT_AUTHOR_NAME="Nora", GIT_COMMITTER_NAME="Nora", GIT_COMMITTER_EMAIL=author,
        )

    def collect(self, profiles=(), classify=lambda text, profiles: ""):
        return collect_local_commits(
            list(profiles), DAY, DAY + timedelta(days=1), self.home, timezone.utc, classify,
            lambda source, ts, detail, project, anchors=None: make_event(source, ts, detail, project, "Uncategorized", anchors),
        )

    def test_a_repo_without_any_setup_gives_its_commits(self):
        shop = self.repo("projects/webshop")
        self.commit(shop, "Yesterday", -2)
        self.commit(shop, "Add checkout page", 9)
        (event,) = self.collect()
        self.assertEqual((event["source"], event["detail"]), ("Git commits", "[webshop] Add checkout page"))
        self.assertEqual(event["anchors"], {"dir": "webshop", "session": "git-webshop-2026-12-21"})

    def test_a_repo_on_github_is_known_by_its_address(self):
        self.commit(self.repo("code/site", remote="git@github.com:Kettu/Site.git"), "Start", 9)
        self.assertEqual(self.collect()[0]["anchors"]["repo"], "kettu/site")

    def test_only_the_persons_own_commits(self):
        shop = self.repo("code/shop")
        self.commit(shop, "Mine", 9)
        self.commit(shop, "A colleague's", 10, author="other@example.com")
        self.commit(shop, "Looks alike", 11, author=f"x{ME}")
        self.commit(self.repo("code/nameless", email=""), "Whose?", 9)
        self.assertEqual([e["detail"] for e in self.collect()], ["[shop] Mine"])

    def test_worktrees_branches_and_rebased_copies_count_once(self):
        shop = self.repo("code/shop")
        self.commit(shop, "On main", 9)
        self.git(shop, "worktree", "add", "-q", "-b", "side", str(self.home / "code" / "shop-side"))
        self.commit(self.home / "code" / "shop-side", "On a side branch", 10)
        self.commit(shop, "On a side branch", 10, rewritten=DAY + timedelta(days=5))
        self.assertEqual(sorted(e["timestamp"].hour for e in self.collect()), [9, 10])

    def test_the_repository_decides_the_project_not_the_message(self):
        shop = self.repo("code/shop")
        self.commit(shop, "Same fix as for Acme", 9)

        def by_word(text, profiles):
            return "Acme" if "acme" in text.lower() else ""

        self.assertEqual(self.collect(classify=by_word)[0]["project"], "Uncategorized")
        named = [{"name": "Shop AB", "git_repo": str(shop)}]
        self.assertEqual(self.collect(named, by_word)[0]["project"], "Shop AB")

    def test_the_web_view_can_ask_who_the_commits_were_for(self):
        self.commit(self.repo("code/shop"), "Add checkout page", 9)
        config = self.home / ".gittan" / "timelog_projects.json"
        answer = intent_show({"from": "2026-12-21", "to": "2026-12-21"}, config, config.parent)
        (row,) = answer["data"]["sessions"]
        self.assertEqual((row["source"], row["dir"], row["firstPrompt"]), ("Git commits", "shop", "[shop] Add checkout page"))

    def test_gittans_own_data_folder_is_not_work(self):
        data = self.repo(".gittan")
        self.assertEqual(commit_repos([{"name": "x", "git_repo": str(data)}], self.home), [])

    def test_on_for_new_people_and_off_for_a_config_from_before(self):
        config = self.home / ".gittan" / "timelog_projects.json"
        self.assertTrue(local_commits_enabled(config))
        apply_first_customer(FirstCustomer(customer="Kettu Oy", project="Kettu"), config, self.home / ".gittan")
        self.assertEqual(load_projects_config_payload(config)["git_commits"], "on")
        self.assertTrue(local_commits_enabled(config))
        config.write_text(json.dumps({"projects": [{"name": "Kettu"}]}))
        self.assertFalse(local_commits_enabled(config))
        config.write_text("{broken")
        self.assertFalse(local_commits_enabled(config))

    def test_doctor_says_what_is_counted_and_how_to_turn_it_on(self):
        def row():
            table = Table("Source", "Status", "Detail")
            add_git_commits_row(table, self.home / "projects.json", [], self.home)
            return table_checks(table)[0]

        self.assertEqual(row()["status"], "na")
        self.repo("code/nameless", email="")
        self.assertEqual(row()["status"], "warn")
        self.repo("code/shop")
        self.assertIn("in 1 repo(s)", row()["detail"])
        (self.home / "projects.json").write_text(json.dumps({"projects": [{"name": "Kettu"}]}))
        self.assertIn('"git_commits": "on"', row()["detail"])


class AccessTextTest(unittest.TestCase):
    def test_full_disk_access_is_only_mentioned_on_a_mac(self):
        for platform, key in (("darwin", "full_disk_access"), ("linux", "read_permission")):
            with mock.patch("core.doctor_json.sys.platform", platform):
                self.assertEqual(fix_for("Chrome", "fail", "No read permission")["key"], key)


if __name__ == "__main__":
    unittest.main()
