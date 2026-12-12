import json
import os

import pytest

from asterpipe import cli


@pytest.mark.parametrize(
    "arguments",
    [
        ["up", "--iface", "usb0"],  # --iface goes with --no-bluetooth
        ["up", "--tcp", "--no-bluetooth"],  # without --phone-ip there is nothing to connect to
        ["up", "--port", "70000"],
        ["up", "--port", "five"],
    ],
)
def test_invalid_combinations_are_refused(arguments):
    with pytest.raises(SystemExit) as caught:
        cli.main(arguments)
    assert caught.value.code == 2


def test_phone_prints_the_udp_setup_by_default(capsys):
    assert cli.main(["phone"]) == 0
    shown = capsys.readouterr().out
    assert '"UDP Server"' in shown
    assert '"Select broadcast"' in shown


def test_phone_tcp(capsys):
    cli.main(["phone", "--tcp", "--port", "6000"])
    shown = capsys.readouterr().out
    assert '"TCP Server". IPv4: 0.0.0.0. Port: 6000.' in shown


def test_status_when_nothing_runs(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    assert cli.main(["status"]) == 1
    assert "is not running" in capsys.readouterr().out


def test_status_shows_how_often_and_how_late_positions_arrive(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    status = {
        "pid": os.getpid(),
        "updated": "2026-12-11T18:00:00.000-03:00",
        "line": "BT bnep0 192.168.44.23 · 1.0 NMEA/s",
        "gpsd_port": 2947,
        "link": {"interface": "bnep0", "ipv4": "192.168.44.23/24"},
        "feed": {"sentences": 9, "rate": 1.0, "bad_checksum": 0, "malformed": 0, "foreign": 0},
        "fix": {"count": 0},
        "positions": {
            "interval_s": 1.0,
            "last_age_s": 0.4,
            "lag_s": 0.62,
            "lag_max_s": 0.9,
            "lag_samples": 25,
        },
    }
    path = tmp_path / "asterpipe" / "status.json"
    path.parent.mkdir()
    path.write_text(json.dumps(status))
    assert cli.main(["status"]) == 0
    output = capsys.readouterr().out
    assert (
        "Positions: one every 1.0 s, 0.62 s after their GNSS time (median of 25, up to 0.9 s)"
        in output
    )
