"""asterpipe doctor: check what is missing, without changing anything and without root."""

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass

from asterpipe import bluez, clock, net, runtime, system_setup, texts
from asterpipe.gpsd import STOP_SYSTEM_GPSD, find_gpsd, install_step
from asterpipe.style import Style

OK, WARN, FAIL, NOTE = "✓", "!", "✗", "·"
MARK_STYLES = {
    OK: ("green", "bold"),
    WARN: ("yellow", "bold"),
    FAIL: ("red", "bold"),
    NOTE: ("dim",),
}
TITLE_STYLES = {FAIL: ("bold",), NOTE: ("dim",)}

STALE = 5.0  # seconds without NMEA, or without a position, before calling it stale
SPARSE = 2.0  # seconds between positions above which the track gets sparse
LATE = 2.0  # seconds of lag above which matching by "received" is far off
BURSTS = 2.0  # seconds between the least and the most late of the recent positions


@dataclass(frozen=True)
class Item:
    level: str
    title: str
    detail: str | None = None  # why, or what was found
    step: str | None = None  # what to do: it goes to the next steps, once


class Report:
    def __init__(self) -> None:
        self.items: list[Item] = []

    def add(
        self, level: str, title: str, detail: str | None = None, *, step: str | None = None
    ) -> None:
        self.items.append(Item(level, title, detail, step))

    @property
    def failed(self) -> bool:
        return any(item.level == FAIL for item in self.items)

    def steps(self) -> list[str]:
        """What to do, in the order of the checks and without repeats."""
        steps: list[str] = []
        for item in self.items:
            if item.step and item.step not in steps:
                steps.append(item.step)
        return steps

    def render(self, style: Style) -> str:
        lines = []
        for item in self.items:
            mark = style.paint(item.level, *MARK_STYLES[item.level])
            lines.append(f"  {mark} {style.text(item.title, *TITLE_STYLES.get(item.level, ()))}")
            if item.detail:
                lines.extend(f"      {style.text(line)}" for line in item.detail.splitlines())
        return "\n".join(lines)

    def render_steps(self, style: Style) -> str:
        lines = [style.paint("Next steps:", "bold")]
        for number, step in enumerate(self.steps(), 1):
            first, *rest = step.splitlines()
            lines.append(f"  {number}. {style.text(first)}")
            lines.extend(f"     {style.text(line)}" for line in rest)
        return "\n".join(lines)


def _bluetooth(report: Report, args) -> None:
    if not net.unit_active("bluetooth.service"):
        report.add(
            FAIL,
            "The bluetooth service is not active.",
            step="Start the bluetooth service:\n`sudo systemctl enable --now bluetooth`",
        )
        return
    try:
        bus = bluez.Bus()
    except OSError as error:
        report.add(FAIL, f"Cannot open the system bus: {error}")
        return
    try:
        objects = bus.objects()
    except bluez.BluezError as error:
        report.add(FAIL, f"BlueZ does not answer: {error}")
        return
    finally:
        bus.close()
    adapters = bluez.adapters_from(objects)
    if not adapters:
        report.add(FAIL, "There is no Bluetooth adapter.")
        return
    for adapter in adapters:
        if adapter.powered:
            report.add(OK, f"Bluetooth adapter {adapter.name} is on.")
        else:
            report.add(WARN, f"Bluetooth adapter {adapter.name} is off: asterpipe up turns it on.")
    _phone(report, bluez.devices_from(objects), args.phone)


def _phone(report: Report, devices: list[bluez.Device], wanted: str | None) -> None:
    try:
        phone = bluez.choose_phone(devices, wanted)
    except bluez.ChoiceError as error:
        headline, _, rest = error.problem.partition("\n")
        report.add(FAIL, headline, rest or None, step=error.fix)
        return
    state = f"PAN open on {phone.pan_interface}" if phone.pan_connected else "PAN closed"
    report.add(OK, f"Phone: {phone.label}, offers a network over Bluetooth (NAP). {state}.")


