"""
asterpipe up: hold the PAN to the phone open, receive its NMEA, forward it to
a gpsd of our own, and show how it is all going, until Ctrl+C.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import select
import signal
import socket
import statistics
import time
from collections import deque
from dataclasses import asdict, dataclass, field

from asterpipe import __version__, bluez, clock, net, runtime, system_setup, texts
from asterpipe.console import SEPARATOR, Console
from asterpipe.feed import FeedStats, TcpFeed, UdpFeed
from asterpipe.gpsd import STOP_SYSTEM_GPSD, GpsdProcess, GpsdWatcher, find_gpsd, install_step
from asterpipe.style import ERROR, GOOD, INFO, QUIET, STRONG, WARN

SILENCE = 12.0  # seconds without data, with the link up, before explaining what to check
NO_FIX = 90.0  # seconds with data but no fix before saying so
FIX_LOST = 10.0  # seconds without a fix, after having one, before saying so
NO_IP = 15.0  # seconds with the PAN up and no address before saying so
POSITION_SAMPLES = 60  # recent positions behind the rate and the lag: a minute at 1 Hz
RESTART = 60.0  # a GNSS time this far behind the last one starts over: not a repeat
CLOCK_EVERY = 60.0  # seconds between the clock's entries in the log


class Stop(Exception):
    """SIGTERM or SIGHUP: shut down in order, as with Ctrl+C."""


class SetupError(RuntimeError):
    """Something keeps it from starting or going on; the message says what, and what to do."""


def _duration(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.0f} s"
    minutes = round(seconds / 60)
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60} h {minutes % 60:02d} min"


def local_stamp() -> str:
    """Local time with milliseconds and its offset, like Enodia's `time` but finer."""
    return dt.datetime.now().astimezone().isoformat(timespec="milliseconds")


@dataclass
class Fix:
    mode: int = 0  # gpsd's: 0 unknown, 1 no fix, 2 2D fix, 3 3D fix
    lat: float | None = None
    lon: float | None = None
    eph: float | None = None
    time: str | None = None
    used: int | None = None
    seen: int | None = None
    count: int = 0  # TPV reports with a fix


def _seconds(gnss_time: object) -> float | None:
    """A position's GNSS time, as gpsd writes it, in seconds since the epoch."""
    if not isinstance(gnss_time, str):
        return None
    try:
        when = dt.datetime.fromisoformat(gnss_time)
    except ValueError:
        return None
    return None if when.tzinfo is None else when.timestamp()


@dataclass
class Positions:
    """
    The last POSITION_SAMPLES positions with a fix, one per GNSS epoch: how often the phone
    makes them, by their GNSS time, and how late they arrive, by the laptop's clock. gpsd
    reports an epoch more than once (after RMC, and again after GGA), so only its first
    report counts. Medians, so that a gap or a slow one does not skew them; and the range of
    the lag, which shows the bursts in which Android sends the NMEA when it saves battery.
    """

    last_at: float | None = None  # monotonic, when the last new position arrived
    last_time: float | None = None  # its GNSS time
    intervals: deque = field(default_factory=lambda: deque(maxlen=POSITION_SAMPLES))
    lags: deque = field(default_factory=lambda: deque(maxlen=POSITION_SAMPLES))

    def add(self, now: float, wall: float, gnss_time: object) -> None:
        when = _seconds(gnss_time)
        if when is None:
            return
        if self.last_time is not None:
            if when > self.last_time:
                self.intervals.append(when - self.last_time)
            elif self.last_time - when < RESTART:
                return  # an epoch already counted
        self.last_at, self.last_time = now, when
        self.lags.append(wall - when)

    def interval(self) -> float | None:
        return statistics.median(self.intervals) if self.intervals else None

    def lag(self) -> float | None:
        return statistics.median(self.lags) if self.lags else None

    def lag_range(self) -> tuple[float, float] | tuple[None, None]:
        return (min(self.lags), max(self.lags)) if self.lags else (None, None)


def _rounded(value: float | None, digits: int = 2) -> float | None:
    return None if value is None else round(value, digits)


