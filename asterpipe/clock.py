"""The laptop's clocks: the one that is set, the one that is not, and what moved them."""

from __future__ import annotations

import ctypes
import datetime as dt
import time
from pathlib import Path

BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
SYNCED = Path("/run/systemd/timesync/synchronized")  # systemd-timesyncd touches it at each sync
MAX_ERROR = 16_000_000  # microseconds: where the kernel's own estimate stops, out of sync

STEP = 0.1  # seconds the time of day moves at once: set, where NTP's nudges are far slower
LATER = 2.0  # seconds the promptest arrival of a minute may differ from the minute before
ENOUGH = 5  # arrivals in a minute, before its promptest says anything


class _Timex(ctypes.Structure):
    """The start of <sys/timex.h>'s struct timex, and room for the rest of it."""

    _fields_ = (
        ("modes", ctypes.c_uint),
        ("offset", ctypes.c_long),
        ("freq", ctypes.c_long),
        ("maxerror", ctypes.c_long),
        ("rest", ctypes.c_byte * 512),
    )


def synchronized() -> bool | None:
    """
    Whether the kernel holds the time of day to be synchronized, as `timedatectl` says it, or
    None if it does not answer. Asked directly: `timedatectl` takes long enough to delay the
    arrival times of a session that is running.
    """
    timex = _Timex()  # modes 0: it only reads
    try:
        failed = ctypes.CDLL(None).adjtimex(ctypes.byref(timex)) < 0
    except (OSError, AttributeError):
        return None
    return None if failed else timex.maxerror < MAX_ERROR


def last_sync() -> str | None:
    """When systemd-timesyncd last synchronized the clock, in local time; None if it did not."""
    try:
        when = SYNCED.stat().st_mtime
    except OSError:
        return None
    return dt.datetime.fromtimestamp(when).astimezone().isoformat(timespec="seconds")


def boottime() -> float:
    """
    Seconds since the laptop started, asleep or awake. Setting the clock does not move it, so
    another log of the same boot (Enodia's) lines up with this one whatever the clock did.
    """
    return round(time.clock_gettime(time.CLOCK_BOOTTIME), 3)


def boot_id() -> str | None:
    """Which boot `boottime` counts from, as the kernel names it."""
    try:
        return BOOT_ID.read_text().strip() or None
    except OSError:
        return None


def offset() -> float | None:
    """The time of day less `boottime`; None if something came in between reading the two."""
    before = time.clock_gettime(time.CLOCK_BOOTTIME)
    wall = time.time()
    after = time.clock_gettime(time.CLOCK_BOOTTIME)
    return wall - (before + after) / 2 if after - before < STEP / 10 else None


class ClockWatch:
    """Notices the time of day, or the phone's GNSS time, being moved while a session runs."""

    def __init__(self) -> None:
        self._offset: float | None = None
        self._late: list[float] = []
        self._promptest: float | None = None  # in the last minute that had enough arrivals

    def moved(self, offset: float | None) -> float | None:
        """How far the time of day was set since the last call, or None if it was not."""
        if offset is None:
            return None
        before, self._offset = self._offset, offset
        if before is None or abs(offset - before) < STEP:
            return None
        return offset - before

    def arrived(self, at: float, gnss: float) -> None:
        """A position of GNSS time `gnss` arrived at `at`, by the clock that is not set."""
        self._late.append(at - gnss)

    def minute(self) -> float | None:
        """
        How much later the promptest position of this minute arrived than the last one's, if
        the difference is more than bursts make: the GNSS time jumped, or the phone began, or
        stopped, holding everything back. Which one, the arrivals cannot say.
        """
        late, self._late = self._late, []
        if len(late) < ENOUGH:
            return None
        before, self._promptest = self._promptest, min(late)
        if before is None or abs(self._promptest - before) < LATER:
            return None
        return self._promptest - before
