"""
asterpipe up end to end, without Bluetooth: the bridge, a real gpsd and the
logs. Skipped if gpsd is not installed.
"""

import datetime as dt
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from helpers import fix_pair, free_port, now_utc

from asterpipe import net
from asterpipe.gpsd import find_gpsd

pytestmark = pytest.mark.skipif(find_gpsd() is None, reason="needs gpsd")


def _start(tmp_path, *arguments):
    run_dir = tmp_path / "run"
    run_dir.mkdir(exist_ok=True)
    env = dict(os.environ, XDG_RUNTIME_DIR=str(run_dir))
    process = subprocess.Popen(
        [sys.executable, "-m", "asterpipe", "up", *arguments],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=env,
    )
    return process, run_dir / "asterpipe" / "status.json"


def _stop(process) -> str:
    process.send_signal(signal.SIGTERM)
    output, _ = process.communicate(timeout=20)
    return output


def _records(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def _wait_status(path, condition, timeout=5.0):
    """The status is rewritten once a second: wait for one that meets the condition."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            status = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            status = None
        if (status is not None and condition(status)) or time.monotonic() > deadline:
            return status
        time.sleep(0.1)


def test_udp_sentences_without_line_endings_reach_gpsd(tmp_path):
    port, gpsd_port = free_port(), free_port(socket.SOCK_STREAM)
    log, raw = tmp_path / "gps.jsonl", tmp_path / "nmea.txt"
    process, status = _start(
        tmp_path,
        "--no-bluetooth",
        "--port", str(port),
        "--gpsd-port", str(gpsd_port),
        "--log", str(log),
        "--raw", str(raw),
    )  # fmt: skip
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline and not any(
                record.get("mode", 0) >= 2 for record in _records(log)
            ):
                # No CRLF, the way gpsdRelay relays sentences when Android adds none:
                # gpsd on its own gets not a single position out of this.
                sender.sendto(fix_pair(now_utc(), crlf=False), ("127.0.0.1", port))
                time.sleep(0.3)
        running = _wait_status(
            status,
            lambda s: s["feed"]["sentences"] >= 2 and s["positions"]["lag_samples"] >= 1,
        )
    finally:
        output = _stop(process)

    assert process.returncode == 0, output
    fixes = [record for record in _records(log) if record.get("mode", 0) >= 2]
    assert fixes, output
    assert all(record["class"] == "TPV" and "received" in record for record in fixes)
    clocks = [record for record in _records(log) if record["class"] == "CLOCK"]
    assert len(clocks) >= 2  # one at the start, one at the end
    assert _records(log)[0]["class"] == _records(log)[-1]["class"] == "CLOCK"
    assert all("synchronized" in record for record in clocks)
    # And by the clock that nothing sets, which is what lines the log up with Enodia's.
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    assert all(record["boot_id"] == boot for record in fixes)
    arrivals = [record["received_boottime"] for record in fixes]
    assert arrivals == sorted(arrivals)
    assert 0 <= time.clock_gettime(time.CLOCK_BOOTTIME) - arrivals[0] < 60
    assert fixes[0]["lat"] == pytest.approx(-34.866667, abs=1e-5)
    assert "First fix 3D" in output
    assert running["feed"]["sentences"] >= 2
    # The sentences carry whole seconds, so the lag is under a second, plus the trip.
    assert 0 <= running["positions"]["lag_s"] < 3
    assert raw.read_text().splitlines()[0].split("\t")[1].startswith("$GPGGA")
    assert not status.exists()  # cleaned up on exit
    assert net.tcp_port_free(gpsd_port)  # and gpsd went with it


def _fake_relay(server: socket.socket, rounds: int) -> None:
    """Like gpsdRelay over TCP: an old backlog on connect, then live data, then a hang-up."""
    for _ in range(rounds):
        connection, _ = server.accept()
        with connection:
            old = now_utc() - dt.timedelta(hours=1)
            for second in range(5):
                connection.sendall(fix_pair(old + dt.timedelta(seconds=second), lat="3400.000"))
            time.sleep(1.4)
            for _ in range(6):
                connection.sendall(fix_pair(now_utc(), crlf=False))
                time.sleep(0.4)


def test_tcp_drops_the_stale_backlog_and_reconnects(tmp_path):
    port, gpsd_port = free_port(socket.SOCK_STREAM), free_port(socket.SOCK_STREAM)
    log = tmp_path / "gps.jsonl"
    server = socket.socket()
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", port))
    server.listen(1)
    server.settimeout(20)
    relay = threading.Thread(target=_fake_relay, args=(server, 2), daemon=True)
    relay.start()
    process, _ = _start(
        tmp_path,
        "--tcp",
        "--no-bluetooth",
        "--phone-ip", "127.0.0.1",
        "--port", str(port),
        "--gpsd-port", str(gpsd_port),
        "--log", str(log),
    )  # fmt: skip
    try:
        relay.join(timeout=30)
        time.sleep(0.5)
    finally:
        output = _stop(process)
        server.close()

    assert process.returncode == 0, output
    latitudes = {round(r["lat"], 3) for r in _records(log) if r.get("mode", 0) >= 2}
    assert latitudes == {-34.867}, output  # nothing from the old backlog (-34.0)
    assert output.count("Connected to gpsdRelay") == 2
    assert "reconnecting" in output


def test_a_second_instance_is_refused(tmp_path):
    port, gpsd_port = free_port(), free_port(socket.SOCK_STREAM)
    first, status = _start(
        tmp_path, "--no-bluetooth", "--port", str(port), "--gpsd-port", str(gpsd_port)
    )
    try:
        deadline = time.monotonic() + 10
        while not status.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        second, _ = _start(
            tmp_path, "--no-bluetooth", "--port", str(free_port()), "--gpsd-port", "1"
        )
        output, _ = second.communicate(timeout=10)
    finally:
        _stop(first)
    assert second.returncode == 1
    assert "asterpipe up is already running" in output
