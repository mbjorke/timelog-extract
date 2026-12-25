"""Connect ``gittan mcp`` to the AI apps on this computer.

An app started from the Dock does not see the terminal's PATH, so a bare
``gittan`` in its settings fails without saying why. Writing the absolute path,
in the right file, without losing the other servers in it, is the whole job here.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from core.config import ENV_GITTAN_HOME, ENV_PROJECTS_CONFIG

SERVER_NAME = "gittan"
CLAUDE_CODE = "claude-code"

# Which sources are read can depend on the shell's variables; an app started from the Dock has none of them.
PLAIN_SETTINGS = ("GITHUB_USER", "GITHUB_LOGIN", "GITHUB_API_BASE_URL")
SECRET_SETTINGS = ("GITHUB_TOKEN", "TOGGL_API_TOKEN")


class McpSetupError(Exception):
    """Nothing was changed; the message says why."""


@dataclass(frozen=True)
class App:
    key: str
    label: str
    config: Path


def json_apps(home: Path, *, platform: str = sys.platform, env: Mapping[str, str] = os.environ) -> Dict[str, App]:
    """Apps that keep their MCP servers in a JSON file."""
    if platform == "darwin":
        claude = home / "Library" / "Application Support" / "Claude"
    elif platform == "win32":
        claude = Path(env.get("APPDATA") or home / "AppData" / "Roaming") / "Claude"
    else:
        claude = home / ".config" / "Claude"
    apps = (
        App("claude-desktop", "Claude Desktop", claude / "claude_desktop_config.json"),
        App("cursor", "Cursor", home / ".cursor" / "mcp.json"),
    )
    return {app.key: app for app in apps}


def secrets_not_copied(env: Mapping[str, str] = os.environ) -> List[str]:
    """Keys set in this shell that the app will not see, since its settings file is no place for them."""
    return [name for name in SECRET_SETTINGS if env.get(name, "").strip()]


def _importable_anywhere() -> bool:
    """Whether this Python finds Gittan from another folder too, as an app would start it."""
    root = Path(sys.executable).anchor or os.sep
    done = subprocess.run(
        [sys.executable, "-c", "import timelog_extract"], cwd=root, capture_output=True, timeout=60, check=False
    )
    return done.returncode == 0


def server_entry(argv0: str, *, env: Mapping[str, str] = os.environ) -> Dict[str, Any]:
    """How an app starts this Gittan, whatever its PATH or working directory."""
    found = shutil.which(argv0) if Path(argv0).stem.lower() in ("gittan", "timelog-extract") else None
    found = found or shutil.which("gittan")
    if found:
        # Not resolved: a Homebrew link outlives the versioned folder it points to.
        entry: Dict[str, Any] = {"command": os.path.abspath(found), "args": ["mcp"]}
    else:
        if not _importable_anywhere():
            raise McpSetupError(
                "Gittan is not installed, so an app could not start it. Install it first "
                "(from a source checkout: `python -m pip install -e .`)."
            )
        entry = {"command": sys.executable, "args": ["-m", "timelog_extract", "mcp"]}
    # A relative path means this folder here, but some other folder once the app starts Gittan.
    keep = {
        name: os.path.abspath(os.path.expanduser(env[name].strip()))
        for name in (ENV_GITTAN_HOME, ENV_PROJECTS_CONFIG, "COPILOT_HOME")
        if env.get(name, "").strip()
    }
    keep.update({name: env[name].strip() for name in PLAIN_SETTINGS if env.get(name, "").strip()})
    if keep:
        entry["env"] = keep
    return entry


def _read(path: Path) -> Dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as exc:
        raise McpSetupError(f"{path} could not be read: {exc}") from None
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise McpSetupError(f"{path} is not valid JSON ({exc}). Fix it first; Gittan left it as it is.") from None
    if not isinstance(data, dict) or not isinstance(data.get("mcpServers", {}), dict):
        raise McpSetupError(f"{path} does not look like an MCP settings file. Gittan left it as it is.")
    return data


def write_json_app(app: App, entry: Optional[Dict[str, Any]]) -> bool:
    """Add, update or (``entry=None``) remove Gittan in one app. False when nothing had to change.

    Every other setting is kept, and the file as it was is saved next to it.
    """
    if not app.config.parent.is_dir():
        raise McpSetupError(f"{app.label} does not seem to be installed ({app.config.parent} is missing).")
    data = _read(app.config)
    servers = dict(data.get("mcpServers", {}))
    if servers.get(SERVER_NAME) == entry:
        return False
    if entry is None:
        del servers[SERVER_NAME]
    else:
        servers[SERVER_NAME] = entry
    data["mcpServers"] = servers
    target = Path(os.path.realpath(app.config))  # settings kept in a dotfiles repo are links
    mode = 0o600
    if target.exists():
        mode = target.stat().st_mode & 0o777
        shutil.copy2(target, target.with_name(target.name + ".before-gittan"))
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".gittan-mcp-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        os.chmod(tmp, mode)
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return True


def claude_code_command(entry: Dict[str, Any]) -> List[str]:
    """Claude Code keeps its own settings, so its own command changes them."""
    env = [part for name, value in entry.get("env", {}).items() for part in ("--env", f"{name}={value}")]
    return ["claude", "mcp", "add", *env, "--scope", "user", SERVER_NAME, "--", entry["command"], *entry["args"]]


def run_claude(command: List[str]) -> None:
    program = shutil.which(command[0])
    if program is None:
        raise McpSetupError("Claude Code's `claude` command was not found.")
    try:
        done = subprocess.run([program, *command[1:]], capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise McpSetupError(f"claude did not answer: {exc}") from None
    if done.returncode != 0:
        raise McpSetupError((done.stderr or done.stdout).strip() or "claude refused the change")