def _gpsd(report: Report, args, running: dict | None) -> None:
    binary = find_gpsd()
    if binary is None:
        report.add(FAIL, "gpsd is not installed.", step=install_step())
    else:
        try:
            done = subprocess.run([binary, "-V"], capture_output=True, text=True, timeout=5)
            # "/usr/bin/gpsd: 3.28 (revision 3.28)": we print the path ourselves.
            version = (done.stdout.strip() or done.stderr.strip()).rpartition(": ")[2]
        except (OSError, subprocess.TimeoutExpired):
            version = "(unknown version)"
        report.add(OK, f"gpsd {version}, at {binary}.")

    ours = running is not None and running.get("gpsd_port") == args.gpsd_port
    if ours:
        report.add(OK, f"127.0.0.1:{args.gpsd_port} is in use by the running asterpipe up.")
    elif net.tcp_port_free(args.gpsd_port):
        report.add(OK, f"gpsd port free: 127.0.0.1:{args.gpsd_port}.")
    else:
        system = [unit for unit in ("gpsd.socket", "gpsd.service") if net.unit_active(unit)]
        if system:
            report.add(
                FAIL,
                f"gpsd port {args.gpsd_port} is taken by the system gpsd ({', '.join(system)}).",
                step="Stop the system gpsd, now and at boot, or use another port with "
                f"`--gpsd-port`:\n`{STOP_SYSTEM_GPSD}`",
            )
        else:
            report.add(
                FAIL,
                f"gpsd port {args.gpsd_port} is taken.",
                step="Use another port for gpsd, with `--gpsd-port`.",
            )

    if args.tcp:
        return
    if running is not None and running.get("mode") == "udp" and running.get("port") == args.port:
        report.add(OK, f"UDP {args.port} is in use by the running asterpipe up.")
    elif net.udp_port_free(args.port):
        report.add(OK, f"UDP {args.port} is free to receive from gpsdRelay.")
    else:
        report.add(
            FAIL,
            f"UDP {args.port} is taken.",
            "Is another program listening there?",
            step="Use another port with `--port`, and the same one in gpsdRelay.",
        )


def _setup_step(args) -> str:
    """What `asterpipe setup` fixes: the same step for every check that needs it."""
    settings = "network settings" if args.tcp else "network and firewall settings"
    return f"Install the {settings}:\n`{system_setup.sudo_setup(args.port, firewall=not args.tcp)}`"


def _network(report: Report, args, running: dict | None) -> None:
    renamed = net.renamed_pan()
    if renamed is not None:
        close = (
            "Stop `asterpipe up` with Ctrl+C now, which closes it. Start it again once the "
            "steps below are done."
            if running
            else "Turn off Bluetooth tethering on the phone now, which closes it."
        )
        report.add(
            FAIL,
            f"udev renamed the phone's network to {renamed}: asterpipe's network and "
            "firewall settings do not apply to it.",
            "Until it is closed, the laptop's traffic may go out through the phone.",
            step=texts.wrap(close),
        )

    networkd = net.unit_active("systemd-networkd.service")
    current = system_setup.network_file_current()
    path = net.NETWORK_FILE
    if current is None:
        if networkd:
            report.add(
                FAIL,
                f"{path} is missing: without it, bnep0 gets no address from the phone.",
                step=_setup_step(args),
            )
        elif net.unit_active("NetworkManager.service"):
            report.add(
                WARN,
                "NetworkManager manages the network: asterpipe is not tested with it.",
                "It has to give bnep0 an address over DHCP, without a default route.",
            )
        else:
            report.add(FAIL, "Nothing will give bnep0 an address: systemd-networkd is not active.")
    elif current is False:
        report.add(WARN, f"{path} is from another version of asterpipe.", step=_setup_step(args))
    elif networkd:
        report.add(OK, "systemd-networkd gives bnep* an address (no default route, DNS or IPv6).")
    else:
        report.add(WARN, f"{path} is in place, but systemd-networkd is not active.")

    link = system_setup.link_file_current()
    if link is None:
        report.add(
            FAIL,
            f"{net.LINK_FILE} is missing: udev may rename bnep0, and then none of these "
            "settings apply to it.",
            step=_setup_step(args),
        )
    elif link is False:
        report.add(
            WARN, f"{net.LINK_FILE} is from another version of asterpipe.", step=_setup_step(args)
        )
    else:
        report.add(OK, "udev keeps the name bnep* for the phone's network.")

    interface = _pan_interface(running)
    if renamed is None and networkd and net.ifindex_of(interface) is not None:
        _pan_network(report, interface, file_present=current is not None)


