"""Synthetic NMEA and free ports for the tests."""

from __future__ import annotations

import datetime as dt
import socket


def checksum(body: str) -> str:
    value = 0
    for char in body:
        value ^= ord(char)
    return f"{value:02X}"


def sentence(body: str, crlf: bool = True) -> bytes:
    return f"${body}*{checksum(body)}{chr(13) + chr(10) if crlf else ''}".encode()


def fix_pair(when: dt.datetime, lat: str = "3452.000", crlf: bool = True) -> bytes:
    """A GGA and an RMC from the same epoch, as a phone with a fix sends them."""
    hms = when.strftime("%H%M%S") + ".00"
    dmy = when.strftime("%d%m%y")
    gga = f"GPGGA,{hms},{lat},S,05610.000,W,1,09,0.9,40.0,M,12.0,M,,"
    rmc = f"GPRMC,{hms},A,{lat},S,05610.000,W,0.5,90.0,{dmy},,,A"
    return sentence(gga, crlf) + sentence(rmc, crlf)


def now_utc() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def free_port(kind: int = socket.SOCK_DGRAM) -> int:
    with socket.socket(socket.AF_INET, kind) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]
