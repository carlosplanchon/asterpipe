"""The clock watch, and what a session says and logs about the clock."""

import io
import json

import pytest

from asterpipe import clock
from asterpipe.up import Session


def test_only_a_clock_that_is_set_counts_as_moved():
    watch = clock.ClockWatch()
    assert watch.moved(1000.0) is None  # the first look has nothing to compare with
    assert watch.moved(1000.0005) is None  # NTP nudging it
    assert watch.moved(None) is None
    assert watch.moved(1040.0) == pytest.approx(39.9995)
    assert watch.moved(1040.0) is None
    assert watch.moved(1000.0) == pytest.approx(-40.0)


def _minute(watch, start, late):
    for second in range(start, start + 60):
        watch.arrived(second + late(second), 5000.0 + second)
    return watch.minute()


def test_bursts_are_not_a_jump_and_a_jump_is_told_once():
    watch = clock.ClockWatch()
    assert _minute(watch, 0, lambda _: 0.2) is None
    assert _minute(watch, 60, lambda second: 0.2 + (-second % 15)) is None
    assert _minute(watch, 120, lambda _: -17.8) == pytest.approx(-18.0)
    assert _minute(watch, 180, lambda _: -17.8) is None


def test_a_minute_with_hardly_any_arrival_is_not_compared():
    watch = clock.ClockWatch()
    _minute(watch, 0, lambda _: 0.2)
    watch.arrived(90.0, 5060.0)
    assert watch.minute() is None
    assert _minute(watch, 120, lambda _: 0.3) is None


def test_the_kernel_answers_and_a_missing_file_is_no_sync(tmp_path, monkeypatch):
    assert clock.synchronized() in (True, False)
    assert clock.offset() is not None
    monkeypatch.setattr(clock, "SYNCED", tmp_path / "none")
    assert clock.last_sync() is None


class Recorder:
    def __init__(self) -> None:
        self.events: list[str] = []

    def event(self, text: str, level: str = "info") -> None:
        self.events.append(text)


@pytest.fixture
def session():
    session = Session.__new__(Session)
    session.console = Recorder()
    session.clock = clock.ClockWatch()
    session.synchronized = True
    session.next_clock_check = 0.0
    session.boot_id = "b1"
    session.log = io.StringIO()
    return session


def _logged(session):
    return [json.loads(line) for line in session.log.getvalue().splitlines()]


def test_a_session_logs_the_clock_each_minute_and_when_it_is_set(session, monkeypatch):
    offsets = iter([1000.0, 1000.0, 1040.0, 1040.0])
    monkeypatch.setattr(clock, "offset", lambda: next(offsets))
    monkeypatch.setattr(clock, "synchronized", lambda: True)
    for now in (100.0, 130.0, 131.0, 160.0):
        session._tick_clock(now)
    first, moved, last = _logged(session)
    assert first["class"] == "CLOCK" and first["synchronized"] is True
    assert "received_boottime" in first and "moved_s" not in first
    assert moved["moved_s"] == 40.0
    assert "moved_s" not in last
    (said,) = session.console.events
    assert said.startswith("The laptop's clock was moved 40.0 s forward.")


def test_a_clock_out_of_sync_is_said_once_and_so_is_its_return(session, monkeypatch):
    answers = iter([False, False, False, False, True, True])  # the check, and the log's line
    monkeypatch.setattr(clock, "synchronized", lambda: next(answers))
    for now in (0.0, 60.0, 120.0):
        session._tick_clock(now)
    assert [said.splitlines()[0] for said in session.console.events] == [
        "The laptop's clock is not synchronized.",
        "The laptop's clock is synchronized again.",
    ]


def test_arrivals_that_shift_are_said_and_logged(session):
    session._tick_clock(0.0)
    for start, late, now in ((0, 0.2, 60.0), (60, 5.2, 120.0)):
        for second in range(start, start + 60):
            session.clock.arrived(second + late, float(second))
        session._tick_clock(now)
    assert _logged(session)[-1]["arrival_shift_s"] == 5.0
    assert "5.0 s later after their GNSS time" in session.console.events[-1]
