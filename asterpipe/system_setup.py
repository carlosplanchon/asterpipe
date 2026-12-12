"""
asterpipe setup: the only part that needs root, and only once.

1. /etc/systemd/network/10-asterpipe-bnep.link: udev keeps the name bnep0.
   Without it, udev may rename it after the Bluetooth adapter's USB path, and
   then neither of the next two applies to it.
2. /etc/systemd/network/60-asterpipe-bnep.network: systemd-networkd gives
   bnep* an address over DHCP, with no default route, no DNS and no IPv6. No
   dhcpcd needed, and the laptop's traffic never goes through the phone.
3. A firewalld zone, "asterpipe", that on bnep0 only lets gpsdRelay's UDP in.
   Without it, bnep0 falls into the default zone (public), which rejects it.
   TCP mode does not need it: the laptop opens the connection.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from asterpipe import net, texts
from asterpipe.style import Style

NETWORK_TEXT = """\
# Installed by "asterpipe setup". Remove it with "sudo asterpipe setup --remove".
#
# bnep* is the Bluetooth network (PAN) to the phone. It takes an address over DHCP
# to talk to the phone and nothing else: no default route, no DNS, no IPv6. That way
# the laptop's traffic does not go through the phone or use its mobile data.

[Match]
Name=bnep*

[Link]
RequiredForOnline=no

[Network]
DHCP=ipv4
LinkLocalAddressing=no
IPv6AcceptRA=no
LLMNR=no
MulticastDNS=no

[DHCPv4]
UseGateway=no
UseRoutes=no
UseDNS=no
UseDomains=no
UseNTP=no
UseSIP=no
UseHostname=no
UseCaptivePortal=no
SendHostname=no
"""

LINK_TEXT = """\
# Installed by "asterpipe setup". Remove it with "sudo asterpipe setup --remove".
#
# Keeps the name that the kernel gives the Bluetooth network (PAN) to the phone: bnep0.
# Without it, udev may rename it after the Bluetooth adapter's USB path (enp0s20f0u10,
# for example). Then neither asterpipe's network file nor its firewall zone applies
# to it, and another .network file may route the laptop's traffic through the phone.

[Match]
OriginalName=bnep*

