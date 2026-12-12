import argparse

import pytest

from asterpipe import net, system_setup


def _args(**overrides):
    values = {"port": 5000, "no_firewall": False, "remove": False, "dry_run": True}
    values.update(overrides)
    return argparse.Namespace(**values)


def test_the_network_file_gives_an_address_and_nothing_else():
    lines = system_setup.NETWORK_TEXT.splitlines()
    for expected in (
        "Name=bnep*",
        "DHCP=ipv4",
        "UseGateway=no",
        "UseRoutes=no",
        "UseDNS=no",
        "IPv6AcceptRA=no",
        "SendHostname=no",
        "UseHostname=no",
        "RequiredForOnline=no",
    ):
        assert expected in lines


def test_the_link_file_keeps_the_kernel_name_of_bnep():
    lines = system_setup.LINK_TEXT.splitlines()
    assert "OriginalName=bnep*" in lines
    assert "NamePolicy=" in lines  # empty: no policy renames it
    assert not any(line.startswith("Name=") for line in lines)
    # The first .link file that matches is used, so it sorts before the system's.
    assert net.LINK_FILE.name < "70" < "99-default.link"


def test_link_file_current(tmp_path):
    path = tmp_path / "10-asterpipe-bnep.link"
    assert system_setup.link_file_current(path) is None
    path.write_text("[Match]\nOriginalName=bnep*\n")
    assert system_setup.link_file_current(path) is False
    path.write_text(system_setup.LINK_TEXT)
    assert system_setup.link_file_current(path) is True


def test_firewall_commands_open_only_the_relay_port_on_bnep0():
    commands = system_setup.firewall_commands(6000)
    flat = [" ".join(command) for command in commands]
    assert f"firewall-cmd --permanent --zone={net.ZONE} --add-port=6000/udp" in flat
    assert f"firewall-cmd --permanent --zone={net.ZONE} --change-interface=bnep0" in flat
    assert flat[-1] == "firewall-cmd --reload"


@pytest.mark.parametrize("firewalld", [True, False])
def test_dry_run_shows_the_plan(monkeypatch, capsys, firewalld):
    monkeypatch.setattr(net, "unit_active", lambda unit: firewalld)
    assert system_setup.run(_args()) == 0
    shown = capsys.readouterr().out
    assert str(net.LINK_FILE) in shown
    assert str(net.NETWORK_FILE) in shown
    assert ("--add-port=5000/udp" in shown) is firewalld


def test_dry_run_without_firewall(monkeypatch, capsys):
    monkeypatch.setattr(net, "unit_active", lambda unit: True)
    system_setup.run(_args(no_firewall=True))
    assert "--add-port" not in capsys.readouterr().out


def test_without_root_it_says_how_to_run_it(monkeypatch, capsys):
    monkeypatch.setattr(system_setup.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(net, "unit_active", lambda unit: False)
    assert system_setup.run(_args(dry_run=False, port=6000)) == 1
    assert "setup --port 6000" in capsys.readouterr().out


def test_network_file_current(tmp_path):
    path = tmp_path / "60-asterpipe-bnep.network"
    assert system_setup.network_file_current(path) is None
    path.write_text("[Match]\nName=bnep*\n")
    assert system_setup.network_file_current(path) is False
    path.write_text(system_setup.NETWORK_TEXT)
    assert system_setup.network_file_current(path) is True


def test_zone_settings_are_read_from_the_xml(tmp_path):
    path = tmp_path / "asterpipe.xml"
    path.write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n<zone>\n  <short>x</short>\n'
        '  <port port="5000" protocol="udp"/>\n  <interface name="bnep0"/>\n</zone>\n'
    )
    assert net.zone_file_settings(path) == ({"5000/udp"}, {"bnep0"})
    assert net.zone_file_settings(tmp_path / "missing.xml") is None


def test_the_suggested_command_keeps_the_options(monkeypatch):
    monkeypatch.setattr(system_setup, "self_command", lambda: "/x/bin/asterpipe")
    assert system_setup.sudo_setup() == "sudo /x/bin/asterpipe setup"
    assert (
        system_setup.sudo_setup(6000, firewall=False)
        == "sudo /x/bin/asterpipe setup --port 6000 --no-firewall"
    )


class FakeFirewall:
    """firewall-cmd as setup uses it: the permanent zones, and every call in order."""

    def __init__(self, zones):
        self.zones = set(zones)
        self.calls = []

    def __call__(self, *arguments):
        self.calls.append(" ".join(arguments))
        option = arguments[-1]
        if option == "--get-zones":
            return " ".join(sorted(self.zones))
        if option.startswith("--new-zone="):
            self.zones.add(option.split("=", 1)[1])
        if option.startswith("--delete-zone="):
            self.zones.discard(option.split("=", 1)[1])
        return ""


@pytest.fixture
def as_root(monkeypatch, tmp_path):
    """setup run as root, against files in tmp_path and a firewall-cmd that keeps its zones."""
    monkeypatch.setattr(system_setup.os, "geteuid", lambda: 0)
    monkeypatch.setattr(net, "unit_active", lambda unit: True)
    monkeypatch.setattr(net, "renamed_pan", lambda: None)
    monkeypatch.setattr(system_setup.shutil, "which", lambda name: f"/usr/bin/{name}")
    ran = []
    monkeypatch.setattr(
        system_setup.subprocess, "run", lambda command, **kwargs: ran.append(" ".join(command))
    )
    monkeypatch.setattr(net, "LINK_FILE", tmp_path / "10-asterpipe-bnep.link")
    monkeypatch.setattr(net, "NETWORK_FILE", tmp_path / "60-asterpipe-bnep.network")
    firewall = FakeFirewall({"public"})
    monkeypatch.setattr(system_setup, "_firewall", firewall)
    return firewall, ran


def test_setup_as_root_installs_the_files_and_the_zone(as_root):
    firewall, ran = as_root
    assert system_setup.run(_args(dry_run=False)) == 0
    assert net.LINK_FILE.read_text() == system_setup.LINK_TEXT
    assert net.NETWORK_FILE.read_text() == system_setup.NETWORK_TEXT
    assert firewall.zones == {"public", "asterpipe"}
    assert "--permanent --zone=asterpipe --add-port=5000/udp" in firewall.calls
    assert "--permanent --zone=asterpipe --change-interface=bnep0" in firewall.calls
    assert firewall.calls[-1] == "--reload"
    assert "udevadm control --reload" in ran and "networkctl reload" in ran


def test_setup_remove_as_root_undoes_it(as_root):
    firewall, ran = as_root
    assert system_setup.run(_args(dry_run=False)) == 0
    ran.clear()
    assert system_setup.run(_args(dry_run=False, remove=True)) == 0
    assert not net.LINK_FILE.exists() and not net.NETWORK_FILE.exists()
    assert firewall.zones == {"public"}
    assert firewall.calls[-1] == "--reload"
    assert "udevadm control --reload" in ran and "networkctl reload" in ran
