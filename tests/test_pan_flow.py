"""
The PAN state machine against a fake BlueZ (tests/fake_bluez.py) on a private
D-Bus bus: a refused attempt, the connection, a drop, the reconnection and the
close on exit. The "PAN interface" is lo, so the NMEA we send to 127.0.0.1
arrives on it.
"""

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from helpers import fix_pair, free_port, now_utc

from asterpipe.gpsd import find_gpsd

pytestmark = pytest.mark.skipif(
    find_gpsd() is None or shutil.which("dbus-daemon") is None,
    reason="needs gpsd and dbus-daemon",
)

FAKE = Path(__file__).with_name("fake_bluez.py")


@pytest.fixture
def private_bus(tmp_path):
    socket_path = tmp_path / "bus"
    address = f"unix:path={socket_path}"
    daemon = subprocess.Popen(
        ["dbus-daemon", "--session", "--nofork", "--nopidfile", f"--address={address}"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 10
    while not socket_path.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    yield address
    daemon.terminate()
    daemon.wait(timeout=10)


def _events(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def test_connect_retry_drop_reconnect_and_close(tmp_path, private_bus):
    events = tmp_path / "events.jsonl"
    env = dict(os.environ, DBUS_SESSION_BUS_ADDRESS=private_bus)
    fake = subprocess.Popen(
        [sys.executable, str(FAKE), "--events", str(events), "--fail-first", "1",
         "--drop-after", "4"],
        stdout=subprocess.PIPE,
        text=True,
        env=env,
    )  # fmt: skip
    assert fake.stdout.readline().strip() == "ready"

    port, gpsd_port = free_port(), free_port(socket.SOCK_STREAM)
    log = tmp_path / "gps.jsonl"
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    up = subprocess.Popen(
        [sys.executable, "-m", "asterpipe", "up", "--port", str(port),
         "--gpsd-port", str(gpsd_port), "--log", str(log)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=dict(env, ASTERPIPE_DBUS="SESSION", XDG_RUNTIME_DIR=str(run_dir)),
    )  # fmt: skip
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
            deadline = time.monotonic() + 40
            while time.monotonic() < deadline:
                sender.sendto(fix_pair(now_utc()), ("127.0.0.1", port))
                connects = [e for e in _events(events) if e == {"event": "Connect", "result": "lo"}]
                if len(connects) == 2:
                    break
                time.sleep(0.3)
            time.sleep(1.0)
    finally:
        up.send_signal(signal.SIGTERM)
        output, _ = up.communicate(timeout=20)
        fake.terminate()
        fake.wait(timeout=10)

    assert up.returncode == 0, output
    assert [e["event"] for e in _events(events)] == [
        "Connect",  # refused: tethering "off"
        "Connect",
        "drop",
        "Connect",
        "Disconnect",  # on exit we close the PAN we opened
    ], output
    assert "Connection refused" in output
    assert "Is Bluetooth tethering enabled on the phone?" in output
    assert output.count("Bluetooth connected: Test phone → lo") == 2
    assert "Bluetooth disconnected" in output
    assert "IP 127.0.0.1/8 on lo" in output
    assert "Bluetooth: closed the PAN." in output
    assert any(r.get("mode", 0) >= 2 for r in _records(log)), output


def _records(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line]