def _pan_interface(running: dict | None) -> str:
    """The PAN's interface: the one asterpipe up is using, or else bnep0."""
    link = (running or {}).get("link") or {}
    interface = link.get("interface")
    return interface if link.get("bluetooth") and isinstance(interface, str) else net.ZONE_INTERFACE


def _pan_network(report: Report, interface: str, file_present: bool) -> None:
    """Whether systemd-networkd really applies asterpipe's file to the PAN that is up."""
    address = net.ipv4_of(interface)
    got = ""
    if address is not None:
        server = net.dhcp_server_of(interface)
        got = f", {address[0]}/{address[1]}" + (f" from the phone ({server})" if server else "")
    link = net.networkd_link(interface)
    if link is None:
        if address is not None:
            report.add(OK, f"{interface} is up{got}.")
        return
    state, network_file = link
    if network_file is not None and network_file != str(net.NETWORK_FILE):
        report.add(
            FAIL,
            f"{interface} is configured by {network_file}, not by asterpipe's file.",
            "That file sorts first and matches it: the laptop's traffic may go out through "
            "the phone.",
            step=f"Narrow the [Match] of {network_file} so that it leaves bnep* alone.",
        )
    elif state == "configured":
        report.add(OK, f"systemd-networkd configured {interface}{got}.")
    elif state == "configuring":
        report.add(
            WARN,
            f"systemd-networkd is configuring {interface}: the phone's DHCP has not answered yet.",
        )
    elif state == "unmanaged":
        if file_present:  # without the file, its absence is already reported, with its fix
            report.add(
                FAIL,
                f"systemd-networkd does not manage {interface}, although asterpipe's file "
                "is in place.",
                step="Reload systemd-networkd:\n`sudo networkctl reload`",
            )
    elif state == "failed":
        report.add(
            FAIL,
            f"systemd-networkd failed to configure {interface}.",
            step=f"See why:\n`networkctl status {interface}`",
        )
    else:
        report.add(WARN, f"systemd-networkd reports {interface} as {state}.")


def _firewall(report: Report, args) -> None:
    if args.tcp:
        report.add(OK, "Firewall: TCP mode needs nothing opened.")
        return
    if not net.unit_active("firewalld.service"):
        others = [
            unit
            for unit in ("nftables.service", "iptables.service", "ufw.service")
            if net.unit_active(unit)
        ]
        if others:
            report.add(
                WARN,
                f"A firewall that asterpipe does not configure is active ({', '.join(others)}).",
                f"It has to let UDP {args.port} in on bnep0.",
            )
        else:
            report.add(OK, "No active firewall.")
        return
    settings = net.zone_file_settings()
    if settings is None:
        report.add(
            FAIL,
            f'firewalld is active and the zone "{net.ZONE}" is missing: it would reject '
            f"UDP {args.port} on bnep0.",
            step=_setup_step(args),
        )
        return
    ports, interfaces = settings
    problems = []
    if f"{args.port}/udp" not in ports:
        opened = ", ".join(sorted(ports)) or "nothing"
        problems.append(f"It does not let UDP {args.port} in (it opens {opened}).")
    if net.ZONE_INTERFACE not in interfaces:
        problems.append(f"{net.ZONE_INTERFACE} is not in the zone.")
    if problems:
        report.add(
            FAIL,
            f'The firewalld zone "{net.ZONE}" is incomplete.',
            "\n".join(problems),
            step=_setup_step(args),
        )
        return
    if net.firewalld_zone_of(net.ZONE_INTERFACE) != net.ZONE:
        report.add(
            WARN,
            f'The firewalld zone "{net.ZONE}" is saved but not applied.',
            step="Apply the saved firewall settings:\n`sudo firewall-cmd --reload`",
        )
        return
    report.add(
        OK,
        f'firewalld: {net.ZONE_INTERFACE} is in the zone "{net.ZONE}", '
        f"which lets UDP {args.port} in.",
    )


