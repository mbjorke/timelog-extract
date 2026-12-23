"""The autocommit timer never commits a key, and never loses one."""

import shutil
import tempfile
import unittest
from pathlib import Path

from tests import test_autocommit_push_visibility as shared
from tests.test_autocommit_push_visibility import _git, _init_repo

FAKE = '{"api_token": "not-a-real-key"}'


class AutocommitKeysTests(unittest.TestCase):
    run_script = shared.AutocommitPushVisibilityTests._run

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.data = self.root / "data"
        self.data.mkdir()
        _init_repo(self.data)
        (self.data / "note.md").write_text("first\n", encoding="utf-8")

    def tracked(self):
        return _git(self.data, "ls-files").stdout.split()

    def test_new_keys_stay_out_and_the_rest_is_committed(self):
        for name in ("integrations.json", "lovable.json", "serve-token", ".nocfo-abc.json"):
            (self.data / name).write_text(FAKE, encoding="utf-8")
        for _ in range(2):
            self.run_script(self.data)
        self.assertEqual(self.tracked(), ["note.md"])
        exclude = (self.data / ".git" / "info" / "exclude").read_text(encoding="utf-8").splitlines()
        self.assertEqual(exclude.count("/lovable.json"), 1)

    def test_a_key_committed_before_is_dropped_from_git_but_kept_on_disk(self):
        (self.data / "nocfo.json").write_text(FAKE, encoding="utf-8")
        _git(self.data, "add", "-A")
        _git(self.data, "commit", "-q", "-m", "seed")
        result = self.run_script(self.data)
        self.assertEqual(self.tracked(), ["note.md"])
        self.assertEqual((self.data / "nocfo.json").read_text(encoding="utf-8"), FAKE)
        self.assertIn("make a new key", result.stderr)
        self.assertNotIn("not-a-real-key", result.stderr)

    def test_a_gitignore_that_lets_json_through_does_not_let_a_key_through(self):
        (self.data / ".gitignore").write_text("!*.json\n", encoding="utf-8")
        for name in ("lovable.json", ".nocfo-abc.json"):
            (self.data / name).write_text(FAKE, encoding="utf-8")
        self.run_script(self.data)
        self.assertEqual(sorted(self.tracked()), [".gitignore", "note.md"])

    def test_a_temporary_key_file_committed_before_is_dropped_too(self):
        (self.data / ".nocfo-abc.json").write_text(FAKE, encoding="utf-8")
        _git(self.data, "add", "-A")
        _git(self.data, "commit", "-q", "-m", "seed")
        result = self.run_script(self.data)
        self.assertEqual(self.tracked(), ["note.md"])
        self.assertIn(".nocfo-abc.json holds a key", result.stderr)

    def pull_that_replays_the_removal(self, hook=""):
        """The clone has dropped the key from git, and pulls before that is pushed.

        ``hook`` runs while git rebases, after it has checked out the old key.
        """
        (self.data / "nocfo.json").write_text(FAKE, encoding="utf-8")
        _git(self.data, "add", "-A")
        _git(self.data, "commit", "-q", "-m", "seed")
        remote, other = self.root / "remote.git", self.root / "other"
        _git(self.root, "init", "-q", "--bare", "-b", "main", str(remote))
        _git(self.data, "remote", "add", "origin", str(remote))
        _git(self.data, "push", "-q", "-u", "origin", "main")
        self.run_script(self.data)  # the removal is committed here, not pushed

        _git(self.root, "clone", "-q", str(remote), str(other))
        (other / "phone.jsonl").write_text("{}\n", encoding="utf-8")
        _git(other, "add", "-A")
        _git(other, "commit", "-q", "-m", "sync")
        _git(other, "push", "-q")

        (self.data / "note.md").write_text("changed\n", encoding="utf-8")
        if hook:
            script = self.data / ".git" / "hooks" / "post-rewrite"
            script.write_text(f"#!/bin/sh\n{hook}\n", encoding="utf-8")
            script.chmod(0o755)
        self.remote = remote
        return self.run_script(self.data, GITTAN_AUTOCOMMIT_PUSH="1")

    def test_a_pull_that_replays_the_removal_does_not_take_the_key(self):
        result = self.pull_that_replays_the_removal()
        self.assertEqual(result.stderr, "")
        self.assertEqual((self.data / "nocfo.json").read_text(encoding="utf-8"), FAKE)
        self.assertEqual(sorted(self.tracked()), ["note.md", "phone.jsonl"])
        self.assertEqual(sorted(_git(self.remote, "ls-tree", "--name-only", "main").stdout.split()), ["note.md", "phone.jsonl"])

    def test_a_key_saved_during_the_pull_is_kept(self):
        self.pull_that_replays_the_removal(hook="printf new-key > nocfo.json")
        self.assertEqual((self.data / "nocfo.json").read_text(encoding="utf-8"), "new-key")

    def test_a_link_from_the_pull_does_not_get_the_key(self):
        self.pull_that_replays_the_removal(hook="ln -s note.md .nocfo.restore; ln -s note.md nocfo.json")
        self.assertNotIn("not-a-real-key", (self.data / "note.md").read_text(encoding="utf-8"))
        self.assertNotIn("not-a-real-key", _git(self.remote, "show", "main:note.md").stdout)

    def test_a_key_that_cannot_be_put_back_keeps_its_copy(self):
        # A folder in the way makes the copy back fail.
        result = self.pull_that_replays_the_removal(hook="mkdir nocfo.json")
        self.assertIn("could not put a key back", result.stderr)
        kept = Path(result.stderr.split("the copy is kept in ")[1].splitlines()[0])
        self.addCleanup(shutil.rmtree, kept, True)
        self.assertEqual((kept / "nocfo.json").read_text(encoding="utf-8"), FAKE)


if __name__ == "__main__":
    unittest.main()
