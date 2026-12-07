"""Install the Gittan web view (gittan-hive) for `gittan serve` without a manual step.

When ``~/.gittan/hive`` has no built web view, ``gittan serve`` looks for the
person's own gittan-hive clone (a folder whose ``package.json`` has a
``hive:install`` script), builds it there with npm in the background, and the
page appears at http://127.0.0.1:8787 as soon as it is ready. The status page
says what is happening meanwhile and reloads itself.

Where to look, first match wins:
1. ``--hive-src DIR`` (remembered in ``~/.gittan/serve.json``),
2. ``GITTAN_HIVE_SRC``,
3. ``hive_source`` in ``~/.gittan/serve.json``,
4. ``gittan-hive`` or ``briox-buddy`` under the usual code folders in ``~``.

Nothing is downloaded by Gittan itself; npm installs the clone's own
dependencies, as ``npm install`` would by hand. The build holds no personal data.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Callable, Optional

REPO_NAMES = ("gittan-hive", "briox-buddy")
CODE_FOLDERS = (
    "Workspace/Project", "Workspace/Projects", "Workspace", "Projects", "projects", "Project",
    "code", "Code", "src", "dev", "Developer", "git", "repos", "GitHub", "Documents/GitHub", "",
)
SETTINGS_NAME = "serve.json"
INSTALL_TIMEOUT = 15 * 60


def is_hive_source(path: Path) -> bool:
    try:
        data = json.loads((path / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    scripts = data.get("scripts") if isinstance(data, dict) else None
    return isinstance(scripts, dict) and "hive:install" in scripts


def _settings_path(gittan_home: Path) -> Path:
    return gittan_home / SETTINGS_NAME


def _read_settings(gittan_home: Path) -> dict:
    try:
        data = json.loads(_settings_path(gittan_home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def remember_hive_source(source: Path, gittan_home: Path) -> None:
    settings = _read_settings(gittan_home)
    settings["hive_source"] = str(source)
    gittan_home.mkdir(parents=True, exist_ok=True)
    _settings_path(gittan_home).write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")


def find_hive_source(gittan_home: Path, home: Optional[Path] = None, env: Optional[dict] = None) -> Optional[Path]:
    env = os.environ if env is None else env
    home = home or Path.home()
    explicit = [env.get("GITTAN_HIVE_SRC"), _read_settings(gittan_home).get("hive_source")]
    for raw in explicit:
        if isinstance(raw, str) and raw.strip():
            path = Path(raw).expanduser()
            if is_hive_source(path):
                return path
    for folder in CODE_FOLDERS:
        for name in REPO_NAMES:
            path = home / folder / name if folder else home / name
            if is_hive_source(path):
                return path
    return None


Runner = Callable[[list[str], Path, dict], tuple[bool, str]]


def _run(cmd: list[str], cwd: Path, env: dict) -> tuple[bool, str]:
    try:
        done = subprocess.run(cmd, cwd=str(cwd), env=env, capture_output=True, text=True,
                              timeout=INSTALL_TIMEOUT, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    return done.returncode == 0, f"{done.stdout}\n{done.stderr}".strip()


class HiveInstaller:
    """One background install at a time; its state feeds the status page."""

    def __init__(self, runner: Runner = _run):
        self.runner = runner
        self.state = "idle"  # idle | installing | done | failed
        self.source: Optional[Path] = None
        self.detail = ""
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None

    def start(self, source: Path, gittan_home: Path, npm: str) -> bool:
        with self._lock:
            if self.state == "installing":
                return False
            self.state, self.source, self.detail = "installing", source, ""
        self._thread = threading.Thread(target=self._install, args=(source, gittan_home, npm), daemon=True)
        self._thread.start()
        return True

    def wait(self, timeout: Optional[float] = None) -> None:
        if self._thread:
            self._thread.join(timeout)

    def _install(self, source: Path, gittan_home: Path, npm: str) -> None:
        env = {**os.environ, "GITTAN_HOME": str(gittan_home)}
        # npm install is quick when nothing changed, and a pulled clone may need new packages.
        steps = [[npm, "install", "--no-audit", "--no-fund"], [npm, "run", "hive:install"]]
        for cmd in steps:
            ok, output = self.runner(cmd, source, env)
            if not ok:
                with self._lock:
                    self.state = "failed"
                    self.detail = f"{' '.join(cmd[1:])} failed:\n" + output[-1500:]
                return
        with self._lock:
            self.state = "done"


INSTALLER = HiveInstaller()


def auto_install(ui_dir: Path, *, explicit_source: Optional[Path] = None,
                 installer: HiveInstaller = INSTALLER, npm: Optional[str] = None) -> str:
    """Start installing the web view into ``ui_dir`` when it is missing. Returns a line for the terminal."""
    gittan_home = ui_dir.parent
    source = explicit_source if explicit_source and is_hive_source(explicit_source) else find_hive_source(gittan_home)
    if source is None:
        return ("The web view is not installed. Clone gittan-hive (briox-buddy) into ~/Workspace/Project, "
                "or start with gittan serve --hive-src <folder>.")
    if explicit_source:
        remember_hive_source(source, gittan_home)
    npm = shutil.which("npm") if npm is None else npm
    if not npm:
        return f"Found the web view source in {source}, but npm is not installed. Install Node.js, then restart gittan serve."
    installer.start(source, gittan_home, npm)
    return f"Installing the web view from {source} (first run, a minute or two). The page shows it when ready."