def _clock(report: Report) -> bool | None:
    synchronized = clock.synchronized()
    if synchronized:
        report.add(OK, "Clock synchronized: the laptop's times line up with GNSS time.")
    elif synchronized is False:
        report.add(
            WARN,
            "The clock is not synchronized.",
            "Enodia's times and the log's \"received\" come from this same clock, so they\n"
            'still match each other; only the GNSS "time" will not line up with them.',
        )
    else:
        report.add(WARN, "Could not tell whether the clock is synchronized.")
    return synchronized


def _phone_command(running: dict) -> str:
    command = "asterpipe phone"
    if running.get("mode") == "tcp":
        command += " --tcp"
    if running.get("port", net.DEFAULT_PORT) != net.DEFAULT_PORT:
        command += f" --port {running['port']}"
    return command


def _live(report: Report, running: dict | None, synchronized: bool | None) -> None:
    """What only a running asterpipe up can show: whether data and positions arrive, and when."""
    if running is None:
        report.add(NOTE, "NMEA, fix and timing are checked while `asterpipe up` is running.")
        return
    link = running.get("link") or {}
    if link.get("bluetooth") and not link.get("up"):
        report.add(
            FAIL,
            "asterpipe up is not connected to the phone over Bluetooth; it keeps trying.",
            step=texts.wrap(
                texts.tethering("Keep the phone nearby, and turn on its Bluetooth tethering:")
            ),
        )
        return
    if link.get("bluetooth") and not link.get("ipv4"):
        return  # the PAN has no address yet: the network checks above say why
    if link.get("tcp") is False:
        report.add(
            FAIL,
            "asterpipe up is not connected to gpsdRelay over TCP; it keeps trying.",
            step=f'Check that gpsdRelay runs as "TCP Server": `{_phone_command(running)}`',
        )
        return
    if _nmea(report, running):
        positions = running.get("positions") or {}
        _fix(report, running.get("fix") or {}, positions)
        _timing(report, positions, synchronized)


def _broadcast_choice(running: dict) -> str:
    """Which entry of "Select broadcast" to pick: the one on the PAN's network."""
    ipv4 = (running.get("link") or {}).get("ipv4")
    if isinstance(ipv4, str) and "/" in ipv4:
        address, prefix = ipv4.split("/", 1)
        return f"the interface with {net.broadcast_of(address, int(prefix))} (usually bt-pan)"
    return "the tethering interface (usually bt-pan)"


def _nmea(report: Report, running: dict) -> bool:
    feed = running.get("feed") or {}
    age = feed.get("last_age_s")
    if age is None and feed.get("foreign"):
        report.add(
            FAIL,
            "NMEA arrives over another network, not Bluetooth, and is dropped.",
            step=texts.wrap(
                f'In gpsdRelay, pick {_broadcast_choice(running)} in "Select broadcast", and '
                "restart the service."
            ),
        )
    elif age is None:
        report.add(
            FAIL,
            "No NMEA from the phone yet.",
            step=f"Check gpsdRelay against `{_phone_command(running)}`, and restart its service.",
        )
    elif age > STALE:
        report.add(
            FAIL,
            f"No NMEA for {age:.0f} s: the phone stopped sending it.",
            step="On the phone, check that location is on and that gpsdRelay is still running.",
        )
    else:
        invalid = feed.get("bad_checksum", 0) + feed.get("malformed", 0)
        report.add(
            OK,
            f"NMEA from the phone: {feed.get('rate', 0):.1f} sentences/s, "
            f"the last one {age:.1f} s ago.",
            f"{invalid} invalid (bad checksum or malformed)." if invalid else None,
        )
        return True
    return False


