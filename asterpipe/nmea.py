"""
Find the NMEA 0183 sentences in what the phone sends, validate them, and leave
them the way gpsd expects them.

gpsdRelay adds CRLF to the sentences it generates, but the ones it relays go out
exactly as Android delivers them. gpsd 3.28 gets not a single position out of
NMEA without line endings (we tested it), so here each sentence is found by its
shape, `$BODY*HH`, and always forwarded ending in CRLF.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# '$' (or '!' for encapsulated sentences, such as AIS), the body in printable ASCII
# without the '$', '!' and '*' delimiters, and the checksum: '*' and two hex digits.
_SENTENCE = re.compile(rb"[$!]([\x20\x22\x23\x25-\x29\x2b-\x7e]{1,250})\*([0-9A-Fa-f]{2})")
_LINE_BREAKS = re.compile(rb"[\r\n]+")

# A sentence start that does not complete within this many bytes is junk, not a slow sentence.
MAX_PENDING = 512


def checksum(body: bytes) -> int:
    """The XOR of the bytes between '$' and '*'."""
    value = 0
    for byte in body:
        value ^= byte
    return value


@dataclass
class Parsed:
    """What came out of a datagram, or out of a piece of the TCP stream."""

    sentences: list[bytes] = field(default_factory=list)  # each one ending in CRLF
    bad_checksum: int = 0
    malformed: int = 0


def _junk(segment: bytes) -> int:
    """How many non-blank lines lie between sentences (CR and LF do not count)."""
    return sum(1 for piece in _LINE_BREAKS.split(segment) if piece.strip())


def _scan(data: bytes, result: Parsed) -> int:
    """Add the complete sentences in `data` to `result`; return where the last one ended."""
    position = 0
    for match in _SENTENCE.finditer(data):
        result.malformed += _junk(data[position : match.start()])
        if checksum(match.group(1)) == int(match.group(2), 16):
            result.sentences.append(match.group(0) + b"\r\n")
        else:
            result.bad_checksum += 1
        position = match.end()
    return position


def parse(data: bytes) -> Parsed:
    """
    The sentences in one datagram. A datagram carries nothing over to the next:
    whatever is left incomplete at the end is junk.
    """
    result = Parsed()
    end = _scan(data, result)
    result.malformed += _junk(data[end:])
    return result


class StreamFramer:
    """The same as `parse`, for a TCP stream, where a sentence can arrive in pieces."""

    def __init__(self) -> None:
        self._pending = b""

    def feed(self, data: bytes) -> Parsed:
        buffer = self._pending + data
        result = Parsed()
        end = _scan(buffer, result)
        tail = buffer[end:]
        # The tail may be the start of the next sentence: keep it from its last '$'
        # or '!', and count what comes before as junk.
        start = max(tail.rfind(b"$"), tail.rfind(b"!"))
        if start == -1:
            result.malformed += _junk(tail)
            self._pending = b""
        else:
            result.malformed += _junk(tail[:start])
            self._pending = tail[start:]
            if len(self._pending) > MAX_PENDING:
                result.malformed += 1
                self._pending = b""
        return result

    def reset(self) -> None:
        self._pending = b""
