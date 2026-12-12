"""Timestamped messages, and a status line that is rewritten in place."""

from __future__ import annotations

import shutil
import sys
import time
from typing import TextIO

from asterpipe.style import INFO, Style

SEPARATOR = " · "


class Console:
    def __init__(self, stream: TextIO | None = None) -> None:
        self.stream = stream or sys.stdout
        self.tty = self.stream.isatty()
        self.style = Style.of(self.stream)
        # On a terminal the line is rewritten in place; to a file or the journal,
        # it is appended every so often.
        self.status_every = 0.5 if self.tty else 30.0
        self._shown = False
        self._last_status = float("-inf")

    def event(self, text: str, level: str = INFO) -> None:
        """A message: its first line in the colours of `level`, the rest as they are."""
        self._clear()
        stamp = time.strftime("%H:%M:%S")
        first, *rest = text.splitlines() or [""]
        self.stream.write(f"{self.style.paint(stamp, 'dim')} {self.style.level(first, level)}\n")
        for line in rest:
            self.stream.write(f"{' ' * len(stamp)} {self.style.text(line)}\n")
        self.stream.flush()

    def status(self, parts: list[tuple[str, str]], now: float) -> None:
        """The status line, from (text, level) parts, cut to the terminal's width."""
        if now - self._last_status < self.status_every:
            return
        self._last_status = now
        if not self.tty:
            self.event(SEPARATOR.join(text for text, _ in parts))
            return
        room = max(shutil.get_terminal_size((100, 20)).columns - 1, 20)
        shown = []
        for index, (text, level) in enumerate(parts):
            separator = SEPARATOR if index else ""
            piece = text[: max(room - len(separator), 0)]
            if not piece:
                break
            shown.append(self.style.paint(separator, "dim") + self.style.level(piece, level))
            room -= len(separator) + len(piece)
        self.stream.write("\r" + "".join(shown) + "\x1b[K")
        self.stream.flush()
        self._shown = True

    def _clear(self) -> None:
        if self._shown:
            self.stream.write("\r\x1b[K")
            self._shown = False

    def close(self) -> None:
        self._clear()
        self.stream.flush()
