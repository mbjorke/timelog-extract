"""One zip file of what the person would lose with ``~/.gittan``.

Left out: keys and sign-ins (a copy may end up in a shared cloud folder), what
Gittan makes again by itself (cache, the installed web view), git's own folder,
and links, which could point anywhere.
"""

from __future__ import annotations

import io
import os
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Iterator, Optional, Tuple

from core.config import PROJECTS_CONFIG_FILENAME
from core.github_accounts import STORE_NAME as GITHUB_KEYS
from core.integration_keys import STORE_NAME as INTEGRATION_KEYS
from core.lovable_account import STORE_NAME as LOVABLE_KEYS
from core.nocfo_store import NOCFO_STORE_NAME
from core.serve_token import LAUNCHER_FILE, TOKEN_FILE

# A name that starts like these is a key file, or a copy of one (`nocfo.json.bak`).
# summarize.json is a command line, where a key could have been typed.
SECRET_NAMES = (NOCFO_STORE_NAME, GITHUB_KEYS, INTEGRATION_KEYS, LOVABLE_KEYS, TOKEN_FILE, LAUNCHER_FILE, "summarize.json")
REMADE_DIRS = frozenset({"cache", "hive"})
ROOT = "gittan-backup"
README = """Säkerhetskopia av Gittan / Gittan backup

Återställ: stäng Gittan. Öppna mappen .gittan i din hemmapp (i Finder: Gå > Gå till
mapp, skriv ~/.gittan). Kopiera in allt härifrån utom den här filen. Starta Gittan
och lägg in dina nycklar igen under Inställningar. De finns inte i kopian.

Restore: quit Gittan. Open the folder .gittan in your home folder (in Finder: Go >
Go to Folder, type ~/.gittan). Copy everything here into it, except this file. Start
Gittan and add your keys again under Settings. They are not in this copy.
"""


def backup_files(data_dir: Path) -> Iterator[Tuple[Path, str]]:
    """(file, its path inside ``~/.gittan``) for everything that belongs in a copy."""
    for folder, dirs, names in os.walk(data_dir):
        here = Path(folder)
        top = here == data_dir
        dirs[:] = sorted(
            d for d in dirs
            if not d.startswith(".") and not (top and d in REMADE_DIRS) and not (here / d).is_symlink()
        )
        for name in sorted(names):
            path = here / name
            # Hidden files are locks and half-written files; a half-written key file is one too.
            if name.startswith(".") or name.startswith(SECRET_NAMES) or path.is_symlink() or not path.is_file():
                continue
            yield path, path.relative_to(data_dir).as_posix()


def make_backup(data_dir: Path, projects_config: Optional[Path] = None) -> Tuple[bytes, int]:
    """The zip and how many files it holds. A file that cannot be read stops it: half a copy is no copy."""
    files = list(backup_files(data_dir))
    # The project list can live outside the folder.
    if projects_config is not None and projects_config.is_file() and all(rel != PROJECTS_CONFIG_FILENAME for _, rel in files):
        files.append((projects_config, PROJECTS_CONFIG_FILENAME))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(f"{ROOT}/LÄS MIG - README.txt", README)
        for path, rel in files:
            archive.writestr(f"{ROOT}/{rel}", path.read_bytes())
    return out.getvalue(), len(files)


def backup_filename(now: Optional[datetime] = None) -> str:
    return f"gittan-backup-{(now or datetime.now()):%Y-%m-%d}.zip"
