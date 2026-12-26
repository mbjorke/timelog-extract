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

When a built web view is there but the clone has moved on (a pull, a merge),
``gittan serve`` rebuilds it in the background and keeps serving the old one
until the new one is in place. ``~/.gittan/hive/.gittan-build.json`` says
which commit the build came from; a build without it (a manual
``npm run hive:install`` from an older clone, a downloaded release) is rebuilt
once when a clone is found.

With no clone (a pilot user), it downloads the prebuilt release instead and
checks its sha256 (``core/hive_release.py``). A downloaded web view that is too
old for this engine (``MIN_HIVE_VERSION``) is replaced the same way, so
upgrading Gittan alone never leaves a page that cannot talk to it. With a clone, nothing is
downloaded by Gittan itself; npm installs the clone's own dependencies, as
``npm install`` would by hand. Neither holds personal data.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Optional

from core.git_tool import git_command

REPO_NAMES = ("gittan-hive", "briox-buddy")
CODE_FOLDERS = (
    "Workspace/Project", "Workspace/Projects", "Workspace", "Projects", "projects", "Project",
    "code", "Code", "src", "dev", "Developer", "git", "repos", "GitHub", "Documents/GitHub", "",
)
SETTINGS_NAME = "serve.json"
LOCK_NAME = ".hive-install.lock"
STAMP_NAME = ".gittan-build.json"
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
    settings["hive_source"] = str(source.expanduser().resolve())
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


