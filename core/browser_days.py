"""Observed browser time per day, for the review queue when Screen Time is missing.

``gittan review`` weighs unmatched websites by each day's *unexplained* Screen
Time. Without Screen Time there are no such days and no website is ever offered,
even a client's wp-admin open for hours. This gives each day the time the
browser itself shows: visits clustered with a 15-minute gap, each cluster
counted from first to last visit plus a few minutes of reading time.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

from collectors.chrome import chrome_ts
from core.chrome_epoch import CHROME_EPOCH_DELTA_US

CLUSTER_GAP = timedelta(minutes=15)
READING_TAIL = timedelta(minutes=5)


def _days(date_from: Optional[str], date_to: Optional[str], max_days: int) -> list[str]:
    end = date.fromisoformat(date_to) if date_to else date.today()
    start = date.fromisoformat(date_from) if date_from else end - timedelta(days=6)
    out = []
    d = end
    while d >= start and len(out) < max_days:
        out.append(d.isoformat())
        d -= timedelta(days=1)
    return sorted(out)


def cluster_hours(stamps: list[datetime]) -> float:
    if not stamps:
        return 0.0
    stamps = sorted(stamps)
    total = timedelta()
    first = last = stamps[0]
    for ts in stamps[1:]:
        if ts - last > CLUSTER_GAP:
            total += (last - first) + READING_TAIL
            first = ts
        last = ts
    total += (last - first) + READING_TAIL
    return round(total.total_seconds() / 3600, 2)


def observed_browser_hours_by_day(
    date_from: Optional[str],
    date_to: Optional[str],
    *,
    max_days: int = 14,
    home: Optional[Path] = None,
) -> dict[str, float]:
    """{day: hours} for days with signal (non-noise) Chrome visits."""
    from core.cli_triage import _filter_triage_noise_rows
    from scripts.calibration.gap_day_triage import fetch_chrome_rows_for_day

    root = home if home is not None else Path.home()
    out: dict[str, float] = {}
    for day in _days(date_from, date_to, max_days):
        try:
            rows = fetch_chrome_rows_for_day(day, home=root)
        except Exception:  # an unreadable or locked History DB: no browser days
            return out
        signal, _ = _filter_triage_noise_rows(rows)
        hours = cluster_hours([chrome_ts(int(r[0]), CHROME_EPOCH_DELTA_US) for r in signal])
        if hours > 0:
            out[day] = hours
    return out
