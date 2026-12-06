"""Cloud sessions capture their own evidence before the container goes away.

The hook script runs after every turn of a Claude Code cloud session. It must
be a no-op anywhere it was not asked for, label each container distinctly
(every container shares one host name), push to the private data repo, and
never break the session it runs in.
"""

import os
import stat
import subprocess
import tempfile
import textwrap
import unittest
from contextlib import ExitStack
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "hooks" / "claude_cloud_capture.sh"

_GIT_IDENTITY = {
    "GIT_AUTHOR_NAME": "T",
    "GIT_AUTHOR_EMAIL": "t@e.test",
    "GIT_COMMITTER_NAME": "T",
    "GIT_COMMITTER_EMAIL": "t@e.test",
}

# Stand-in for `gittan capture`: records its arguments and writes one record
# into a per-device month file, the way the real capture files evidence.
_FAKE_GITTAN = textwrap.dedent(
    """\
    #!/usr/bin/env bash
    echo "$@" >> "$FAKE_GITTAN_LOG"
    [ "${FAKE_GITTAN_FAIL:-0}" = "1" ] && { echo "boom" >&2; exit 3; }
    [ "${FAKE_GITTAN_DISABLED:-0}" = "1" ] && { echo "Capture skipped: shadow_log is not on."; exit 0; }
    [ "${FAKE_GITTAN_EMPTY:-0}" = "1" ] && exit 0
    device=""
    while [ $# -gt 0 ]; do
      [ "$1" = "--device" ] && device="$2"
      shift
    done
    mkdir -p "$GITTAN_HOME/evidence"
    echo "{\\"n\\": $(date +%s%N)}" >> "$GITTAN_HOME/evidence/2026-12.$device.jsonl"
    """
)


def _git(cwd, *args):
    return subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True,
        env={**os.environ, **_GIT_IDENTITY},
    )


