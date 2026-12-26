"""Which ``git`` to run, without ever starting an installer.

On a Mac without Apple's developer tools, ``/usr/bin/git`` exists but only opens
a dialog that offers to install them. Gittan reads git when it is there and does
without it when it is not, so that dialog must never come from us.
"""

from __future__ import annotations

import shutil
import subprocess
import sys

_APPLE_STUB = "/usr/bin/git"
_found = False


def git_available() -> bool:
    """True once git is there. "No" is not remembered: git can be installed while serve runs."""
    global _found
    _found = _found or _look_for_git()
    return _found


def _look_for_git() -> bool:
    found = shutil.which("git")
    if found is None:
        return False
    if sys.platform != "darwin" or found != _APPLE_STUB:
        return True
    try:
        # Prints where the tools are, or fails. Unlike git itself it opens nothing.
        done = subprocess.run(["/usr/bin/xcode-select", "-p"], capture_output=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def git_command() -> str:
    """``"git"``, or FileNotFoundError (an OSError) when there is none to run."""
    if not git_available():
        raise FileNotFoundError("git is not installed")
    return "git"