def _fix(report: Report, fix: dict, positions: dict) -> None:
    since = positions.get("last_age_s")
    if not fix.get("count"):
        report.add(
            WARN,
            "No fix yet: the phone needs to see the sky, and outdoors that can take a couple "
            "of minutes.",
        )
        return
    if fix.get("mode", 0) < 2 or since is None or since > STALE:
        lost = f" for {since:.0f} s" if since is not None else ""
        report.add(WARN, f"No fix{lost}: the phone sends data, but without a position.")
        return
    parts = []
    if fix.get("used") is not None:
        parts.append(f"{fix['used']}" + (f"/{fix['seen']}" if fix.get("seen") else "") + " sat")
    if isinstance(fix.get("eph"), int | float):
        parts.append(f"±{fix['eph']:.0f} m")
    interval = positions.get("interval_s")
    if interval is not None:
        parts.append(f"a position every {interval:.1f} s")
    parts.append(f"the last one {since:.1f} s ago")
    sparse = interval is not None and interval > SPARSE
    report.add(
        WARN if sparse else OK,
        f"Fix {fix['mode']}D: {', '.join(parts)}.",
        "Positions this far apart make a sparse track." if sparse else None,
    )


def _timing(report: Report, positions: dict, synchronized: bool | None) -> None:
    lag, samples = positions.get("lag_s"), positions.get("lag_samples", 0)
    if lag is None:
        return
    if synchronized is not True:
        report.add(
            WARN,
            f"Positions arrive {lag:.2f} s after their GNSS time (median of {samples}).",
            "The clock is not synchronized, so that includes its error.",
        )
    elif lag < -0.5:
        report.add(
            WARN,
            f"Positions arrive {-lag:.2f} s before their GNSS time (median of {samples}).",
            "The laptop's clock, or the phone's GNSS time, is off.",
        )
    else:
        least, most = positions.get("lag_min_s"), positions.get("lag_max_s")
        if least is not None and most is not None and most - least > BURSTS:
            report.add(
                WARN,
                f"Positions arrive in bursts: up to {most:.1f} s after their GNSS time "
                f"(median {lag:.1f} s, of the last {samples}).",
                texts.wrap(
                    "The phone holds them back and then sends them together, as Android does "
                    'to save battery. Lined up by "time", they are on time; by "received", up '
                    f"to {most:.1f} s late."
                ),
                step=texts.wrap(texts.BATTERY),
            )
            return
        report.add(
            WARN if lag > LATE else OK,
            f"Positions arrive {lag:.2f} s after their GNSS time (median of {samples}).",
            f'Lined up by "received", they are {lag:.2f} s late; by "time", they are on time.',
        )


def run(args) -> int:
    report = Report()
    running = runtime.read_status()
    if running is not None:
        report.add(OK, f"asterpipe up is running (pid {running['pid']}).")
    _bluetooth(report, args)
    _gpsd(report, args, running)
    _network(report, args, running)
    _firewall(report, args)
    synchronized = _clock(report)
    _live(report, running, synchronized)
    style = Style.of(sys.stdout)
    print(style.paint("asterpipe doctor", "bold") + "\n")
    print(report.render(style))
    steps = report.steps()
    if report.failed:
        print("\n" + style.paint("Anything marked ✗ keeps it from working.", "red", "bold"))
    elif steps:
        print("\n" + style.paint("Nothing is marked ✗, but see the next steps.", "yellow", "bold"))
    else:
        print("\n" + style.paint("Ready to go.", "green", "bold"))
    if steps:
        print("\n" + report.render_steps(style))
    return 1 if report.failed else 0
