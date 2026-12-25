"""Messages the person sent in the Grok Bot app, kept in ``~/.gittan/grok-bot/history.json``.

The app keeps only the newest 200 messages of each bot on this computer, as
plain JSON files, so each report saves the times it finds before they roll away.

Kept per message: when it was sent and which GitHub repositories it links to.
What it says is never kept, and nothing is written to the app's own files.
"""

from __future__ import annotations

import base64
import json
import re
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Tuple

from core.integration_keys import StoreError, read_private_json, write_private_json
from core.sources import GROK_BOT_SOURCE

APP_STORE = Path("Library") / "Application Support" / "Grok Bot" / "sand-client-persistence"
STORE_DISPLAY = "~/.gittan/grok-bot/history.json"
_BOT_IN_KEY = re.compile(r"\.transcript\.replicas\.([^.]+)$")
_REPO_LINK = re.compile(r"github\.com/([A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+)")

#: First parts of a GitHub address that are not an owner of repositories.
_GITHUB_PAGES = frozenset(
    "about account apps codespaces collections customer-stories enterprise explore features issues login "
    "marketplace new notifications organizations orgs pricing pulls search security sessions settings "
    "signup site sponsors stars topics trending users".split()
)


def history_path(data_dir: Path) -> Path:
    return Path(data_dir) / "grok-bot" / "history.json"


def grok_bot_enabled(home: Path, data_dir: Path) -> Tuple[bool, Optional[str]]:
    if (home / APP_STORE).is_dir() or history_path(data_dir).is_file():
        return True, None
    return False, "Not installed"


def _is_page(link: str) -> bool:
    """A page of GitHub itself, such as github.com/settings/tokens."""
    return link.split("/", 1)[0].lower() in _GITHUB_PAGES


def _key_of(path: Path) -> str:
    """The app names each file after its key, in base32."""
    name = path.stem.upper()
    try:
        return base64.b32decode(name + "=" * (-len(name) % 8)).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return ""


def _from_person(entry: Dict[str, Any]) -> bool:
    # Agents write to a bot with the same role. Only these two say that they did.
    return (
        entry.get("kind") == "message"
        and entry.get("role") == "user"
        and not entry.get("fromAgent")
        and not entry.get("cloudAgentWake")
    )


def _names(value: Any) -> Iterator[Tuple[str, str]]:
    """``(id, name)`` of every bot anywhere in the app's list of bots."""
    if isinstance(value, dict):
        if isinstance(value.get("id"), str) and isinstance(value.get("name"), str):
            yield value["id"], value["name"]
        value = list(value.values())
    if isinstance(value, list):
        for item in value:
            yield from _names(item)


def read_app(home: Path) -> Dict[str, Dict[str, Any]]:
    """Bot id → its name and the person's messages, as the app has them now."""
    bots: Dict[str, Dict[str, Any]] = {}
    names: Dict[str, str] = {}
    for path in sorted((home / APP_STORE).glob("*.blob")):
        key = _key_of(path)
        match = _BOT_IN_KEY.search(key)
        if match is None and ".roster." not in key:
            continue
        try:
            value = json.loads(path.read_text(encoding="utf-8")).get("value")
        except (OSError, ValueError, AttributeError):
            continue  # being written just now; the next report reads it
        if match is None:
            names.update(_names(value))
            continue
        entries = value.get("entries") if isinstance(value, dict) else None
        messages = bots.setdefault(match.group(1), {"messages": {}})["messages"]
        for entry in entries if isinstance(entries, list) else []:
            if not isinstance(entry, dict) or not _from_person(entry):
                continue
            sent, message_id = entry.get("timestampMs"), entry.get("id")
            if not isinstance(sent, (int, float)) or not message_id:
                continue
            links = _REPO_LINK.findall(str(entry.get("content") or ""))
            repos = list(dict.fromkeys(link.rstrip(".").removesuffix(".git") for link in links if not _is_page(link)))
            messages[str(message_id)] = {"at": int(sent), **({"repos": repos} if repos else {})}
    for bot_id, bot in bots.items():
        if name := " ".join(names.get(bot_id, "").split())[:80]:
            bot["name"] = name
    return bots


def load_history(data_dir: Path) -> Tuple[Dict[str, Dict[str, Any]], Optional[str]]:
    """What was kept, and why it could not be read if so."""
    data, warning = read_private_json(history_path(data_dir), STORE_DISPLAY)
    bots = data.get("bots")
    kept = {
        bot_id: bot
        for bot_id, bot in (bots if isinstance(bots, dict) else {}).items()
        if isinstance(bot, dict) and isinstance(bot.get("messages"), dict)
    }
    return kept, warning


