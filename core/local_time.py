"""The reader's own clock: its time zone, and a stored UTC stamp rendered on it.

`docs/specs/timestamp-standard.md` §2: storage is UTC, but anything a person
reads renders in **their** zone with the abbreviation attached. A stamp shown in
UTC to a reader on an EEST clock is off by three hours in the direction that
makes a question about "which session was this?" unanswerable.

This lives in its own module because there are now three display surfaces
(`evidence`, `intent`, `doctor`) and the standard's own §4 makes the argument: an
idiom repeated in five places is one that belonged written down once.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any

#: What to show when there is no stamp at all, rather than an empty cell.
EMPTY = "—"


class SystemTimezone(tzinfo):
    """This computer's time zone, with the offset each date had.

    ``datetime.now().astimezone().tzinfo`` is only today's offset: a report made in
    winter would show summer work an hour early, and work just after midnight on the
    day before.

    Python compares and subtracts two times with the same ``tzinfo`` by their clock
    faces. Use :func:`on_own_offset` for times whose distance matters.
    """

    def __repr__(self) -> str:
        """The same in every run and all year: stored days are kept under it (``core.stored_days``)."""
        return f"SystemTimezone({'/'.join(time.tzname)})"

    def _local(self, dt: datetime) -> datetime:
        try:
            return dt.replace(tzinfo=None).astimezone()
        except (OverflowError, OSError, ValueError):  # a year the system cannot handle
            return datetime.now().astimezone()

    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None if dt is None else self._local(dt).utcoffset()

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None  # not known apart from the offset, and nothing here needs it

    def tzname(self, dt: datetime | None) -> str | None:
        return None if dt is None else self._local(dt).tzname()

    def fromutc(self, dt: datetime) -> datetime:
        try:
            there = dt.replace(tzinfo=timezone.utc).astimezone()
        except (OverflowError, OSError, ValueError):
            there = dt.replace(tzinfo=timezone.utc).astimezone(datetime.now().astimezone().tzinfo)
        here = there.replace(tzinfo=self)
        # The hour a clock change repeats: the second time round has its own offset.
        return here if here.utcoffset() == there.utcoffset() else here.replace(fold=1)


LOCAL_TZ = SystemTimezone()


def on_own_offset(moment: datetime, tz: tzinfo) -> datetime:
    """``moment`` on ``tz``'s clock, with a fixed offset so that differences stay true."""
    there = moment.astimezone(tz)
    return there.replace(tzinfo=timezone(there.utcoffset() or timedelta(0)), fold=0)


def local_stamp(value: Any) -> str:
    """Format a stored stamp as local wall time with its zone abbreviation.

    Unparseable input is returned as-is rather than swallowed: a malformed stamp
    in the ledger is something the operator should see, not something a display
    helper should hide behind a dash.
    """
    text = str(value or "").strip()
    if not text:
        return EMPTY
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return text
    return f"{parsed.astimezone():%Y-%m-%d %H:%M %Z}".strip()
