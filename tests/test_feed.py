import socket
import time

from helpers import fix_pair, free_port, now_utc

from asterpipe.feed import FeedStats, UdpFeed
from asterpipe.nmea import Parsed


def _send(port: int, payload: bytes) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.sendto(payload, ("127.0.0.1", port))


def _receive(feed: UdpFeed, ifindex: int | None) -> list[bytes]:
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        sentences = feed.receive(time.monotonic(), ifindex)
        if sentences or feed.stats.foreign:
            return sentences
        time.sleep(0.02)
    return []


def test_udp_accepts_datagrams_from_the_given_interface():
    feed = UdpFeed(free_port(), FeedStats())
    feed.open()
    try:
        _send(feed.port, fix_pair(now_utc(), crlf=False))
        sentences = _receive(feed, socket.if_nametoindex("lo"))
    finally:
        feed.close()
    assert len(sentences) == 2
    assert all(sentence.endswith(b"\r\n") for sentence in sentences)
    assert feed.stats.sentences == 2


def test_udp_drops_datagrams_from_other_interfaces():
    feed = UdpFeed(free_port(), FeedStats())
    feed.open()
    try:
        _send(feed.port, fix_pair(now_utc()))
        sentences = _receive(feed, -1)
    finally:
        feed.close()
    assert sentences == []
    assert (feed.stats.foreign, feed.stats.sentences) == (1, 0)


def test_rate_counts_only_the_recent_window():
    stats = FeedStats()
    stats.add(Parsed(sentences=[b"a", b"b"]), now=100.0)
    stats.add(Parsed(sentences=[b"c"], bad_checksum=1), now=104.0)
    assert stats.rate(104.0) == 3 / 5
    assert stats.rate(106.0) == 1 / 5
    assert stats.rejected == 1
    assert stats.last_at == 104.0
