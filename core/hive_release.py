"""Download a prebuilt Gittan web view (gittan-hive) into ``~/.gittan/hive``.

A pilot user has no gittan-hive clone, Node or npm. ``gittan serve`` (and
``gittan hive-install``) fetch a release instead:

1. the manifest ``gittan-hive.json`` (version, file name, sha256, size),
2. the ``.tar.gz`` it names, from the same place,
3. check size and sha256, unpack plain files only, and swap the folder in
   (the old copy is replaced only after the new one unpacked).

The web view is a separate program from this GPL engine: it is not part of
the Python package, it only talks to ``gittan serve`` over HTTP on
127.0.0.1. Nothing about the person's work is sent; the download is a plain
GET of public files. ``request_headers()`` is the one place a licence key
would go later.

Where releases come from, first match wins:
``--manifest`` (URL or file), ``GITTAN_HIVE_MANIFEST``,
``hive_manifest`` in ``~/.gittan/serve.json``, else the GitHub releases of
``RELEASE_REPO`` (``GITTAN_HIVE_RELEASE_REPO`` overrides). Set
``GITTAN_HIVE_DOWNLOAD=0`` to never download automatically.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import shutil
import tarfile
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

RELEASE_REPO = "mbjorke/gittan-hive-releases"
MANIFEST_NAME = "gittan-hive.json"
VERSION_FILE = "hive-version.json"
# A downloaded web view older than this is replaced by `gittan serve`. Before 0.2.0
# nothing loads: those send no serve token (core/serve_token.py). 0.3.0 still works,
# but cannot connect Lovable, Cursor or Grok, and nothing else tells people there is
# a newer one.
MIN_HIVE_VERSION = "0.4.0"
MAX_ARCHIVE_BYTES = 60 * 1024 * 1024
MAX_UNPACKED_BYTES = 200 * 1024 * 1024
MAX_MANIFEST_BYTES = 64 * 1024
TIMEOUT = 60
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")
_FILE_RE = re.compile(r"^[A-Za-z0-9._-]+\.tar\.gz$")
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")


class HiveReleaseError(Exception):
    """A release could not be fetched, checked or unpacked; the message is for the person."""


@dataclass(frozen=True)
class Manifest:
    version: str
    file: str
    sha256: str
    size: int
    url: str  # where the archive is


def downloads_allowed(env: Optional[dict] = None) -> bool:
    env = os.environ if env is None else env
    return env.get("GITTAN_HIVE_DOWNLOAD", "1").strip().lower() not in ("0", "false", "no", "off")


def _settings(gittan_home: Path) -> dict:
    try:
        data = json.loads((gittan_home / "serve.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def manifest_location(gittan_home: Path, *, version: Optional[str] = None, explicit: Optional[str] = None,
                      env: Optional[dict] = None) -> str:
    env = os.environ if env is None else env
    for raw in (explicit, env.get("GITTAN_HIVE_MANIFEST"), _settings(gittan_home).get("hive_manifest")):
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    repo = (env.get("GITTAN_HIVE_RELEASE_REPO") or RELEASE_REPO).strip()
    if version:
        version = version.removeprefix("hive-v").removeprefix("v")
        if not _VERSION_RE.match(version):
            raise HiveReleaseError(f"Not a version: {version!r} (try 0.1.0).")
        return f"https://github.com/{repo}/releases/download/hive-v{version}/{MANIFEST_NAME}"
    return f"https://github.com/{repo}/releases/latest/download/{MANIFEST_NAME}"


def request_headers() -> dict:
    """Headers for every release download. A licence key check would add its header here."""
    return {"User-Agent": "gittan-hive-install", "Accept": "application/octet-stream, application/json"}


Fetcher = Callable[[str, int], bytes]


def _is_url(location: str) -> bool:
    return urllib.parse.urlsplit(location).scheme in ("http", "https")


def fetch(location: str, limit: int) -> bytes:
    """Read a URL (https only, except loopback for tests) or a local file, refusing more than ``limit`` bytes."""
    if not _is_url(location):
        path = Path(location).expanduser()
        try:
            if path.stat().st_size > limit:
                raise HiveReleaseError(f"{path} is larger than expected.")
            return path.read_bytes()
        except OSError as exc:
            raise HiveReleaseError(f"Could not read {path}: {exc.strerror or exc}") from exc
    parts = urllib.parse.urlsplit(location)
    if parts.scheme != "https" and parts.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise HiveReleaseError(f"Refusing a web view download over plain http: {location}")
    req = urllib.request.Request(location, headers=request_headers())
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as res:
            data = res.read(limit + 1)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise HiveReleaseError(f"No web view release at {location}.") from exc
        raise HiveReleaseError(f"Download failed ({exc.code}): {location}") from exc
    except (OSError, ValueError, http.client.HTTPException) as exc:  # HTTPException: e.g. IncompleteRead
        raise HiveReleaseError(f"Could not download {location}: {getattr(exc, 'reason', exc)}") from exc
    if len(data) > limit:
        raise HiveReleaseError(f"{location} is larger than expected.")
    return data


def parse_manifest(raw: bytes, location: str) -> Manifest:
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise HiveReleaseError(f"The release manifest at {location} is not JSON.") from exc
    if not isinstance(data, dict):
        raise HiveReleaseError(f"The release manifest at {location} is not an object.")
    version, file, sha, size = data.get("version"), data.get("file"), data.get("sha256"), data.get("size")
    if not (isinstance(version, str) and _VERSION_RE.match(version)):
        raise HiveReleaseError("The release manifest has no valid version.")
    if not (isinstance(file, str) and _FILE_RE.match(file)):
        raise HiveReleaseError("The release manifest names no .tar.gz file.")
    if not (isinstance(sha, str) and _SHA_RE.match(sha.lower())):
        raise HiveReleaseError("The release manifest has no sha256.")
    if not (isinstance(size, int) and 0 < size <= MAX_ARCHIVE_BYTES):
        raise HiveReleaseError("The release manifest has no valid size.")
    # The archive sits next to the manifest: same release on GitHub, same folder on disk.
    if _is_url(location):
        url = urllib.parse.urljoin(location, file)
    else:
        url = str(Path(location).expanduser().parent / file)
    return Manifest(version=version, file=file, sha256=sha.lower(), size=size, url=url)


def _safe_members(archive: tarfile.TarFile) -> list[tarfile.TarInfo]:
    members, total = [], 0
    for member in archive.getmembers():
        name = member.name
        parts = Path(name).parts
        if name.startswith(("/", "\\")) or ".." in parts or (parts and ":" in parts[0]):
            raise HiveReleaseError(f"The archive has an unsafe path: {name}")
        if member.isdir():
            members.append(member)
            continue
        if not member.isreg():
            raise HiveReleaseError(f"The archive has something other than plain files: {name}")
        total += member.size
        if total > MAX_UNPACKED_BYTES:
            raise HiveReleaseError("The archive unpacks to more than expected.")
        members.append(member)
    return members


def unpack(archive_path: Path, target: Path) -> None:
    """Unpack into a fresh ``target`` folder, plain files only."""
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True)
    try:
        with tarfile.open(archive_path, "r:gz") as archive:
            for member in _safe_members(archive):
                dest = target / member.name
                if member.isdir():
                    dest.mkdir(parents=True, exist_ok=True)
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                src = archive.extractfile(member)
                if src is None:
                    raise HiveReleaseError(f"Could not read {member.name} from the archive.")
                with src, open(dest, "wb") as out:
                    shutil.copyfileobj(src, out)
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise HiveReleaseError(f"Could not unpack the web view: {exc}") from exc
    if not (target / "index.html").is_file():
        raise HiveReleaseError("The release has no index.html.")


def installed_version(ui_dir: Path) -> Optional[str]:
    try:
        data = json.loads((ui_dir / VERSION_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    version = data.get("version") if isinstance(data, dict) else None
    return version if isinstance(version, str) else None


def _older_than_needed(version: str) -> bool:
    def numbers(text: str) -> tuple[int, ...]:
        return tuple(int(n) for n in text.partition("-")[0].split("."))

    return numbers(version) < numbers(MIN_HIVE_VERSION)


def too_old(ui_dir: Path) -> Optional[str]:
    """The installed release's version when it is older than ``MIN_HIVE_VERSION``; else None.

    None too when the version is unknown: a build from a clone carries no version file.
    """
    version = installed_version(ui_dir)
    if version is None or not _VERSION_RE.match(version):
        return None
    return version if _older_than_needed(version) else None


def install_release(ui_dir: Path, *, location: str, fetcher: Fetcher = fetch,
                    expect_version: Optional[str] = None, compatible_only: bool = False) -> Manifest:
    """Download, check and install the release the manifest at ``location`` names. Returns its manifest.

    ``compatible_only`` refuses a release older than ``MIN_HIVE_VERSION`` before anything is replaced.

    Callers must hold the shared install lock (``core.hive_install.install_lock``):
    the staging folder and archive path are the same for every install.
    """
    manifest = parse_manifest(fetcher(location, MAX_MANIFEST_BYTES), location)
    if expect_version:
        wanted = expect_version.removeprefix("hive-v").removeprefix("v")
        if manifest.version != wanted:
            raise HiveReleaseError(f"Asked for web view {wanted}, but {location} has {manifest.version}. Nothing was installed.")
    if compatible_only and _older_than_needed(manifest.version):
        raise HiveReleaseError(f"This Gittan needs web view {MIN_HIVE_VERSION} or newer, but {location} has "
                               f"{manifest.version}. Nothing was installed.")
    data = fetcher(manifest.url, MAX_ARCHIVE_BYTES)
    if len(data) != manifest.size:
        raise HiveReleaseError(f"The download is {len(data)} bytes, the release says {manifest.size}. Try again.")
    if hashlib.sha256(data).hexdigest() != manifest.sha256:
        raise HiveReleaseError("The download does not match the release checksum. Nothing was installed.")
    base = ui_dir.parent
    base.mkdir(parents=True, exist_ok=True)
    archive_path = base / f".{ui_dir.name}-download.tar.gz"
    staging, previous = base / f"{ui_dir.name}.new", base / f"{ui_dir.name}.old"
    try:
        archive_path.write_bytes(data)
        unpack(archive_path, staging)
        shutil.rmtree(previous, ignore_errors=True)
        if ui_dir.exists():
            ui_dir.rename(previous)
        try:
            staging.rename(ui_dir)
        except BaseException:
            # Put the working copy back, so a failed update never leaves serve without a web view.
            if previous.exists() and not ui_dir.exists():
                previous.rename(ui_dir)
            raise
        shutil.rmtree(previous, ignore_errors=True)
    except OSError as exc:
        raise HiveReleaseError(f"Could not install the web view in {ui_dir}: {exc}") from exc
    finally:
        archive_path.unlink(missing_ok=True)
        shutil.rmtree(staging, ignore_errors=True)
    return manifest