@contextmanager
def _history_lock(data_dir: Path) -> Iterator[bool]:
    """One report at a time adds to the history, also across processes.

    Answers False when the lock cannot be had: then nothing may be saved.
    """
    folder = history_path(data_dir).parent
    try:
        folder.mkdir(parents=True, exist_ok=True)
        fh = open(folder / ".lock", "a", encoding="utf-8")
    except OSError:
        yield False
        return
    with fh:
        try:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)  # released when the file closes
        except ImportError:
            pass  # the app is on a Mac, where the module exists
        except OSError:
            yield False
            return
        yield True


def save_new(home: Path, data_dir: Path) -> Tuple[Dict[str, Dict[str, Any]], str, bool]:
    """Add what the app has now to what was kept before.

    Answers all of it, a note, and whether what was kept could be read.

    A file that could not be read is left as it is: writing over it would lose the
    messages that the app has dropped since.
    """
    with _history_lock(data_dir) as can_save:
        return _merge(home, data_dir, can_save)


def _merge(home: Path, data_dir: Path, can_save: bool) -> Tuple[Dict[str, Dict[str, Any]], str, bool]:
    kept, warning = load_history(data_dir)
    changed = False
    for bot_id, bot in read_app(home).items():
        old = kept.get(bot_id, {"messages": {}})
        new = {**old, **bot, "messages": {**old["messages"], **bot["messages"]}}
        if new != old and new["messages"]:
            kept[bot_id], changed = new, True
    if warning:
        return kept, f"{warning}. Only the messages still in the Grok Bot app are counted.", False
    if changed:
        try:
            if not can_save:
                raise PermissionError
            write_private_json(history_path(data_dir), {"bots": kept}, STORE_DISPLAY)
        except (OSError, StoreError):
            return kept, f"{STORE_DISPLAY} could not be saved. New messages are lost when the Grok Bot app drops them.", True
    return kept, "", True


def _day_project(messages: Iterable[Dict[str, Any]], classify: Callable[[str], str]) -> str:
    """One bot helps with many projects, so a day has one only when all its links lead to it."""
    # The whole address, so that a project bound to it by URL is found too.
    projects = {classify(f"https://github.com/{repo}") for message in messages for repo in message.get("repos") or []}
    return projects.pop() if len(projects) == 1 else classify("")


def collect_grok_bot(
    profiles: List[Dict[str, Any]],
    dt_from: datetime,
    dt_to: datetime,
    home: Path,
    data_dir: Path,
    classify_project: Callable[..., str],
    make_event: Callable[..., Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], str]:
    """(events, note). The note says why older messages are missing."""
    results: List[Dict[str, Any]] = []
    bots, note, complete = save_new(home, data_dir)
    for bot_id, bot in bots.items():
        name = str(bot.get("name") or "").strip() or "Grok Bot"
        days: Dict[str, List[Tuple[datetime, Dict[str, Any]]]] = {}
        for message in bot["messages"].values():
            if not isinstance(message, dict) or not isinstance(message.get("at"), int):
                continue
            sent = datetime.fromtimestamp(message["at"] / 1000, tz=timezone.utc)
            days.setdefault(sent.astimezone().date().isoformat(), []).append((sent, message))
        for day, sent_messages in days.items():
            # A link that is missing could have led to another project, so a guess waits.
            known = (message for _sent, message in sent_messages) if complete else ()
            project = _day_project(known, lambda text: classify_project(text, profiles))
            # Sorted by hand per bot and day, since the next day can be about another customer.
            anchors = {"session": f"grok-bot:{bot_id}:{day}", "label": f"{name} {day}"}
            for sent, _message in sent_messages:
                if dt_from <= sent <= dt_to:
                    results.append(make_event(GROK_BOT_SOURCE, sent, name, project, dict(anchors)))
    results.sort(key=lambda event: event["timestamp"])
    return results, note


def grok_bot_events(
    profiles: List[Dict[str, Any]], dt_from: datetime, dt_to: datetime, *, home: Optional[Path] = None
) -> Tuple[List[Dict[str, Any]], str]:
    """(events, note) for the list of sessions without a project."""
    from core.config import gittan_data_dir
    from core.session_capture import _classify, _make_event

    user_home = Path(home or Path.home())
    data_dir = gittan_data_dir(None if user_home == Path.home() else user_home)
    events, note = collect_grok_bot(list(profiles), dt_from, dt_to, user_home, data_dir, _classify, _make_event)
    # Nobody should choose for a day of which only a part can be read.
    return ([] if load_history(data_dir)[1] else events), note
