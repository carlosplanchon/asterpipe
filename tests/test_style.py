import io
import re

import pytest

from asterpipe import doctor
from asterpipe.console import Console
from asterpipe.style import GOOD, INFO, QUIET, WARN, Style, plain, use_color

ANSI = re.compile(r"\x1b\[[0-9;]*[mK]")


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.fixture
def colors_allowed(monkeypatch):
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")


def test_colour_only_on_a_terminal(colors_allowed):
    assert use_color(Terminal())
    assert not use_color(io.StringIO())


@pytest.mark.parametrize(
    ("name", "value", "expected"),
    [
        ("NO_COLOR", "1", False),
        ("NO_COLOR", "", True),  # present but empty counts as unset (no-color.org)
        ("TERM", "dumb", False),
    ],
)
def test_the_environment_can_turn_colour_off(colors_allowed, monkeypatch, name, value, expected):
    monkeypatch.setenv(name, value)
    assert use_color(Terminal()) is expected


def test_without_colour_the_markup_is_dropped():
    text = "Run: `sudo asterpipe setup`, then **restart it**."
    assert plain(text) == "Run: sudo asterpipe setup, then restart it."


def test_single_asterisks_are_not_markup():
    assert plain("bnep* and bnep*") == "bnep* and bnep*"


def test_commands_are_cyan_inside_the_colour_of_the_line():
    shown = Style(color=True).text("Run: `x y`.", "yellow")
    assert shown == "\x1b[33mRun: \x1b[0m\x1b[36mx y\x1b[0m\x1b[33m.\x1b[0m"


def test_an_event_colours_its_first_line_only(colors_allowed):
    terminal = Terminal()
    Console(terminal).event("Cannot connect: refused\nRun: `x`", WARN)
    first, second = terminal.getvalue().splitlines()
    assert first.endswith("\x1b[33mCannot connect: refused\x1b[0m")
    assert second.endswith("Run: \x1b[36mx\x1b[0m")


def test_the_status_line_is_cut_to_the_terminal_width(colors_allowed, monkeypatch):
    monkeypatch.setenv("COLUMNS", "30")
    terminal = Terminal()
    parts = [
        ("BT bnep0 192.168.44.23", GOOD),
        ("4.8 NMEA/s", INFO),
        ("fix 3D", GOOD),
        ("gpsd :2947", QUIET),
    ]
    Console(terminal).status(parts, now=0.0)
    output = terminal.getvalue()
    assert "\x1b[32mBT bnep0 192.168.44.23\x1b[0m" in output
    assert ANSI.sub("", output).lstrip("\r") == "BT bnep0 192.168.44.23 · 4.8 "


def test_doctor_paints_its_marks():
    report = doctor.Report()
    report.add(doctor.OK, "fine")
    report.add(doctor.FAIL, "broken", "Run: `fix it`")
    shown = report.render(Style(color=True))
    assert "\x1b[32;1m✓\x1b[0m fine" in shown
    assert "\x1b[31;1m✗\x1b[0m \x1b[1mbroken\x1b[0m" in shown
    assert "Run: \x1b[36mfix it\x1b[0m" in shown
    assert report.render(Style()) == "  ✓ fine\n  ✗ broken\n      Run: fix it"
