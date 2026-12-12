"""
The session's own gpsd, and a client that asks it for reports.

gpsd runs as a child process, as a normal user (that works: it only warns that it
is not root), takes clients on loopback only, and reads the NMEA the bridge
forwards to it over UDP on 127.0.0.1. So gpsd is never exposed to the Bluetooth
network.
"""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import signal
import socket
import subprocess
from pathlib import Path

PR_SET_PDEATHSIG = 1

# Debian puts gpsd in /usr/sbin, which is not on a normal user's PATH there.
SBIN_DIRS = ("/usr/local/sbin", "/usr/sbin", "/sbin")

# Debian and Ubuntu start the system gpsd at boot (gpsd.socket), on the port ours uses.
STOP_SYSTEM_GPSD = "sudo systemctl disable --now gpsd.socket gpsd"


def find_gpsd(name: str = "gpsd") -> str | None:
    """gpsd's path: from the PATH, or else from the sbin folders."""
    return shutil.which(name) or shutil.which(name, path=os.pathsep.join(SBIN_DIRS))


def install_step() -> str:
    """How to install gpsd here: the command on Arch, on Debian and on their families."""
    if shutil.which("pacman"):
        return "Install gpsd:\n`sudo pacman -S gpsd`"
    if shutil.which("apt"):
        return "Install gpsd:\n`sudo apt install gpsd`"
    return "Install your distribution's gpsd package."


def _die_with_parent() -> None:
    """Have the kernel send gpsd SIGTERM if asterpipe dies without cleaning up (kill -9)."""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.prctl(PR_SET_PDEATHSIG, signal.SIGTERM)


class GpsdProcess:
    def __init__(self, binary: str, client_port: int, input_port: int, log_path: Path) -> None:
        self.binary = binary
        self.client_port = client_port
        self.input_port = input_port
        self.log_path = log_path
        self.process: subprocess.Popen | None = None

    @property
    def source(self) -> str:
        return f"udp://127.0.0.1:{self.input_port}"

    def command(self) -> list[str]:
        # -N in the foreground (it is our child), -n read without waiting for clients,
        # -b never try to reconfigure the source, -S the port for clients.
        return [self.binary, "-N", "-n", "-b", "-S", str(self.client_port), self.source]

    def start(self) -> None:
        with self.log_path.open("ab") as log:
            self.process = subprocess.Popen(
                self.command(),
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,  # Ctrl+C goes to asterpipe, which stops gpsd in order
                # Safe here: asterpipe has no other threads when it starts gpsd.
                preexec_fn=_die_with_parent,
            )

    def exited(self) -> int | None:
        return None if self.process is None else self.process.poll()

    def stop(self, timeout: float = 2.0) -> None:
        if self.process is None or self.process.poll() is not None:
            return
        self.process.terminate()
        try:
            self.process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=timeout)

    def tail(self, count: int = 4) -> list[str]:
        """The last lines of gpsd's log, without the warnings about not running as root."""
        try:
            lines = self.log_path.read_text(errors="replace").splitlines()
        except OSError:
            return []
        useful = [
            line for line in lines if "not started as root" not in line and "cap_" not in line
        ]
        return useful[-count:]


class GpsdWatcher:
    """A gpsd client that asks for JSON reports and hands them over one by one."""

    MAX_BUFFER = 1 << 20

    def __init__(self, port: int) -> None:
        self.port = port
        self.sock: socket.socket | None = None
        self._buffer = b""

    def connect(self) -> bool:
        try:
            sock = socket.create_connection(("127.0.0.1", self.port), timeout=1.0)
            sock.sendall(b'?WATCH={"enable":true,"json":true};\n')
        except OSError:
            return False
        sock.setblocking(False)
        self.sock = sock
        self._buffer = b""
        return True

    def read(self) -> list[dict]:
        if self.sock is None:
            return []
        try:
            chunk = self.sock.recv(65536)
        except BlockingIOError:
            return []
        except OSError:
            chunk = b""
        if not chunk:
            self.close()
            return []
        self._buffer += chunk
        *lines, self._buffer = self._buffer.split(b"\n")
        if len(self._buffer) > self.MAX_BUFFER:
            self._buffer = b""
        reports = []
        for line in lines:
            try:
                report = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            if isinstance(report, dict):
                reports.append(report)
        return reports

    def close(self) -> None:
        if self.sock is not None:
            self.sock.close()
        self.sock = None
        self._buffer = b""
