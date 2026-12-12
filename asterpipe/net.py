"""The local network: addresses, ports, systemd-networkd and firewalld."""

from __future__ import annotations

import fcntl
import ipaddress
import json
import socket
import struct
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

SIOCGIFADDR = 0x8915
SIOCGIFNETMASK = 0x891B

DEFAULT_PORT = 5000  # gpsdRelay's default
NETWORK_FILE = Path("/etc/systemd/network/60-asterpipe-bnep.network")
# Sorts before 99-default.link: the first .link file that matches an interface is the one used.
LINK_FILE = Path("/etc/systemd/network/10-asterpipe-bnep.link")
SYS_CLASS_NET = Path("/sys/class/net")
ZONE = "asterpipe"
ZONE_FILE = Path(f"/etc/firewalld/zones/{ZONE}.xml")
ZONE_INTERFACE = "bnep0"


def ipv4_of(interface: str) -> tuple[str, int] | None:
    """The interface's IPv4 (address, prefix), or None if it does not exist or has none."""
    request = struct.pack("256s", interface.encode()[:15])
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            address = fcntl.ioctl(sock.fileno(), SIOCGIFADDR, request)[20:24]
            netmask = fcntl.ioctl(sock.fileno(), SIOCGIFNETMASK, request)[20:24]
        except OSError:
            return None
    prefix = bin(int.from_bytes(netmask, "big")).count("1")
    return socket.inet_ntoa(address), prefix


def ifindex_of(interface: str) -> int | None:
    try:
        return socket.if_nametoindex(interface)
    except OSError:
        return None


def broadcast_of(address: str, prefix: int) -> str:
    """
    The broadcast address of address/prefix. The phone's end of the PAN is on the same
    network, so it is the address that gpsdRelay shows for it in "Select broadcast".
    """
    return str(ipaddress.IPv4Interface(f"{address}/{prefix}").network.broadcast_address)


def bluetooth_interfaces(root: Path = SYS_CLASS_NET) -> list[str]:
    """The network interfaces that Bluetooth created (PANs), by the names they have now."""
    try:
        entries = sorted(root.iterdir())
    except OSError:
        return []
    names = []
    for entry in entries:
        try:
            uevent = (entry / "uevent").read_text().splitlines()
        except OSError:
            continue
        if "DEVTYPE=bluetooth" in uevent:
            names.append(entry.name)
    return names


def renamed_pan(root: Path = SYS_CLASS_NET) -> str | None:
    """
    A Bluetooth network interface without the kernel's name, bnep*. udev renames it
    after the adapter's USB path (enp0s20f0u10, say) unless LINK_FILE keeps the name.
    """
    return next((name for name in bluetooth_interfaces(root) if not name.startswith("bnep")), None)


def _run(command: list[str], timeout: float = 5.0) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None


def _networkd_status(interface: str) -> dict | None:
    """What systemd-networkd knows of the interface: `networkctl status --json`, no root needed."""
    done = _run(["networkctl", "status", interface, "--json=short"])
    if done is None or done.returncode != 0:
        return None
    try:
        status = json.loads(done.stdout)
    except json.JSONDecodeError:
        return None
    return status if isinstance(status, dict) else None


def networkd_link(interface: str) -> tuple[str, str | None] | None:
    """
    How systemd-networkd handles the interface: its state (configured, configuring,
    unmanaged, failed...) and the .network file it applies, if any. The first file, in
    lexical order, that matches the interface wins. None if networkd cannot say.
    """
    status = _networkd_status(interface)
    if status is None:
        return None
    state = status.get("AdministrativeState")
    if not isinstance(state, str):
        return None
    network_file = status.get("NetworkFile")
    return state, network_file if isinstance(network_file, str) else None


def dhcp_server_of(interface: str) -> str | None:
    """Who gave the interface its address, per systemd-networkd: when tethering, the phone."""
    status = _networkd_status(interface)
    if status is None:
        return None
    for address in status.get("Addresses", []):
        if address.get("ConfigSource") == "DHCPv4" and address.get("ConfigProviderString"):
            return address["ConfigProviderString"]
    return None


def tcp_port_free(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
        except OSError:
            return False
    return True


def udp_port_free(port: int, host: str = "0.0.0.0") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            sock.bind((host, port))
        except OSError:
            return False
    return True


def free_udp_port() -> int:
    """A free UDP port on loopback, for gpsd's input."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def unit_active(unit: str) -> bool:
    done = _run(["systemctl", "is-active", "--quiet", unit])
    return done is not None and done.returncode == 0


def clock_synchronized() -> bool | None:
    done = _run(["timedatectl", "show", "--property=NTPSynchronized", "--value"])
    if done is None or done.returncode != 0:
        return None
    return done.stdout.strip() == "yes"


def firewalld_zone_of(interface: str) -> str | None:
    """The interface's firewalld zone, or None (firewalld answers this without root)."""
    done = _run(["firewall-cmd", f"--get-zone-of-interface={interface}"])
    if done is None or done.returncode != 0:
        return None
    zone = done.stdout.strip()
    return None if not zone or zone == "no zone" else zone


def zone_file_settings(path: Path = ZONE_FILE) -> tuple[set[str], set[str]] | None:
    """
    (ports, interfaces) of the permanent zone, read from its XML, which is readable
    without root; None if the zone does not exist.
    """
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return None
    ports = {
        f"{port.get('port')}/{port.get('protocol')}"
        for port in root.iter("port")
        if port.get("port") and port.get("protocol")
    }
    interfaces = {name for item in root.iter("interface") if (name := item.get("name"))}
    return ports, interfaces
