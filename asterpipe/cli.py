"""The asterpipe command line."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from asterpipe import __version__, net, runtime, texts
from asterpipe.style import Style

DESCRIPTION = """\
An Android phone's GNSS (gpsdRelay) in a local gpsd, over the Bluetooth network (PAN):
the laptop's Wi-Fi joins nothing, and the phone runs no hotspot."""

EPILOG = """\
first time:
  asterpipe doctor          what is missing
  sudo asterpipe setup      the bnep* network and the firewall (once)
  asterpipe phone           how to set up gpsdRelay

every outing:
  asterpipe up --log gps.jsonl"""


def _port(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f'"{text}" is not a port') from None
    if not 1 <= value <= 65535:
        raise argparse.ArgumentTypeError(f"{value} is not a port (1-65535)")
    return value


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--phone",
        metavar="MAC|NAME",
        help="the phone, if more than one paired device offers a network",
    )
    parser.add_argument(
        "--tcp",
        action="store_true",
        help='gpsdRelay as "TCP Server", the laptop connects to it (no firewall changes)',
    )
    parser.add_argument(
        "--port",
        type=_port,
        default=net.DEFAULT_PORT,
        help=f"gpsdRelay's port (default {net.DEFAULT_PORT})",
    )
    parser.add_argument(
        "--gpsd-port",
        type=_port,
        default=2947,
        help="where gpsd takes its clients, on 127.0.0.1 (default 2947)",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="asterpipe",
        description=DESCRIPTION,
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", metavar="COMMAND", required=True)

    up = commands.add_parser(
        "up",
        help="connect and feed gpsd until Ctrl+C",
        description="Connects the PAN, receives gpsdRelay's NMEA and serves it from a local gpsd.",
    )
    _add_common(up)
    up.add_argument(
        "--log",
        type=Path,
        metavar="FILE",
        help="append gpsd's TPV reports to this JSON Lines file, with the local arrival time, and "
        "what the laptop's clock was doing",
    )
    up.add_argument("--log-sky", action="store_true", help="log the SKY reports too")
    up.add_argument(
        "--raw",
        type=Path,
        metavar="FILE",
        help="append every NMEA sentence received, with its arrival time, to this file",
    )
    up.add_argument(
        "--phone-ip",
        metavar="IP",
        help="with --tcp: the phone's IP, if systemd-networkd does not know it",
    )
    up.add_argument(
        "--no-bluetooth",
        action="store_true",
        help="leave Bluetooth alone: only receive and feed gpsd (e.g. with USB tethering)",
    )
    up.add_argument(
        "--iface",
        metavar="INTERFACE",
        help="with --no-bluetooth: accept data from this interface only",
    )
    up.add_argument("--gpsd", default="gpsd", help=argparse.SUPPRESS)

    doctor = commands.add_parser("doctor", help="check what is missing, without changing anything")
    _add_common(doctor)

    setup = commands.add_parser(
        "setup", help="install the bnep* network and the firewalld zone (with sudo, once)"
    )
    setup.add_argument(
        "--port", type=_port, default=net.DEFAULT_PORT, help="the gpsdRelay UDP port to let in"
    )
    setup.add_argument("--no-firewall", action="store_true", help="leave firewalld alone")
    setup.add_argument("--remove", action="store_true", help="remove what setup installed")
    setup.add_argument("--dry-run", action="store_true", help="show what it would do, and stop")

    status = commands.add_parser("status", help="how the running asterpipe up is doing")
    status.add_argument("--json", action="store_true", help="the full status, as JSON")

    phone = commands.add_parser("phone", help="how to set up gpsdRelay on the phone")
    phone.add_argument("--tcp", action="store_true", help="for TCP mode")
    phone.add_argument("--port", type=_port, default=net.DEFAULT_PORT)
    return parser


def _status(args) -> int:
    style = Style.of(sys.stdout)
    status = runtime.read_status()
    if status is None:
        print(style.paint("asterpipe up is not running.", "yellow"))
        return 1
    if args.json:
        print(json.dumps(status, ensure_ascii=False, indent=2))
        return 0
    feed, fix, link = status["feed"], status["fix"], status["link"]
    print(f"{style.paint('asterpipe up', 'bold')} (pid {status['pid']}), {status['updated']}")
    parts = status.get("parts")
    if parts:
        separator = style.paint(" · ", "dim")
        print("  " + separator.join(style.level(text, level) for text, level in parts))
    else:
        print(f"  {status['line']}")
    if status.get("phone"):
        print(f"  Phone: {status['phone']['name']} ({status['phone']['address']})")
    if link.get("interface"):
        print(f"  Link: {link['interface']} {link.get('ipv4') or 'no IP'}")
    print(
        f"  NMEA: {feed['sentences']} sentences, {feed['rate']}/s; "
        f"{feed['bad_checksum'] + feed['malformed']} invalid, "
        f"{feed['foreign']} from another network"
    )
    if fix["count"]:
        position = f"{fix['lat']:.6f}, {fix['lon']:.6f}" if fix["lat"] is not None else "?"
        print(f"  Last fix: {position} at {fix['time']} ({fix['count']} in total)")
    positions = status.get("positions") or {}
    timing = []
    if positions.get("interval_s") is not None:
        timing.append(f"one every {positions['interval_s']:.1f} s")
    if positions.get("lag_s") is not None:
        most = positions.get("lag_max_s")
        up_to = f", up to {most:.1f} s" if most is not None else ""
        timing.append(
            f"{positions['lag_s']:.2f} s after their GNSS time "
            f"(median of {positions['lag_samples']}{up_to})"
        )
    if timing:
        print(f"  Positions: {', '.join(timing)}")
    print(f"  gpsd: 127.0.0.1:{status['gpsd_port']}")
    if status.get("log"):
        print(f"  Log: {status['log']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "up":
        if args.iface and not args.no_bluetooth:
            parser.error(
                "--iface goes with --no-bluetooth: with Bluetooth, the PAN is the interface"
            )
        if args.tcp and args.no_bluetooth and not args.phone_ip:
            parser.error("--tcp with --no-bluetooth needs --phone-ip")
        from asterpipe import up

        return up.run(args)
    if args.command == "doctor":
        from asterpipe import doctor

        return doctor.run(args)
    if args.command == "setup":
        from asterpipe import system_setup

        return system_setup.run(args)
    if args.command == "status":
        return _status(args)
    print(texts.phone_setup(tcp=args.tcp, port=args.port, style=Style.of(sys.stdout)))
    return 0
