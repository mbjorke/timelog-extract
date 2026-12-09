"""Point packaging/homebrew/gittan.rb at a timelog-extract release on PyPI.

    python scripts/homebrew_formula.py 0.6.0

Reads the sdist URL and sha256 from PyPI and rewrites the formula's url and
sha256 lines. Then copy the file to the tap repo (Formula/gittan.rb).
"""

from __future__ import annotations

import json
import re
import sys
import urllib.request
from pathlib import Path

FORMULA = Path(__file__).resolve().parent.parent / "packaging" / "homebrew" / "gittan.rb"


def sdist(version: str) -> tuple[str, str]:
    with urllib.request.urlopen(f"https://pypi.org/pypi/timelog-extract/{version}/json", timeout=30) as res:
        data = json.load(res)
    for item in data["urls"]:
        if item["packagetype"] == "sdist":
            return item["url"], item["digests"]["sha256"]
    raise SystemExit(f"No sdist for timelog-extract {version} on PyPI.")


def update(text: str, url: str, sha: str) -> str:
    text = re.sub(r'^  url ".*"$', f'  url "{url}"', text, count=1, flags=re.M)
    return re.sub(r'^  sha256 ".*"$', f'  sha256 "{sha}"', text, count=1, flags=re.M)


def main(argv: list[str]) -> int:
    if len(argv) != 1 or not re.fullmatch(r"\d+\.\d+\.\d+", argv[0]):
        print(__doc__.strip())
        return 2
    url, sha = sdist(argv[0])
    FORMULA.write_text(update(FORMULA.read_text(encoding="utf-8"), url, sha), encoding="utf-8")
    print(f"{FORMULA.name}: {url}\n  sha256 {sha}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