def clone_head(source: Path) -> Optional[str]:
    """The commit the clone has checked out, or None (no git, not a repository)."""
    try:
        out = subprocess.run([git_command(), "-C", str(source), "rev-parse", "HEAD"],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    sha = out.stdout.strip()
    return sha if out.returncode == 0 and len(sha) >= 7 else None


def built_from(ui_dir: Path) -> Optional[str]:
    """The commit the installed web view was built from, when Gittan built it."""
    try:
        data = json.loads((ui_dir / STAMP_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    commit = data.get("commit") if isinstance(data, dict) else None
    return commit if isinstance(commit, str) and commit else None


def _write_stamp(ui_dir: Path, commit: str) -> None:
    try:
        (ui_dir / STAMP_NAME).write_text(json.dumps({"commit": commit}) + "\n", encoding="utf-8")
    except OSError:
        pass  # only costs one extra rebuild at the next start


def stale_build(ui_dir: Path, source: Path, head: Callable[[Path], Optional[str]] = clone_head) -> Optional[str]:
    """The clone's commit when the installed web view came from another (or an unknown) commit; else None."""
    if not (ui_dir / "index.html").is_file():
        return None
    commit = head(source)
    if not commit:
        return None
    return None if built_from(ui_dir) == commit else commit


Runner = Callable[[list[str], Path, dict], tuple[bool, str]]


class _InstallLock:
    """A lock file shared by every ``gittan serve`` on this machine.

    A restarted server must not start a second build in the same clone while
    the first one's npm is still running. The lock's descriptor is handed to
    npm too, so it stays held for as long as any of the build runs, even if
    the server that started it is gone.
    """

    def __init__(self, gittan_home: Path):
        self.path = gittan_home / LOCK_NAME
        self.fd: Optional[int] = None

    def acquire(self, timeout: float) -> bool:
        try:
            import fcntl
        except ImportError:  # Windows: no shared lock, one server at a time is the norm there
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.fd = fd
                return True
            except OSError:
                if time.monotonic() >= deadline:
                    os.close(fd)
                    return False
                time.sleep(0.5)

    def release(self) -> None:
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


@contextmanager
def install_lock(gittan_home: Path, timeout: float = INSTALL_TIMEOUT):
    """Hold the machine-wide web view install lock (build or download), or raise TimeoutError."""
    lock = _InstallLock(gittan_home)
    if not lock.acquire(timeout):
        raise TimeoutError("Another install of the web view is still running.")
    try:
        yield
    finally:
        lock.release()


class HiveInstaller:
    """One background install at a time; its state feeds the status page."""

    def __init__(self, runner: Optional[Runner] = None):
        self.runner = runner or self._run
        self.state = "idle"  # idle | installing | done | failed
        self.kind = "build"  # build (from a clone) | download (a release)
        self.source: Optional[Path | str] = None
        self.detail = ""
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._proc: Optional[subprocess.Popen] = None
        self._pass_fds: tuple[int, ...] = ()
        self._stopping = False

    def start(self, source: Path, gittan_home: Path, npm: str, commit: Optional[str] = None) -> bool:
        """Build from ``source``; ``commit`` (the clone's HEAD) is recorded so a later pull triggers a rebuild."""
        with self._lock:
            if self.state == "installing":
                return False
            self.state, self.kind, self.source, self.detail = "installing", "build", source, ""
        self._thread = threading.Thread(target=self._install, args=(source, gittan_home, npm, commit), daemon=True)
        self._thread.start()
        return True

    def start_download(self, ui_dir: Path, location: str, fetcher=None) -> bool:
        """Download the prebuilt release in the background (no clone, no npm)."""
        with self._lock:
            if self.state == "installing":
                return False
            self.state, self.kind, self.source, self.detail = "installing", "download", location, ""
        self._thread = threading.Thread(target=self._download, args=(ui_dir, location, fetcher), daemon=True)
        self._thread.start()
        return True

    def _download(self, ui_dir: Path, location: str, fetcher) -> None:
        from core.hive_release import HiveReleaseError, fetch, install_release, too_old

        lock = _InstallLock(ui_dir.parent)
        try:
            got = lock.acquire(INSTALL_TIMEOUT)
        except OSError as exc:
            self._finish("failed", f"Could not prepare {ui_dir.parent} for the web view: {exc}")
            return
        if not got:
            self._finish("failed", "Another install of the web view is still running. Restart gittan serve in a moment.")
            return
        try:
            if (ui_dir / "index.html").is_file() and not too_old(ui_dir):
                self._finish("done")
                return
            manifest = install_release(ui_dir, location=location, fetcher=fetcher or fetch, compatible_only=True)
            self._finish("done", f"version {manifest.version}")
        except HiveReleaseError as exc:
            self._finish("failed", str(exc))
            if (ui_dir / "index.html").is_file():
                # The old page is still served, so the status page never shows the reason.
                print(f"The web view was not updated: {exc}", file=sys.stderr, flush=True)
        finally:
            lock.release()

    def wait(self, timeout: Optional[float] = None) -> None:
        if self._thread:
            self._thread.join(timeout)

    def stop(self) -> None:
        """Stop a build in progress, npm and everything it started (called when serve exits)."""
        with self._lock:
            self._stopping = True
            proc = self._proc
        if proc is None or proc.poll() is not None:
            return
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except (AttributeError, OSError):
            proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (AttributeError, OSError):
                proc.kill()

    def _run(self, cmd: list[str], cwd: Path, env: dict) -> tuple[bool, str]:
        with self._lock:
            if self._stopping:
                return False, "gittan serve stopped"
            try:
                # Own process group, so stop() reaches vite and whatever else npm starts.
                proc = subprocess.Popen(cmd, cwd=str(cwd), env=env, stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT, text=True, pass_fds=self._pass_fds,
                                        start_new_session=os.name == "posix")
            except OSError as exc:
                return False, str(exc)
            self._proc = proc
        try:
            output, _ = proc.communicate(timeout=INSTALL_TIMEOUT)
        except subprocess.TimeoutExpired:
            self.stop()
            return False, f"took longer than {INSTALL_TIMEOUT // 60} minutes"
        finally:
            with self._lock:
                self._proc = None
        return proc.returncode == 0, output or ""

    def _install(self, source: Path, gittan_home: Path, npm: str, commit: Optional[str] = None) -> None:
        lock = _InstallLock(gittan_home)
        # An earlier gittan serve may still be finishing its build: wait for it instead of starting a second one.
        try:
            got = lock.acquire(INSTALL_TIMEOUT)
        except OSError as exc:
            self._finish("failed", f"Could not prepare {gittan_home} for the web view: {exc}")
            return
        if not got:
            self._finish("failed", "Another build of the web view is still running. Restart gittan serve in a moment.")
            return
        try:
            self._pass_fds = (lock.fd,) if lock.fd is not None else ()
            ui_dir = gittan_home / "hive"
            if (ui_dir / "index.html").is_file() and (commit is None or built_from(ui_dir) == commit):
                self._finish("done")  # the earlier build finished it while we waited
                return
            env = {**os.environ, "GITTAN_HOME": str(gittan_home)}
            # npm install is quick when nothing changed, and a pulled clone may need new packages.
            steps = [[npm, "install", "--no-audit", "--no-fund"], [npm, "run", "hive:install"]]
            for cmd in steps:
                ok, output = self.runner(cmd, source, env)
                if not ok:
                    self._finish("failed", f"{' '.join(cmd[1:])} failed:\n" + output[-1500:])
                    return
            if commit:
                _write_stamp(ui_dir, commit)
            self._finish("done")
        finally:
            self._pass_fds = ()
            lock.release()

    def _finish(self, state: str, detail: str = "") -> None:
        with self._lock:
            self.state, self.detail = state, detail


INSTALLER = HiveInstaller()


def auto_install(ui_dir: Path, *, explicit_source: Optional[Path] = None,
                 installer: HiveInstaller = INSTALLER, npm: Optional[str] = None) -> str:
    """Start installing the web view into ``ui_dir`` when it is missing. Returns a line for the terminal."""
    gittan_home = ui_dir.parent
    source = explicit_source if explicit_source and is_hive_source(explicit_source) else find_hive_source(gittan_home)
    if source is None:
        from core.hive_release import HiveReleaseError, downloads_allowed, manifest_location

        if not downloads_allowed():
            return ("The web view is not installed. Run gittan hive-install, or start with "
                    "gittan serve --hive-src <your gittan-hive clone>.")
        try:
            location = manifest_location(gittan_home)
        except HiveReleaseError as exc:
            return f"The web view is not installed: {exc}"
        installer.start_download(ui_dir, location)
        return "Downloading the Gittan web view (first run, a few seconds). The page shows it when ready."
    if explicit_source:
        remember_hive_source(source, gittan_home)
    npm = shutil.which("npm") if npm is None else npm
    if not npm:
        return f"Found the web view source in {source}, but npm is not installed. Install Node.js, then restart gittan serve."
    installer.start(source, gittan_home, npm, commit=clone_head(source))
    return f"Installing the web view from {source} (first run, a minute or two). The page shows it when ready."


def refresh_if_stale(ui_dir: Path, *, explicit_source: Optional[Path] = None,
                     installer: HiveInstaller = INSTALLER, npm: Optional[str] = None,
                     head: Callable[[Path], Optional[str]] = clone_head) -> Optional[str]:
    """Rebuild an installed web view in the background when the clone has a newer commit.

    Without a clone, download the newest release when the installed one is too old
    for this engine. The old build keeps being served until the new one replaces it. Returns a
    line for the terminal, or None when nothing needs doing.
    """
    gittan_home = ui_dir.parent
    source = explicit_source if explicit_source and is_hive_source(explicit_source) else find_hive_source(gittan_home)
    if source is None:
        return _replace_too_old(ui_dir, installer)
    commit = stale_build(ui_dir, source, head)
    if commit is None:
        return None
    if explicit_source:
        remember_hive_source(source, gittan_home)
    npm = shutil.which("npm") if npm is None else npm
    if not npm:
        return f"Your clone {source} has changes the web view lacks, but npm is not installed to rebuild it."
    installer.start(source, gittan_home, npm, commit=commit)
    return f"Updating the web view from {source} ({commit[:7]}) in the background; the current one stays up meanwhile."


def _replace_too_old(ui_dir: Path, installer: HiveInstaller) -> Optional[str]:
    from core.hive_release import HiveReleaseError, downloads_allowed, manifest_location, too_old

    old = too_old(ui_dir)
    if old is None:
        return None
    by_hand = "Run gittan hive-install, then restart gittan serve."
    if not downloads_allowed():
        return f"The installed web view ({old}) is too old for this Gittan. {by_hand}"
    try:
        location = manifest_location(ui_dir.parent)
    except HiveReleaseError as exc:
        return f"The installed web view ({old}) is too old for this Gittan, and no newer one was found: {exc}"
    installer.start_download(ui_dir, location)
    return (f"Updating the web view ({old} is too old for this Gittan), a few seconds. "
            "Reload the page if it was already open. "
            f"If it still does not load your hours: {by_hand[0].lower()}{by_hand[1:]}")
