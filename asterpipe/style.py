"""
Terminal colours, only where they help: on a terminal, and never with NO_COLOR set
(no-color.org). The same rule as Enodia's.

Messages carry a little markup: `command` for something to type, shown in cyan, and
**text** for what to do next, shown in bold. Without colour the marks are dropped,
so the plain output reads as if they had never been there.
"""

from __future__ import annotations

import os
import re
from typing import TextIO

# Message levels, and the styles each one is painted in.
INFO, GOOD, WARN, ERROR, STRONG, QUIET = "info", "good", "warn", "error", "strong", "quiet"
_LEVELS: dict[str, tuple[str, ...]] = {
    INFO: (),
    GOOD: ("green",),
    WARN: ("yellow",),
    ERROR: ("red", "bold"),
    STRONG: ("bold",),
    QUIET: ("dim",),
}
_CODES = {"bold": 1, "dim": 2, "red": 31, "green": 32, "yellow": 33, "cyan": 36}
_MARKUP = re.compile(r"`([^`\n]+)`|\*\*([^*\n]+)\*\*")


def use_color(stream: TextIO) -> bool:
    """Colour for a terminal only, and never when NO_COLOR is set (no-color.org)."""
    if os.environ.get("NO_COLOR") or os.environ.get("TERM") == "dumb":
        return False
    isatty = getattr(stream, "isatty", None)
    return bool(isatty is not None and isatty())


class Style:
    def __init__(self, color: bool = False) -> None:
        self.color = color

    @classmethod
    def of(cls, stream: TextIO) -> Style:
        return cls(use_color(stream))

    def paint(self, text: str, *names: str) -> str:
        """`text` in the given styles: bold, dim, red, green, yellow or cyan."""
        if not (self.color and names and text):
            return text
        codes = ";".join(str(_CODES[name]) for name in names)
        return f"\x1b[{codes}m{text}\x1b[0m"

    def text(self, text: str, *names: str) -> str:
        """`text` in the given styles, with its markup rendered (or dropped, without colour)."""
        pieces = []
        position = 0
        for match in _MARKUP.finditer(text):
            pieces.append(self.paint(text[position : match.start()], *names))
            command, strong = match.groups()
            if command is not None:
                pieces.append(self.paint(command, "cyan"))
            else:
                pieces.append(self.paint(strong, *names, "bold"))
            position = match.end()
        pieces.append(self.paint(text[position:], *names))
        return "".join(pieces)

    def level(self, text: str, level: str) -> str:
        """`text` in the styles of a level: INFO, GOOD, WARN, ERROR, STRONG or QUIET."""
        return self.text(text, *_LEVELS.get(level, ()))


def plain(text: str) -> str:
    """`text` without its markup."""
    return Style().text(text)