[Link]
# No naming policy and no Name=: udev leaves the kernel's name as it is.
NamePolicy=
"""

ZONE_DESCRIPTION = (
    "asterpipe: the Bluetooth network (PAN) to the phone. Only the NMEA from gpsdRelay gets in."
)


class SetupFailure(RuntimeError):
    pass


def firewall_commands(port: int) -> list[list[str]]:
    zone = f"--zone={net.ZONE}"
    return [
        ["firewall-cmd", "--permanent", f"--new-zone={net.ZONE}"],
        ["firewall-cmd", "--permanent", zone, f"--set-description={ZONE_DESCRIPTION}"],
        ["firewall-cmd", "--permanent", zone, f"--add-port={port}/udp"],
        ["firewall-cmd", "--permanent", zone, f"--change-interface={net.ZONE_INTERFACE}"],
        ["firewall-cmd", "--reload"],
    ]


def self_command() -> str:
    """This same asterpipe, by its full path: sudo may not search ~/.local/bin."""
    script = Path(sys.argv[0])
    if script.name == "asterpipe":
        return shlex.quote(str(script.absolute()))
    found = shutil.which("asterpipe")
    if found:
        return shlex.quote(found)
    return f"{shlex.quote(sys.executable)} -m asterpipe"


def sudo_setup(port: int = net.DEFAULT_PORT, *, firewall: bool = True) -> str:
    """The command that runs setup as root, ready to copy."""
    command = f"sudo {self_command()} setup"
    if port != net.DEFAULT_PORT:
        command += f" --port {port}"
    if not firewall:
        command += " --no-firewall"
    return command


def _indent(text: str, prefix: str = "     ") -> str:
    return "\n".join(prefix + line if line else line for line in text.splitlines())


def _use_firewall(args) -> bool:
    return not args.no_firewall and net.unit_active("firewalld.service")


def _done(style: Style, text: str) -> None:
    print(f"{style.paint('✓', 'green', 'bold')} {style.text(text)}")


def _print_plan(args, style: Style) -> None:
    print(style.paint('"asterpipe setup" does this:', "bold") + "\n")
    print(f"  1. Writes {net.LINK_FILE}, so that udev keeps the name bnep0:\n")
    print(_indent(LINK_TEXT))
    print(style.text('\n     and reloads udev with "`udevadm control --reload`".\n'))
    print(f"  2. Writes {net.NETWORK_FILE}:\n")
    print(_indent(NETWORK_TEXT))
    print(style.text('\n     and applies it with "`networkctl reload`".\n'))
    if args.no_firewall:
        print(style.text("  3. Nothing in the firewall (`--no-firewall`)."))
    elif not net.unit_active("firewalld.service"):
        print("  3. Nothing in the firewall: firewalld is not active.")
    else:
        print(
            f'  3. Creates the firewalld zone "{net.ZONE}", which on {net.ZONE_INTERFACE} only '
            f"lets UDP {args.port} in:\n"
        )
        for command in firewall_commands(args.port):
            print("     " + style.paint(shlex.join(command), "cyan"))


def _firewall(*arguments: str) -> str:
    done = subprocess.run(["firewall-cmd", *arguments], capture_output=True, text=True)
    if done.returncode != 0:
        detail = (done.stderr or done.stdout).strip()
        raise SetupFailure(f"firewall-cmd {shlex.join(arguments)}: {detail}")
    return done.stdout


def _write(path: Path, text: str, style: Style) -> None:
    current = path.read_text() if path.exists() else None
    if current == text:
        _done(style, f"{path} was already in place.")
        return
    path.write_text(text)
    path.chmod(0o644)
    _done(style, f"{'Updated' if current is not None else 'Installed'} {path}.")


def _reload_udev(style: Style) -> None:
    # The new .link file applies to the next bnep0, not to one that is already there.
    if shutil.which("udevadm"):
        subprocess.run(["udevadm", "control", "--reload"], check=False)
        _done(style, "Reloaded udev.")


def _install_link_file(style: Style) -> None:
    _write(net.LINK_FILE, LINK_TEXT, style)
    _reload_udev(style)


def _install_network_file(style: Style) -> None:
    _write(net.NETWORK_FILE, NETWORK_TEXT, style)
    if net.unit_active("systemd-networkd.service"):
        subprocess.run(["networkctl", "reload"], check=False)
        _done(style, "Reloaded systemd-networkd.")
    else:
        mark = style.paint("!", "yellow", "bold")
        print(
            f"{mark} systemd-networkd is not active: the file does nothing until it is.\n"
            "  If something else manages the network, it has to give bnep0 an address over DHCP."
        )


def _configure_firewall(port: int, style: Style) -> None:
    zone = f"--zone={net.ZONE}"
    if net.ZONE not in _firewall("--permanent", "--get-zones").split():
        _firewall("--permanent", f"--new-zone={net.ZONE}")
    _firewall("--permanent", zone, f"--set-description={ZONE_DESCRIPTION}")
    wanted = f"{port}/udp"
    ports = _firewall("--permanent", zone, "--list-ports").split()
    for existing in ports:
        if existing != wanted:
            _firewall("--permanent", zone, f"--remove-port={existing}")
    if wanted not in ports:
        _firewall("--permanent", zone, f"--add-port={wanted}")
    _firewall("--permanent", zone, f"--change-interface={net.ZONE_INTERFACE}")
    _firewall("--reload")
    _done(style, f'firewalld zone "{net.ZONE}": {net.ZONE_INTERFACE} only lets {wanted} in.')


def _remove(style: Style) -> None:
    path = net.LINK_FILE
    if path.exists():
        path.unlink()
        _done(style, f"Removed {path}.")
        _reload_udev(style)
    else:
        _done(style, f"{path} was not there.")
    path = net.NETWORK_FILE
    if path.exists():
        path.unlink()
        if net.unit_active("systemd-networkd.service"):
            subprocess.run(["networkctl", "reload"], check=False)
        _done(style, f"Removed {path}.")
    else:
        _done(style, f"{path} was not there.")
    if net.unit_active("firewalld.service"):
        if net.ZONE in _firewall("--permanent", "--get-zones").split():
            _firewall("--permanent", f"--delete-zone={net.ZONE}")
            _firewall("--reload")
            _done(style, f'Removed the firewalld zone "{net.ZONE}".')
        else:
            _done(style, f'The zone "{net.ZONE}" was not there.')


def _print_remove_plan(style: Style) -> None:
    print(style.paint('"asterpipe setup --remove" does this:', "bold") + "\n")
    print(f"  1. Deletes {net.LINK_FILE} and reloads udev.")
    print(f"  2. Deletes {net.NETWORK_FILE} and reloads systemd-networkd.")
    print(f'  3. Deletes the firewalld zone "{net.ZONE}", if it exists, and reloads firewalld.')


def run(args) -> int:
    style = Style.of(sys.stdout)
    if args.dry_run:
        if args.remove:
            _print_remove_plan(style)
        else:
            _print_plan(args, style)
        return 0
    if os.geteuid() != 0:
        if args.remove:
            _print_remove_plan(style)
            command = f"sudo {self_command()} setup --remove"
        else:
            _print_plan(args, style)
            command = sudo_setup(args.port, firewall=not args.no_firewall)
        print(f"\n{style.paint('Needs root:', 'yellow', 'bold')} {style.paint(command, 'cyan')}")
        return 1
    try:
        if args.remove:
            _remove(style)
            return 0
        _install_link_file(style)
        _install_network_file(style)
        if _use_firewall(args):
            _configure_firewall(args.port, style)
        elif not args.no_firewall:
            _done(style, "firewalld is not active: there is no firewall to configure.")
    except (SetupFailure, OSError) as error:
        mark = Style.of(sys.stderr).paint("✗", "red", "bold")
        print(f"{mark} {error}", file=sys.stderr)
        return 1
    print("\n" + style.paint("The laptop is ready.", "green", "bold") + "\n")
    renamed = net.renamed_pan()
    if renamed is not None:
        mark = style.paint("!", "yellow", "bold")
        print(
            f"{mark} {renamed} is the phone's network, renamed before the name was kept: none of "
            "this applies to it.\n"
            + style.text("  Close it (Ctrl+C in `asterpipe up`), and connect again.")
            + "\n"
        )
    print(texts.phone_setup(tcp=False, port=args.port, style=style))
    return 0


def _current(path: Path, text: str) -> bool | None:
    try:
        return path.read_text() == text
    except OSError:
        return None


def network_file_current(path: Path | None = None) -> bool | None:
    """Is the installed network file this version's? None if it is not there."""
    return _current(path or net.NETWORK_FILE, NETWORK_TEXT)


def link_file_current(path: Path | None = None) -> bool | None:
    """Is the installed .link file this version's? None if it is not there."""
    return _current(path or net.LINK_FILE, LINK_TEXT)
