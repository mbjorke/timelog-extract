"""The secret that lets a page talk to ``gittan serve``.

``gittan serve`` listens on loopback, and every program on the machine can
reach loopback, including programs of *other* user accounts. Origin and Host
checks only tell browser pages apart; a script can send any header. So every
data route also needs this token, which only the person who runs serve can read:

* it lives in ``~/.gittan/serve-token`` (mode 0600, created on first start) and
  stays the same across restarts, so an open or bookmarked hive keeps working;
* ``gittan serve`` opens the web view as ``http://127.0.0.1:<port>/#gittan-token=…``;
  the fragment never reaches a server, and hive moves it to localStorage;
* pages send it as the ``X-Gittan-Token`` header; ``health`` and the web view's
  own files stay open so hive can tell "serve is running, token missing".
"""

from __future__ import annotations

import hmac
import os
import secrets
from pathlib import Path
from typing import Optional

TOKEN_FILE = "serve-token"
TOKEN_HEADER = "X-Gittan-Token"
URL_FRAGMENT_KEY = "gittan-token"


def token_path(data_dir: Path) -> Path:
    return data_dir / TOKEN_FILE


def load_or_create_token(data_dir: Path) -> str:
    """The token in ``<data_dir>/serve-token``; a new one if missing or unusable."""
    path = token_path(data_dir)
    try:
        if not path.is_symlink() and path.is_file():
            st = path.stat()
            if (st.st_mode & 0o077) == 0 and (not hasattr(os, "getuid") or st.st_uid == os.getuid()):
                value = path.read_text(encoding="utf-8").strip()
                if 32 <= len(value) <= 128 and value.isascii():
                    return value
    except OSError:
        pass
    value = secrets.token_urlsafe(32)
    data_dir.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{TOKEN_FILE}.{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, value.encode("ascii"))
    finally:
        os.close(fd)
    os.replace(tmp, path)
    return value


def token_ok(expected: Optional[str], given: Optional[str]) -> bool:
    """True when no token is required, or the given one matches (constant time)."""
    if not expected:
        return True
    if not given:
        return False
    return hmac.compare_digest(expected.encode("utf-8"), given.strip().encode("utf-8"))


def url_with_token(url: str, token: Optional[str]) -> str:
    return f"{url}/#{URL_FRAGMENT_KEY}={token}" if token else url
