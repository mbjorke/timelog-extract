"""SQLite helpers for WAL-safe database copies."""

from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


def backup_sqlite_db(source_path: Path, dest_path: str) -> None:
    """Copy a SQLite database including uncheckpointed WAL frames."""
    uri = f"file:{source_path}?mode=ro"
    with sqlite3.connect(uri, uri=True) as src:
        with sqlite3.connect(dest_path) as dest:
            src.backup(dest)


@contextmanager
def temp_sqlite_copy(source_path: Path) -> Iterator[str]:
    """Copy a SQLite file to a temp path, yield that path, and always remove it.

    Browsers keep their history DB open and locked while running; reading a
    file copy sidesteps the lock. Collectors and ``gittan doctor`` share this
    so doctor reports exactly what a collection run would see.
    """
    fd, tmp_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        shutil.copy2(source_path, tmp_path)
        yield tmp_path
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


def sqlite_db_check_detail(path: Path, base: str = "DB query successful") -> str:
    """Return doctor-style DB check detail, noting WAL journal mode when present.

    Reads the file header (bytes 18-19 are 2 in WAL mode) instead of opening a
    connection, so a DB the owning app holds locked never stalls doctor.
    """
    try:
        with open(path, "rb") as fh:
            header = fh.read(20)
    except OSError:
        return base
    if len(header) == 20 and header.startswith(b"SQLite format 3\x00") and header[18] == 2 and header[19] == 2:
        return f"{base} (WAL mode)"
    return base