class CloudCaptureHookTests(unittest.TestCase):
    def setUp(self):
        self._stack = ExitStack()
        root = Path(self._stack.enter_context(tempfile.TemporaryDirectory()))
        self.remote = root / "data.git"
        _git(root, "init", "-q", "--bare", "-b", "main", str(self.remote))
        seed = root / "seed"
        _git(root, "clone", "-q", str(self.remote), str(seed))
        (seed / "README.md").write_text("data\n", encoding="utf-8")
        _git(seed, "add", "-A")
        _git(seed, "commit", "-q", "-m", "seed")
        _git(seed, "push", "-q", "origin", "HEAD:main")
        self.data = root / "gittan-home"
        _git(root, "clone", "-q", str(self.remote), str(self.data))
        self.other = root / "other-session"
        _git(root, "clone", "-q", str(self.remote), str(self.other))
        self._consent("on")
        self.gittan = root / "gittan"
        self.gittan.write_text(_FAKE_GITTAN, encoding="utf-8")
        self.gittan.chmod(self.gittan.stat().st_mode | stat.S_IXUSR)
        self.calls = root / "calls.log"

    def _consent(self, value):
        # Untracked in the data repo; the hook only ever commits evidence/.
        (self.data / "timelog_projects.json").write_text(
            '{"shadow_log": "%s", "projects": []}\n' % value, encoding="utf-8"
        )

    def tearDown(self):
        self._stack.close()

    def _run(self, event="Stop", session_id="x", **env):
        base = {
            **os.environ,
            **_GIT_IDENTITY,
            "CLAUDE_CODE_REMOTE": "true",
            "CLAUDE_CODE_REMOTE_SESSION_ID": "session_01ABCdefGHIjkl",
            "GITTAN_HOME": str(self.data),
            "GITTAN_BIN": str(self.gittan),
            "FAKE_GITTAN_LOG": str(self.calls),
        }
        base.pop("GITTAN_DEVICE", None)
        base.pop("CLAUDE_CODE_SESSION_ID", None)
        base.pop("GITTAN_PROJECTS_CONFIG", None)
        base.update(env)
        return subprocess.run(
            ["bash", str(SCRIPT)], capture_output=True, text=True, env=base,
            input='{"hook_event_name": "%s", "session_id": "%s"}' % (event, session_id),
        )

    def _remote_files(self):
        out = _git(self.remote, "ls-tree", "-r", "--name-only", "main").stdout
        return out.split()

    def test_pushes_captured_evidence_under_a_session_device_label(self):
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("evidence/2026-12.claude-cloud-ABCdefGHIjkl.jsonl", self._remote_files())
        args = self.calls.read_text(encoding="utf-8")
        self.assertIn("capture --if-enabled --device claude-cloud-ABCdefGHIjkl", args)

    def test_does_nothing_outside_a_cloud_session(self):
        result = self._run(CLAUDE_CODE_REMOTE="")
        self.assertEqual(result.returncode, 0)
        self.assertFalse(self.calls.exists())
        self.assertEqual(self._remote_files(), ["README.md"])

    def test_does_nothing_without_a_data_repo(self):
        result = self._run(GITTAN_HOME="")
        self.assertEqual(result.returncode, 0)
        self.assertFalse(self.calls.exists())

    def test_device_label_can_be_overridden(self):
        self._run(GITTAN_DEVICE="phone-session")
        self.assertIn("evidence/2026-12.phone-session.jsonl", self._remote_files())

    def test_a_second_stop_soon_after_is_skipped_but_session_end_runs(self):
        self._run()
        self._run()
        self.assertEqual(len(self.calls.read_text(encoding="utf-8").splitlines()), 1)
        self._run(event="SessionEnd")
        self.assertEqual(len(self.calls.read_text(encoding="utf-8").splitlines()), 2)

    def test_rebases_over_another_session_that_pushed_first(self):
        (self.other / "evidence").mkdir()
        (self.other / "evidence" / "2026-12.claude-cloud-other.jsonl").write_text("{}\n", encoding="utf-8")
        _git(self.other, "add", "-A")
        _git(self.other, "commit", "-q", "-m", "other session")
        _git(self.other, "push", "-q")
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        files = self._remote_files()
        self.assertIn("evidence/2026-12.claude-cloud-other.jsonl", files)
        self.assertIn("evidence/2026-12.claude-cloud-ABCdefGHIjkl.jsonl", files)

    def test_local_edits_outside_evidence_do_not_block_the_upload(self):
        (self.other / "x.md").write_text("x\n", encoding="utf-8")
        _git(self.other, "add", "-A")
        _git(self.other, "commit", "-q", "-m", "other")
        _git(self.other, "push", "-q")
        (self.data / "README.md").write_text("edited locally\n", encoding="utf-8")
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("evidence/2026-12.claude-cloud-ABCdefGHIjkl.jsonl", self._remote_files())
        self.assertEqual((self.data / "README.md").read_text(encoding="utf-8"), "edited locally\n")
        shown = _git(self.remote, "show", "main:README.md").stdout
        self.assertEqual(shown, "data\n")

    def test_a_conflicting_local_edit_never_leaves_conflict_markers(self):
        # The local edit wins: it may be the operator turning capture off.
        (self.other / "README.md").write_text("upstream\n", encoding="utf-8")
        _git(self.other, "commit", "-qam", "other")
        _git(self.other, "push", "-q")
        (self.data / "README.md").write_text("local\n", encoding="utf-8")
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("conflicted with upstream", result.stderr)
        self.assertEqual((self.data / "README.md").read_text(encoding="utf-8"), "local\n")
        self.assertEqual(_git(self.remote, "show", "main:README.md").stdout, "upstream\n")
        self.assertIn("autostash", _git(self.data, "stash", "list").stdout)
        self.assertIn("evidence/2026-12.claude-cloud-ABCdefGHIjkl.jsonl", self._remote_files())

    def test_a_failed_capture_is_reported_and_never_breaks_the_session(self):
        result = self._run(FAKE_GITTAN_FAIL="1")
        self.assertEqual(result.returncode, 0)
        self.assertIn("capture failed", result.stderr)
        self.assertIn("boom", result.stderr)

    def test_a_failed_push_is_reported_and_keeps_the_commit(self):
        _git(self.data, "remote", "set-url", "origin", str(self.data / "nowhere.git"))
        result = self._run()
        self.assertEqual(result.returncode, 0)
        self.assertIn("failed", result.stderr)
        log = _git(self.data, "log", "--oneline", "-1").stdout
        self.assertIn("capture: claude-cloud-ABCdefGHIjkl", log)

    def test_session_id_comes_from_the_payload_when_not_exported(self):
        self._run(CLAUDE_CODE_REMOTE_SESSION_ID="", session_id="abc-123-payload")
        self.assertIn("evidence/2026-12.claude-cloud-123-payload.jsonl", self._remote_files())

    def test_disabled_capture_pushes_nothing_not_even_config_edits(self):
        self._consent("off")
        result = self._run(FAKE_GITTAN_DISABLED="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self._remote_files(), ["README.md"])
        self.assertEqual(_git(self.data, "log", "--oneline").stdout.count("\n"), 1)

    def test_a_commit_that_failed_to_push_is_retried_next_run(self):
        good = _git(self.data, "remote", "get-url", "origin").stdout.strip()
        _git(self.data, "remote", "set-url", "origin", str(self.data / "nowhere.git"))
        self._run()
        self.assertEqual(self._remote_files(), ["README.md"])
        _git(self.data, "remote", "set-url", "origin", good)
        result = self._run(event="SessionEnd", FAKE_GITTAN_EMPTY="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("evidence/2026-12.claude-cloud-ABCdefGHIjkl.jsonl", self._remote_files())

    def test_a_failed_capture_still_uploads_pending_commits(self):
        good = _git(self.data, "remote", "get-url", "origin").stdout.strip()
        _git(self.data, "remote", "set-url", "origin", str(self.data / "nowhere.git"))
        self._run()
        _git(self.data, "remote", "set-url", "origin", good)
        result = self._run(event="SessionEnd", FAKE_GITTAN_FAIL="1")
        self.assertEqual(result.returncode, 0)
        self.assertIn("capture failed", result.stderr)
        self.assertIn("evidence/2026-12.claude-cloud-ABCdefGHIjkl.jsonl", self._remote_files())

    def test_opt_out_stops_publishing_pending_commits(self):
        good = _git(self.data, "remote", "get-url", "origin").stdout.strip()
        _git(self.data, "remote", "set-url", "origin", str(self.data / "nowhere.git"))
        self._run()
        _git(self.data, "remote", "set-url", "origin", good)
        self._consent("off")
        result = self._run(event="SessionEnd", FAKE_GITTAN_DISABLED="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self._remote_files(), ["README.md"])

    def test_opt_out_holds_even_when_capture_fails_early(self):
        good = _git(self.data, "remote", "get-url", "origin").stdout.strip()
        _git(self.data, "remote", "set-url", "origin", str(self.data / "nowhere.git"))
        self._run()
        _git(self.data, "remote", "set-url", "origin", good)
        self._consent("off")
        calls_before = self.calls.read_text(encoding="utf-8")
        result = self._run(event="SessionEnd", FAKE_GITTAN_FAIL="1")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(self._remote_files(), ["README.md"])
        self.assertEqual(self.calls.read_text(encoding="utf-8"), calls_before)

    def test_missing_or_malformed_config_means_no_consent(self):
        (self.data / "timelog_projects.json").write_text("{not json", encoding="utf-8")
        self._run()
        self.assertFalse(self.calls.exists())
        (self.data / "timelog_projects.json").unlink()
        self._run(event="SessionEnd")
        self.assertFalse(self.calls.exists())
        self.assertEqual(self._remote_files(), ["README.md"])

    def test_projects_config_override_is_read_like_gittan_reads_it(self):
        # gittan strips GITTAN_PROJECTS_CONFIG and expands "~"; the consent
        # check must too, or it reads the wrong file (or none at all).
        self._consent("off")
        home = self.data.parent / "home"
        (home / ".gittan").mkdir(parents=True)
        (home / ".gittan" / "timelog_projects.json").write_text(
            '{"shadow_log": "on", "projects": []}\n', encoding="utf-8"
        )
        result = self._run(HOME=str(home), GITTAN_PROJECTS_CONFIG="  ~/.gittan/timelog_projects.json ")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.calls.exists())
        self.calls.unlink()
        # A blank override falls back to the data repo's config, which is off.
        self._run(event="SessionEnd", GITTAN_PROJECTS_CONFIG="   ")
        self.assertFalse(self.calls.exists())

    def test_a_local_deletion_survives_a_conflicting_upstream_edit(self):
        (self.other / "README.md").write_text("upstream\n", encoding="utf-8")
        _git(self.other, "commit", "-qam", "other")
        _git(self.other, "push", "-q")
        (self.data / "README.md").unlink()
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.data / "README.md").exists())
        self.assertEqual(_git(self.data, "diff", "--name-only", "--diff-filter=U").stdout, "")
        self.assertIn("evidence/2026-12.claude-cloud-ABCdefGHIjkl.jsonl", self._remote_files())

    def test_missing_gittan_is_reported(self):
        result = self._run(GITTAN_BIN="/nonexistent/gittan")
        self.assertEqual(result.returncode, 0)
        self.assertIn("gittan not found", result.stderr)


if __name__ == "__main__":
    unittest.main()
