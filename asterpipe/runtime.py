"""Where asterpipe keeps its state while it runs: a lock, a JSON status and gpsd's log."""

from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
from typing import Self


def runtime_dir() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/asterpipe-{os.getuid()}"
    path = Path(base) / "asterpipe"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def status_path() -> Path:
    return runtime_dir() / "status.json"


def gpsd_log_path() -> Path:
    return runtime_dir() / "gpsd.log"


class AlreadyRunning(RuntimeError):
    pass


class InstanceLock:
    """One "asterpipe up" per user: two would fight over the PAN and the ports."""

    def __init__(self) -> None:
        self.path = runtime_dir() / "up.lock"
        self.handle = None

    def __enter__(self) -> Self:
        handle = self.path.open("a+")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.seek(0)
            owner = handle.read().strip() or "?"
            handle.close()
            raise AlreadyRunning(f"asterpipe up is already running (pid {owner}).") from None
        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()))
        handle.flush()
        self.handle = handle
        return self

    def __exit__(self, *_exc) -> None:
        if self.handle is not None:
            self.handle.close()
            self.handle = None


def write_status(status: dict) -> None:
    """Write the status atomically, so that "asterpipe status" never reads half of one."""
    path = status_path()
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(status, ensure_ascii=False))
    os.replace(temporary, path)


def read_status() -> dict | None:
    try:
        status = json.loads(status_path().read_text())
    except (OSError, json.JSONDecodeError):
        return None
    pid = status.get("pid")
    if not isinstance(pid, int) or not _alive(pid):
        return None
    return status


def clear_status() -> None:
    status_path().unlink(missing_ok=True)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True
