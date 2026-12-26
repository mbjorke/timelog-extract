"""packaging/install/gittan-install.sh, with stand-ins for every program it calls."""

import os
import shlex
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "packaging" / "install" / "gittan-install.sh"
# What the script may use besides Python and the installers themselves.
TOOLS = ["bash", "sh", "awk", "grep", "head", "mktemp", "rm", "dirname", "basename", "uname", "mkdir", "chmod", "cat"]

FAKE_UV = """#!/bin/sh
echo "uv $*" >> "$HOME/calls"
case "$1 $2 $3" in
  "tool dir --bin") mkdir -p "$HOME/.local/share"; echo "$HOME/.local/share/../bin" ;;
  "tool dir "*) echo "$HOME/tools" ;;
  "tool install "*) mkdir -p "$HOME/.local/bin"; printf '#!/bin/sh\\necho gittan 9.9\\n' > "$HOME/.local/bin/gittan"; chmod +x "$HOME/.local/bin/gittan" ;;
esac
"""


@unittest.skipUnless(shutil.which("bash"), "needs bash")
class InstallScriptTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.bin = self.root / "bin"
        self.home = self.root / "my home"  # a space, as some people have
        self.bin.mkdir()
        self.home.mkdir()
        for tool in TOOLS:
            (self.bin / tool).symlink_to(shutil.which(tool))

    def fake(self, name, text):
        path = self.bin / name
        path.write_text(text)
        path.chmod(path.stat().st_mode | stat.S_IXUSR)

    def run_script(self, *args):
        done = subprocess.run(
            [str(self.bin / "bash"), str(SCRIPT), *args],
            env={"HOME": str(self.home), "PATH": str(self.bin)},
            capture_output=True, text=True, timeout=30,
        )
        calls = self.home / "calls"
        return done, calls.read_text() if calls.exists() else ""

    def test_without_python_uv_installs_and_the_way_to_start_is_shown(self):
        self.fake("uv", FAKE_UV)
        done, calls = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("tool install --quiet --force --managed-python timelog-extract", calls)
        # The new command is not on this shell's PATH yet, so the full path is given.
        # It is quoted, so it can be copied as it is.
        line = next(x for x in done.stdout.splitlines() if "Start Gittan now:" in x)
        self.assertNotIn("..", line)
        command = shlex.split(line.split("now:", 1)[1])
        self.assertEqual(command, [f"{self.home}/.local/bin/gittan", "serve"])

    def test_too_old_python_uses_uv_and_not_pipx(self):
        self.fake("python3", "#!/bin/sh\necho 3.9\n")
        self.fake("pipx", '#!/bin/sh\necho "pipx $*" >> "$HOME/calls"\n')
        self.fake("uv", FAKE_UV)
        done, calls = self.run_script("--version", "0.7.0")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("--managed-python timelog-extract==0.7.0", calls)
        self.assertNotIn("pipx", calls)

    def test_pipx_is_still_first_when_python_is_new_enough(self):
        self.fake("python3", "#!/bin/sh\necho 3.13\n")
        self.fake("pipx", '#!/bin/sh\necho "pipx $*" >> "$HOME/calls"\n')
        self.fake("uv", FAKE_UV)
        _, calls = self.run_script()
        self.assertIn("pipx install --force timelog-extract", calls)
        self.assertNotIn("uv tool install", calls)

    def test_no_uv_and_no_python_says_what_to_do(self):
        self.fake("curl", "#!/bin/sh\nexit 7\n")
        done, _ = self.run_script()
        self.assertEqual(done.returncode, 1)
        self.assertIn("Could not download uv", done.stderr)
        self.assertIn("python.org", done.stderr)

    def test_dry_run_changes_nothing(self):
        done, _ = self.run_script("--dry-run")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(os.listdir(self.home), [])

    def test_apples_python_stand_in_is_left_alone(self):
        text = SCRIPT.read_text()
        start = text.index("python_is_stand_in() {")
        function = text[start:text.index("\n}\n", start) + 3]
        mac = 'uname() { echo Darwin; }\ncommand() { echo /usr/bin/python3; }\n'
        for tools_installed, expected in ((1, 0), (0, 1)):
            code = f"{mac}xcode-select() {{ return {tools_installed}; }}\n{function}python_is_stand_in"
            self.assertEqual(subprocess.run(["bash", "-c", code]).returncode, expected)


if __name__ == "__main__":
    unittest.main()
