import json
import subprocess

from asterpipe import net


def _networkctl(monkeypatch, returncode, output):
    monkeypatch.setattr(
        net,
        "_run",
        lambda command, timeout=5.0: subprocess.CompletedProcess(command, returncode, output, ""),
    )


def test_networkd_link_gives_the_state_and_the_network_file(monkeypatch):
    network_file = "/etc/systemd/network/60-asterpipe-bnep.network"
    _networkctl(
        monkeypatch,
        0,
        json.dumps({"AdministrativeState": "configured", "NetworkFile": network_file}),
    )
    assert net.networkd_link("bnep0") == ("configured", network_file)


def test_networkd_link_without_a_network_file(monkeypatch):
    _networkctl(monkeypatch, 0, json.dumps({"AdministrativeState": "unmanaged"}))
    assert net.networkd_link("bnep0") == ("unmanaged", None)


def test_networkd_link_for_an_unknown_interface(monkeypatch):
    _networkctl(monkeypatch, 1, "")
    assert net.networkd_link("bnep9") is None


def _sysfs(root, **devices):
    """A /sys/class/net with these interfaces: name=DEVTYPE, or None for none."""
    for name, devtype in devices.items():
        (root / name).mkdir()
        lines = ([f"DEVTYPE={devtype}"] if devtype else []) + [f"INTERFACE={name}", "IFINDEX=7"]
        (root / name / "uevent").write_text("\n".join(lines) + "\n")
    return root


def test_bluetooth_interfaces_are_found_by_their_type(tmp_path):
    root = _sysfs(tmp_path, wlan0="wlan", bnep0="bluetooth", enp0s20f0u10="bluetooth", lo=None)
    assert net.bluetooth_interfaces(root) == ["bnep0", "enp0s20f0u10"]
    assert net.renamed_pan(root) == "enp0s20f0u10"


def test_a_pan_that_kept_its_name_is_not_renamed(tmp_path):
    assert net.renamed_pan(_sysfs(tmp_path, bnep0="bluetooth", wlan0="wlan")) is None
    assert net.bluetooth_interfaces(tmp_path / "missing") == []


def test_the_broadcast_address_is_that_of_the_network():
    assert net.broadcast_of("10.143.187.64", 24) == "10.143.187.255"
    assert net.broadcast_of("192.168.44.23", 26) == "192.168.44.63"