class Session:
    def __init__(self, args, console: Console) -> None:
        self.args = args
        self.console = console
        self.bluetooth = not args.no_bluetooth
        self.started = time.monotonic()
        self.stats = FeedStats()
        self.fix = Fix()
        self.positions = Positions()

        self.bus: bluez.Bus | None = None
        self.pan: bluez.PanLink | None = None
        self.pan_up = False
        self.pan_since = 0.0
        self.pan_failures = 0
        self.last_pan_error = ""
        self.next_pan_attempt = 0.0
        self.next_pan_check = 0.0
        self.state_errors = 0

        self.interface: str | None = None if self.bluetooth else args.iface
        self.address: tuple[str, int] | None = None
        self.address_since: float | None = None
        self.ifindex: int | None = None
        self.next_address_check = 0.0
        self.warned_no_ip = False

        self.udp: UdpFeed | None = None
        self.tcp: TcpFeed | None = None
        self.last_tcp_error = ""
        self.warned_no_host = False
        self.forward = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

        self.gpsd: GpsdProcess | None = None
        self.watcher = GpsdWatcher(args.gpsd_port)
        self.next_watch_attempt = 0.0
        self.gpsd_restarts = 0

        self.log = None
        self.raw = None
        self.boot_id = clock.boot_id()
        self.clock = clock.ClockWatch()
        self.synchronized: bool | None = True  # until a check says otherwise: nothing to say
        self.next_clock_check = 0.0

        self.first_data_at: float | None = None
        self.silence_warned = False
        self.foreign_warned = False
        self.nofix_warned = False
        self.fix_lost_at: float | None = None
        self.fix_lost_announced = False
        self.next_status_write = 0.0

    # --- start and shutdown --------------------------------------------------

    def run(self) -> int:
        previous = {
            sig: signal.signal(sig, self._on_signal) for sig in (signal.SIGTERM, signal.SIGHUP)
        }
        code = 0
        try:
            self._prepare()
            self._loop()
        except (KeyboardInterrupt, Stop):
            pass
        except SetupError as error:
            self.console.event(str(error), ERROR)
            code = 1
        finally:
            self._cleanup()
            for sig, handler in previous.items():
                signal.signal(sig, handler)
        return code

    @staticmethod
    def _on_signal(signum, _frame) -> None:
        raise Stop(signal.Signals(signum).name)

    def _prepare(self) -> None:
        args = self.args
        binary = find_gpsd(args.gpsd)
        if binary is None:
            raise SetupError(f"gpsd not found. {install_step()}")
        if not net.tcp_port_free(args.gpsd_port):
            raise SetupError(
                f"Port {args.gpsd_port} for gpsd is already in use. By the system gpsd?\n"
                "See: `systemctl status gpsd.socket gpsd`. To stop it, now and at boot: "
                f"`{STOP_SYSTEM_GPSD}`. Or use `--gpsd-port` with another port."
            )
        if args.tcp:
            self.tcp = TcpFeed(args.port, self.stats)
        else:
            self.udp = UdpFeed(args.port, self.stats)
            try:
                self.udp.open()
            except OSError as error:
                raise SetupError(
                    f"Cannot listen on UDP {args.port}: {error.strerror or error}.\n"
                    "Is another asterpipe, or a gpsd, listening there?"
                ) from None

        if self.bluetooth:
            self._choose_phone()

        for name in ("log", "raw"):
            path = getattr(args, name)
            if path is not None:
                try:
                    setattr(self, name, path.open("a", encoding="utf-8"))
                except OSError as error:
                    raise SetupError(f"Cannot write to {path}: {error.strerror}") from None

        log_path = runtime.gpsd_log_path()
        log_path.write_bytes(b"")
        gpsd = GpsdProcess(binary, args.gpsd_port, net.free_udp_port(), log_path)
        self._start_gpsd(gpsd)
        self.gpsd = gpsd  # only now: if it did not start, there is nothing to sum up on exit

        mode = "TCP" if args.tcp else "UDP (broadcast)"
        self.console.event(
            f"asterpipe {__version__} · gpsdRelay over {mode}, port {args.port} · "
            f"gpsd on 127.0.0.1:{args.gpsd_port}",
            STRONG,
        )
        if self.pan is not None:
            self.console.event(f"Phone: {self.pan.phone.label}")
        for label, path in (("Position log", args.log), ("NMEA log", args.raw)):
            if path is not None:
                self.console.event(f"{label}: {path}")

    def _choose_phone(self) -> None:
        try:
            self.bus = bluez.Bus()
            objects = self.bus.objects()
        except (OSError, bluez.BluezError) as error:
            raise SetupError(
                f"Cannot talk to BlueZ: {error}\n"
                "Is it running? `sudo systemctl enable --now bluetooth`"
            ) from None
        if not bluez.adapters_from(objects):
            raise SetupError("There is no Bluetooth adapter.")
        try:
            phone = bluez.choose_phone(bluez.devices_from(objects), self.args.phone)
        except bluez.ChoiceError as error:
            raise SetupError(str(error)) from None
        try:
            if bluez.ensure_powered(self.bus, phone.adapter):
                self.console.event("Turned the Bluetooth adapter on.")
        except bluez.BluezError as error:
            raise SetupError(
                f"Cannot turn Bluetooth on: {error}\nIf it is blocked: `rfkill unblock bluetooth`"
            ) from None
        self.pan = bluez.PanLink(self.bus, phone)

    def _cleanup(self) -> None:
        # So that a second signal cannot leave the PAN or gpsd half closed: this takes seconds.
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, signal.SIG_IGN)
        self.console.close()
        try:
            # The steps run in reverse order, and every one runs even if another fails.
            with contextlib.ExitStack() as steps:
                steps.callback(self._summary)
                steps.callback(runtime.clear_status)
                steps.callback(self._close_files)
                if self.gpsd is not None:
                    steps.callback(self._log_clock)
                if self.gpsd is not None:
                    steps.callback(self.gpsd.stop)
                steps.callback(self._close_pan)
        finally:
            signal.signal(signal.SIGINT, signal.default_int_handler)

    def _close_pan(self) -> None:
        if self.pan is not None and self.pan.owned:
            self.pan.disconnect()
            self.console.event("Bluetooth: closed the PAN.")
        if self.bus is not None:
            self.bus.close()

    def _close_files(self) -> None:
        self.watcher.close()
        for feed in (self.udp, self.tcp):
            if feed is not None:
                feed.close()
        self.forward.close()
        for handle in (self.log, self.raw):
            if handle is not None:
                handle.close()

    def _summary(self) -> None:
        if self.gpsd is None:
            return  # it never started: the error has already been shown
        summary = (
            f"Done, after {_duration(time.monotonic() - self.started)}: "
            f"{self.stats.sentences} NMEA sentences, {self.fix.count} positions with a fix."
        )
        if self.args.log is not None:
            summary += f" Saved in {self.args.log}."
        self.console.event(summary, STRONG)

    # --- the loop ------------------------------------------------------------

    def _loop(self) -> None:
        while True:
            now = time.monotonic()
            self._tick_bluetooth(now)
            self._tick_address(now)
            self._tick_tcp(now)
            self._tick_gpsd(now)
            self._tick_clock(now)
            self._tick_hints(now)
            self._show(now)
            readable = [
                sock
                for sock in (
                    self.udp.sock if self.udp else None,
                    self.tcp.sock if self.tcp else None,
                    self.watcher.sock,
                )
                if sock is not None
            ]
            ready, _, _ = select.select(readable, [], [], 0.25)
            now = time.monotonic()
            for sock in ready:
                if self.udp is not None and sock is self.udp.sock:
                    self._forward(self.udp.receive(now, self._accepted_ifindex()), now)
                elif self.tcp is not None and sock is self.tcp.sock:
                    sentences, closed = self.tcp.receive(now)
                    self._forward(sentences, now)
                    if closed:
                        self.console.event(
                            "gpsdRelay closed the TCP connection; reconnecting.", WARN
                        )
                elif sock is self.watcher.sock:
                    for report in self.watcher.read():
                        self._on_report(report, now)

    def _accepted_ifindex(self) -> int | None:
        """The interface datagrams are accepted from: None means any, -1 none."""
        if self.bluetooth:
            return self.ifindex if self.pan_up and self.ifindex is not None else -1
        if self.interface:
            return self.ifindex if self.ifindex is not None else -1
        return None

    # --- Bluetooth -----------------------------------------------------------

    def _tick_bluetooth(self, now: float) -> None:
        if self.pan is None:
            return
        if self.pan_up:
            if now < self.next_pan_check:
                return
            self.next_pan_check = now + 2.0
            try:
                connected, interface = self.pan.state()
                self.state_errors = 0
            except bluez.BluezError:
                # BlueZ busy or slow: three in a row (six seconds) do count as a drop.
                self.state_errors += 1
                connected, interface = self.state_errors < 3, self.interface
            except OSError:
                self._reopen_bus()
                connected, interface = False, None
            if not connected:
                self.state_errors = 0
                self._pan_lost(now)
            elif interface and interface != self.interface:
                self._set_interface(interface)
            return
        if now < self.next_pan_attempt:
            return
        try:
            connected, interface = self.pan.state()
            adopted = connected and interface is not None and not self.pan.owned
            if not (connected and interface):
                if self.pan_failures == 0:
                    self.console.event(f"Connecting to {self.pan.phone.name} over Bluetooth…")
                interface = self.pan.connect()
        except bluez.BluezError as error:
            self._pan_failed(now, error)
            return
        except OSError as error:
            self._reopen_bus()
            self._pan_failed(now, bluez.BluezError("D-Bus", str(error)))
            return
        self._pan_established(now, interface, adopted)

    def _pan_established(self, now: float, interface: str, adopted: bool) -> None:
        self.pan_up = True
        self.pan_since = now
        self.pan_failures = 0
        self.last_pan_error = ""
        self.next_pan_check = now + 2.0
        self._set_interface(interface)
        assert self.pan is not None  # Bluetooth mode: _choose_phone() made it before the loop
        text = f"Bluetooth connected: {self.pan.phone.name} → {interface}"
        if adopted:
            text += " (another process had already opened it; using it as it is)"
        self.console.event(text, GOOD)

    def _pan_failed(self, now: float, error: bluez.BluezError) -> None:
        self.pan_failures += 1
        delay = min(3 * 2 ** min(self.pan_failures - 1, 4), 30)
        text = str(error)
        if text != self.last_pan_error or self.pan_failures % 10 == 0:
            self.console.event(
                f"Cannot connect, still trying: {text}\n{bluez.connect_hint(error)}", WARN
            )
        self.last_pan_error = text
        self.next_pan_attempt = now + delay

    def _pan_lost(self, now: float) -> None:
        assert self.pan is not None  # Bluetooth mode: _choose_phone() made it before the loop
        self.pan_up = False
        self.console.event(
            f"Bluetooth disconnected from {self.pan.phone.name}. Reconnecting…", WARN
        )
        self.interface = None
        self.address = None
        self.address_since = None
        self.ifindex = None
        if self.tcp is not None:
            self.tcp.close(now)
        self.next_pan_attempt = now + 2.0
        self.silence_warned = False

    def _set_interface(self, interface: str) -> None:
        self.interface = interface
        self.address = None
        self.address_since = None
        self.ifindex = net.ifindex_of(interface)
        self.next_address_check = 0.0
        self.warned_no_ip = False

    def _reopen_bus(self) -> None:
        if self.bus is not None:
            try:
                self.bus.close()
            except OSError:
                pass
        try:
            self.bus = bluez.Bus()
        except OSError:
            return
        assert self.pan is not None  # Bluetooth mode: _choose_phone() made it before the loop
        self.pan.bus = self.bus
        self.pan.owned = False  # the PAN belonged to the old connection, and went with it

    # --- IP address ----------------------------------------------------------

    def _tick_address(self, now: float) -> None:
        if not self.interface or now < self.next_address_check:
            return
        self.next_address_check = now + (1.0 if self.address is None else 3.0)
        self.ifindex = net.ifindex_of(self.interface)
        if self.bluetooth and self.pan_up and self.ifindex is None:
            self._check_renamed()
        current = net.ipv4_of(self.interface)
        if current != self.address:
            if current is not None:
                text = f"IP {current[0]}/{current[1]} on {self.interface}"
                # Only now is the phone's end of the PAN up with its address, so only now can
                # gpsdRelay list it in "Select broadcast" and resolve where to send.
                if self.bluetooth and not self.args.tcp and self.first_data_at is None:
                    text += "\n" + texts.start_relay(net.broadcast_of(*current))
                self.console.event(text, GOOD)
                self.address_since = now
                if self.bluetooth:
                    self._check_network_file()
            elif self.address is not None:
                self.console.event(f"{self.interface} lost its IP address.", WARN)
                self.address_since = None
            self.address = current
        if (
            self.bluetooth
            and self.pan_up
            and self.address is None
            and not self.warned_no_ip
            and now - self.pan_since > NO_IP
        ):
            self.warned_no_ip = True
            self.console.event(
                f"{self.interface} gets no IP address from the phone.\n{self._no_ip_hint()}",
                WARN,
            )

    def _check_renamed(self) -> None:
        # udev may rename bnep0 after the adapter's USB path (enp0s20f0u10, say). Then neither
        # asterpipe's network file nor its firewall zone applies to it, and a generic
        # .network file (en*) may route the laptop's traffic through the phone: close it.
        renamed = net.renamed_pan()
        if renamed is None:
            return
        if system_setup.link_file_current() is None:
            setup = system_setup.sudo_setup(self.args.port, firewall=not self.args.tcp)
            fix = (
                "Install the settings again: they now keep the name.\n"
                f"`{setup}`\nThen start `asterpipe up` again."
            )
        else:
            fix = texts.wrap(
                f"Something renamed it despite {net.LINK_FILE}: "
                f"`udevadm info /sys/class/net/{renamed}` names the .link file that did "
                "(ID_NET_LINK_FILE)."
            )
        assert self.pan is not None  # only called in Bluetooth mode, with the PAN up
        closing = "Closing it." if self.pan.owned else "Close it: asterpipe did not open it."
        explanation = texts.wrap(
            "asterpipe's network and firewall settings do not apply to that name, and the "
            "laptop's traffic could go out through the phone."
        )
        raise SetupError(
            f"udev renamed {self.interface} to {renamed}. {closing}\n{explanation}\n{fix}"
        )

    def _check_network_file(self) -> None:
        # A .network file that sorts before ours and matches bnep* takes the PAN, maybe with
        # a default route through the phone; the address arrives all the same, so say it.
        assert self.interface is not None  # _tick_address() only calls this with one
        link = net.networkd_link(self.interface)
        if link is None or link[1] is None or link[1] == str(net.NETWORK_FILE):
            return
        self.console.event(
            f"{self.interface} is configured by {link[1]}, not by asterpipe's file.\n"
            "The laptop's traffic may go out through the phone: narrow that file's [Match]\n"
            "so that it leaves bnep* alone.",
            WARN,
        )

    def _no_ip_hint(self) -> str:
        if not net.unit_active("systemd-networkd.service"):
            return (
                "systemd-networkd is not active: something has to give "
                f"{self.interface} an address over DHCP."
            )
        if not net.NETWORK_FILE.exists():
            return (
                "The network configuration for bnep* is missing. Run: "
                f"`{system_setup.sudo_setup(self.args.port, firewall=not self.args.tcp)}`"
            )
        assert self.interface is not None  # _tick_address() only calls this with one
        state, network_file = net.networkd_link(self.interface) or (None, None)
        if network_file is not None and network_file != str(net.NETWORK_FILE):
            return (
                f"{self.interface} is configured by {network_file}, not by asterpipe's file: "
                "narrow that file's [Match] so that it leaves bnep* alone."
            )
        if state == "unmanaged":
            return (
                f"systemd-networkd does not manage {self.interface}, although its configuration "
                "is in place. Run: `sudo networkctl reload`"
            )
        return (
            "The configuration is in place, but the phone's DHCP does not answer: is "
            f"tethering still on? Details: `networkctl status {self.interface}`"
        )

    # --- TCP -----------------------------------------------------------------

    def _tick_tcp(self, now: float) -> None:
        tcp = self.tcp
        if tcp is None or tcp.connected or now < tcp.next_attempt:
            return
        if self.bluetooth and (not self.pan_up or self.address is None):
            return
        host = self.args.phone_ip
        if host is None and self.interface:
            host = net.dhcp_server_of(self.interface)
        if host is None:
            if not self.warned_no_host:
                self.warned_no_host = True
                self.console.event(
                    "The phone's IP is unknown: systemd-networkd does not report it. "
                    "Pass it with `--phone-ip`.",
                    WARN,
                )
            tcp.next_attempt = now + 5.0
            return
        error = tcp.try_connect(host, self.interface, now)
        if error is None:
            self.last_tcp_error = ""
            self.console.event(
                f"Connected to gpsdRelay at {host}:{self.args.port}. "
                "Dropping the first second: it is the phone's old backlog.",
                GOOD,
            )
        elif error != self.last_tcp_error:
            self.last_tcp_error = error
            self.console.event(
                f"Cannot connect to gpsdRelay at {host}:{self.args.port}: {error}.\n"
                f'Is it running as "TCP Server", with IPv4 0.0.0.0 and Port {self.args.port}? '
                "Still trying.",
                WARN,
            )

    # --- gpsd ----------------------------------------------------------------

    def _tick_gpsd(self, now: float) -> None:
        gpsd = self.gpsd
        assert gpsd is not None  # _prepare() starts it before the loop that calls this
        code = gpsd.exited()
        if code is not None:
            self.watcher.close()
            self.gpsd_restarts += 1
            tail = "\n".join(gpsd.tail())
            if self.gpsd_restarts > 5:
                raise SetupError(
                    f"gpsd keeps exiting (code {code}). Its log: {gpsd.log_path}\n{tail}"
                )
            self.console.event(f"gpsd exited (code {code}); starting it again.\n{tail}", WARN)
            self._start_gpsd(gpsd)
            self.next_watch_attempt = now + 0.5
            return
        if self.watcher.sock is None and now >= self.next_watch_attempt:
            if not self.watcher.connect():
                self.next_watch_attempt = now + 0.5

    @staticmethod
    def _start_gpsd(gpsd: GpsdProcess) -> None:
        try:
            gpsd.start()
        except OSError as error:
            raise SetupError(f"Could not start gpsd: {error}") from None

    def _forward(self, sentences: list[bytes], now: float) -> None:
        if not sentences:
            return
        assert self.gpsd is not None  # _prepare() starts it before the loop that calls this
        try:
            self.forward.sendto(b"".join(sentences), ("127.0.0.1", self.gpsd.input_port))
        except OSError:
            pass  # gpsd restarting: a few sentences are lost, not the session
        if self.raw is not None:
            stamp = local_stamp()
            for sentence in sentences:
                self.raw.write(f"{stamp}\t{sentence.decode('ascii').rstrip()}\n")
            self.raw.flush()
        if self.first_data_at is None:
            self.first_data_at = now
            self.console.event("Receiving NMEA from the phone.", GOOD)
        elif self.silence_warned:
            self.console.event("Receiving data again.", GOOD)
        self.silence_warned = False

    def _on_report(self, report: dict, now: float) -> None:
        kind = report.get("class")
        if kind == "TPV":
            self._on_tpv(report, now)
            self._write_log(report)
        elif kind == "SKY":
            self._on_sky(report)
            if self.args.log_sky:
                self._write_log(report)

    def _on_tpv(self, report: dict, now: float) -> None:
        fix = self.fix
        mode = report.get("mode")
        fix.mode = mode if isinstance(mode, int) else 0
        if fix.mode < 2:
            if fix.count and self.fix_lost_at is None:
                self.fix_lost_at = now
            return
        first = fix.count == 0
        fix.count += 1
        fix.lat, fix.lon = report.get("lat"), report.get("lon")
        fix.eph, fix.time = report.get("eph"), report.get("time")
        self.positions.add(now, time.time(), fix.time)
        gnss = _seconds(fix.time)
        if gnss is not None:
            self.clock.arrived(clock.boottime(), gnss)
        if first:
            where = f"{fix.lat:.6f}, {fix.lon:.6f}" if fix.lat is not None else "?"
            accuracy = f" (±{fix.eph:.0f} m)" if isinstance(fix.eph, int | float) else ""
            self.console.event(f"First fix {fix.mode}D: {where}{accuracy}", GOOD)
        elif self.fix_lost_announced:
            self.console.event("Fix regained.", GOOD)
        self.fix_lost_at = None
        self.fix_lost_announced = False

    def _on_sky(self, report: dict) -> None:
        satellites = report.get("satellites")
        used, seen = report.get("uSat"), report.get("nSat")
        if isinstance(satellites, list):
            used = used if used is not None else sum(1 for s in satellites if s.get("used"))
            seen = seen if seen is not None else len(satellites)
        if used is not None:
            self.fix.used, self.fix.seen = used, seen

    def _write_log(self, report: dict) -> None:
        if self.log is None:
            return
        record = dict(report, received=local_stamp(), received_boottime=clock.boottime())
        if self.boot_id is not None:
            record["boot_id"] = self.boot_id
        self.log.write(json.dumps(record, separators=(",", ":"), ensure_ascii=False) + "\n")
        self.log.flush()

    # --- the clock -----------------------------------------------------------

    def _log_clock(self, **found: float) -> None:
        """The clock's own line in the log: whether NTP keeps it, since when, and what moved."""
        report = {"class": "CLOCK", "synchronized": clock.synchronized()}
        synced = clock.last_sync()
        if synced is not None:
            report["last_sync"] = synced
        self._write_log(report | {name: round(value, 3) for name, value in found.items()})

    def _tick_clock(self, now: float) -> None:
        moved = self.clock.moved(clock.offset())
        if moved is not None:
            way = "forward" if moved > 0 else "back"
            self.console.event(
                f"The laptop's clock was moved {abs(moved):.1f} s {way}.\n"
                '"received" jumps there; "received_boottime" and the GNSS "time" do not.',
                WARN,
            )
            self._log_clock(moved_s=moved)
        if now < self.next_clock_check:
            return
        self.next_clock_check = now + CLOCK_EVERY
        synchronized = clock.synchronized()
        if synchronized is False and self.synchronized is not False:
            self.console.event(
                "The laptop's clock is not synchronized.\n"
                "To synchronize it, with a network: `sudo timedatectl set-ntp true`",
                WARN,
            )
        elif synchronized and self.synchronized is False:
            self.console.event("The laptop's clock is synchronized again.", GOOD)
        self.synchronized = synchronized
        shift = self.clock.minute()
        if shift is None:
            self._log_clock()
            return
        self.console.event(
            f"Positions now arrive {abs(shift):.1f} s {'later' if shift > 0 else 'sooner'} after "
            "their GNSS time than a minute ago.\n"
            "Either the phone's GNSS time jumped, or it changed how long it holds them back.",
            WARN,
        )
        self._log_clock(arrival_shift_s=shift)

    # --- hints and status ----------------------------------------------------

    def _link_ready(self) -> bool:
        if self.tcp is not None:
            return self.tcp.connected
        if self.bluetooth:
            return self.pan_up and self.address is not None
        return True

    def _tick_hints(self, now: float) -> None:
        if self._link_ready() and not self.silence_warned:
            moments = [self.started, self.stats.last_at, self.address_since]
            if self.tcp is not None and self.tcp.connected:
                moments.append(self.tcp.connected_at)
            if now - max(m for m in moments if m is not None) > SILENCE:
                self.silence_warned = True
                self.console.event(self._silence_hint(), WARN)
        if self.stats.foreign and self.first_data_at is None and not self.foreign_warned:
            self.foreign_warned = True
            self.console.event(
                "NMEA datagrams are arriving over another network, not Bluetooth, and are being\n"
                "dropped: in gpsdRelay, did you pick another interface's broadcast?",
                WARN,
            )
        data_flowing = self.stats.last_at is not None and now - self.stats.last_at < 5
        if (
            data_flowing
            and self.first_data_at is not None
            and self.fix.count == 0
            and not self.nofix_warned
            and now - self.first_data_at > NO_FIX
        ):
            self.nofix_warned = True
            self.console.event(
                "Data is arriving, but the phone has no fix yet: it needs to see the sky, "
                "and outdoors that can take a couple of minutes.",
                WARN,
            )
        if (
            self.fix_lost_at is not None
            and not self.fix_lost_announced
            and now - self.fix_lost_at > FIX_LOST
        ):
            self.fix_lost_announced = True
            self.console.event(
                "Fix lost: the phone is still sending data, but without a position.", WARN
            )

    def _silence_hint(self) -> str:
        port = self.args.port
        if self.tcp is not None:
            return (
                'Connected to gpsdRelay, but it sends nothing: is "NMEA relaying" on, '
                "and location turned on?"
            )
        if not self.bluetooth:
            where = f" on {self.interface}" if self.interface else ""
            return f"No NMEA data on UDP {port}{where}: where is gpsdRelay sending it?"
        hint = texts.silence_hint_udp(port)
        if net.unit_active("firewalld.service"):
            zone = net.firewalld_zone_of(self.interface) if self.interface else None
            if zone != net.ZONE and self.interface == net.ZONE_INTERFACE:
                hint += (
                    f"\n  · firewalld leaves {self.interface} in the {zone or 'default'} zone, "
                    f"which blocks UDP {port}. Run: `{system_setup.sudo_setup(port)}`"
                )
            elif zone != net.ZONE and self.interface:
                hint += (
                    f"\n  · The PAN came up as {self.interface}, but the {net.ZONE} zone covers "
                    f"{net.ZONE_INTERFACE}. For this session: `sudo firewall-cmd "
                    f"--zone={net.ZONE} --change-interface={self.interface}`"
                )
        return hint

    def _status_parts(self, now: float) -> list[tuple[str, str]]:
        """The status line in pieces, each with the level that colours it."""
        parts: list[tuple[str, str]] = []
        if self.bluetooth:
            if not self.pan_up:
                wait = self.next_pan_attempt - now
                parts.append(
                    (f"BT disconnected, retrying in {wait:.0f} s", WARN)
                    if wait > 1
                    else ("BT connecting…", INFO)
                )
            elif self.address:
                parts.append((f"BT {self.interface} {self.address[0]}", GOOD))
            else:
                parts.append((f"BT {self.interface} no IP", WARN))
        elif self.interface:
            if self.address:
                parts.append((f"{self.interface} {self.address[0]}", GOOD))
            else:
                parts.append((f"{self.interface} no IP", WARN))
        if self.tcp is not None:
            parts.append(
                ("TCP connected", GOOD) if self.tcp.connected else ("TCP not connected", WARN)
            )
        if self.stats.last_at is None:
            parts.append(("no data", WARN))
        else:
            age = now - self.stats.last_at
            rate = f"{self.stats.rate(now):.1f} NMEA/s"
            parts.append((rate, INFO) if age < 2 else (f"{rate}, last one {age:.0f} s ago", WARN))
        if self.fix.mode >= 2:
            fix = f"fix {self.fix.mode}D"
            if self.fix.used is not None:
                seen = f"/{self.fix.seen}" if self.fix.seen else ""
                fix += f" {self.fix.used}{seen} sat"
            if isinstance(self.fix.eph, int | float):
                fix += f" ±{self.fix.eph:.0f} m"
            parts.append((fix, GOOD))
        elif self.stats.last_at is not None:
            parts.append(("no fix", WARN))
        if self.stats.rejected:
            parts.append((f"{self.stats.rejected} invalid", WARN))
        parts.append((f"gpsd :{self.args.gpsd_port}", QUIET))
        return parts

    def _show(self, now: float) -> None:
        parts = self._status_parts(now)
        self.console.status(parts, now)
        if now < self.next_status_write:
            return
        self.next_status_write = now + 1.0
        last_age = None if self.stats.last_at is None else round(now - self.stats.last_at, 1)
        phone = self.pan.phone if self.pan is not None else None
        status = {
            "pid": os.getpid(),
            "updated": local_stamp(),
            "line": SEPARATOR.join(text for text, _ in parts),
            "parts": [[text, level] for text, level in parts],
            "mode": "tcp" if self.args.tcp else "udp",
            "port": self.args.port,
            "gpsd_port": self.args.gpsd_port,
            "phone": None if phone is None else {"name": phone.name, "address": phone.address},
            "link": {
                "bluetooth": self.bluetooth,
                "up": self.pan_up if self.bluetooth else True,
                "interface": self.interface,
                "ipv4": None if self.address is None else f"{self.address[0]}/{self.address[1]}",
                "tcp": None if self.tcp is None else self.tcp.connected,
            },
            "feed": {
                "sentences": self.stats.sentences,
                "rate": round(self.stats.rate(now), 2),
                "last_age_s": last_age,
                "bad_checksum": self.stats.bad_checksum,
                "malformed": self.stats.malformed,
                "foreign": self.stats.foreign,
                "stale": self.stats.stale,
            },
            "fix": asdict(self.fix),
            "positions": {
                "interval_s": _rounded(self.positions.interval()),
                "last_age_s": (
                    None
                    if self.positions.last_at is None
                    else round(now - self.positions.last_at, 1)
                ),
                "lag_s": _rounded(self.positions.lag()),
                "lag_min_s": _rounded(self.positions.lag_range()[0]),
                "lag_max_s": _rounded(self.positions.lag_range()[1]),
                "lag_samples": len(self.positions.lags),
            },
            "log": None if self.args.log is None else str(self.args.log),
            "raw": None if self.args.raw is None else str(self.args.raw),
        }
        try:
            runtime.write_status(status)
        except OSError:
            pass


def run(args) -> int:
    console = Console()
    try:
        with runtime.InstanceLock():
            return Session(args, console).run()
    except runtime.AlreadyRunning as error:
        console.event(f"{error} See: `asterpipe status`", ERROR)
        return 1
