"""
Receive the phone's NMEA: over UDP (gpsdRelay sends to the Bluetooth network's
broadcast address) or over TCP (gpsdRelay listens and we connect).
"""

from __future__ import annotations

import socket
import struct
from collections import deque
from dataclasses import dataclass, field

from asterpipe import nmea

# struct in_pktinfo { int ipi_ifindex; struct in_addr ipi_spec_dst; struct in_addr ipi_addr; }
_PKTINFO_SIZE = 12


@dataclass
class FeedStats:
    sentences: int = 0
    bad_checksum: int = 0
    malformed: int = 0
    foreign: int = 0  # datagrams that arrived on another interface
    stale: int = 0  # old sentences dropped when connecting over TCP
    last_at: float | None = None
    _recent: deque = field(default_factory=deque, repr=False)

    def add(self, parsed: nmea.Parsed, now: float) -> None:
        count = len(parsed.sentences)
        self.sentences += count
        self.bad_checksum += parsed.bad_checksum
        self.malformed += parsed.malformed
        if count:
            self.last_at = now
            self._recent.append((now, count))

    def rate(self, now: float, window: float = 5.0) -> float:
        while self._recent and self._recent[0][0] < now - window:
            self._recent.popleft()
        return sum(count for _, count in self._recent) / window

    @property
    def rejected(self) -> int:
        return self.bad_checksum + self.malformed


# socket has IP_PKTINFO only from Python 3.12 on. 8 is its value on Linux, the one system
# asterpipe runs on (<linux/in.h>).
IP_PKTINFO: int = getattr(socket, "IP_PKTINFO", 8)


def _arrival_ifindex(ancillary: list) -> int | None:
    for level, kind, data in ancillary:
        if level == socket.IPPROTO_IP and kind == IP_PKTINFO and len(data) >= 4:
            return struct.unpack("i", data[:4])[0]
    return None


class UdpFeed:
    """
    Listens on 0.0.0.0: a socket bound to a specific address gets no broadcasts,
    and the laptop's address on the tethered network can change. So as not to
    accept NMEA from any network, each datagram reports the interface it came in
    on (IP_PKTINFO), and any that did not come in on the phone's is dropped.
    """

    MAX_PER_CALL = 200

    def __init__(self, port: int, stats: FeedStats) -> None:
        self.port = port
        self.stats = stats
        self.sock: socket.socket | None = None

    def open(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.IPPROTO_IP, IP_PKTINFO, 1)
            sock.bind(("0.0.0.0", self.port))
        except OSError:
            sock.close()
            raise
        sock.setblocking(False)
        self.sock = sock

    def receive(self, now: float, ifindex: int | None) -> list[bytes]:
        """The valid sentences waiting on the socket. `ifindex` None accepts any interface."""
        sentences: list[bytes] = []
        if self.sock is None:
            return sentences
        for _ in range(self.MAX_PER_CALL):
            try:
                data, ancillary, _flags, _source = self.sock.recvmsg(
                    65535, socket.CMSG_SPACE(_PKTINFO_SIZE)
                )
            except (BlockingIOError, InterruptedError):
                break
            except OSError:
                break
            if ifindex is not None and _arrival_ifindex(ancillary) != ifindex:
                self.stats.foreign += 1
                continue
            parsed = nmea.parse(data)
            self.stats.add(parsed, now)
            sentences.extend(parsed.sentences)
        return sentences

    def close(self) -> None:
        if self.sock is not None:
            self.sock.close()
        self.sock = None


class TcpFeed:
    """
    In TCP mode gpsdRelay queues up to 30 sentences while nobody is connected and
    hands them all over on connect. They are old, so whatever arrives in the first
    second of each connection is dropped.
    """

    SETTLE = 1.0
    CONNECT_TIMEOUT = 4.0

    def __init__(self, port: int, stats: FeedStats) -> None:
        self.port = port
        self.stats = stats
        self.sock: socket.socket | None = None
        self.framer = nmea.StreamFramer()
        self.connected_at = 0.0
        self.next_attempt = 0.0
        self.failures = 0
        self.host: str | None = None

    @property
    def connected(self) -> bool:
        return self.sock is not None

    def try_connect(self, host: str, interface: str | None, now: float) -> str | None:
        """Connect to gpsdRelay. Returns the error, or None if it connected."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if interface:
            # In case another of the laptop's networks uses the same subnet as the tethering.
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, interface.encode())
            except OSError:
                pass
        sock.settimeout(self.CONNECT_TIMEOUT)
        try:
            sock.connect((host, self.port))
        except OSError as error:
            sock.close()
            self.failures += 1
            self.next_attempt = now + min(2.0 * self.failures, 10.0)
            return error.strerror or str(error)
        sock.setblocking(False)
        self.sock = sock
        self.host = host
        self.connected_at = now
        self.failures = 0
        self.framer.reset()
        return None

    def receive(self, now: float) -> tuple[list[bytes], bool]:
        """(valid sentences, whether the connection closed)."""
        if self.sock is None:
            return [], False
        try:
            chunk = self.sock.recv(65536)
        except (BlockingIOError, InterruptedError):
            return [], False
        except OSError:
            chunk = b""
        if not chunk:
            self.close(now)
            return [], True
        parsed = self.framer.feed(chunk)
        if now - self.connected_at < self.SETTLE:
            self.stats.stale += len(parsed.sentences)
            return [], False
        self.stats.add(parsed, now)
        return parsed.sentences, False

    def close(self, now: float | None = None) -> None:
        if self.sock is not None:
            self.sock.close()
        self.sock = None
        self.framer.reset()
        if now is not None:
            self.next_attempt = now + 2.0
