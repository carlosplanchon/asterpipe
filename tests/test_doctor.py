import copy
from types import SimpleNamespace

from test_bluez import HEADSET, objects

from asterpipe import bluez, doctor, net, system_setup, texts
from asterpipe.style import Style


def test_steps_keep_the_order_of_the_checks_without_repeats():
    report = doctor.Report()
    report.add(doctor.FAIL, "one", step="Do this:\n`command one`")
    report.add(doctor.OK, "fine")
    report.add(doctor.WARN, "two", step="Do that.")
    report.add(doctor.FAIL, "three", step="Do this:\n`command one`")
    assert report.steps() == ["Do this:\n`command one`", "Do that."]
    assert report.render_steps(Style()) == (
        "Next steps:\n  1. Do this:\n     command one\n  2. Do that."
    )


def test_the_missing_phone_is_the_title_and_pairing_the_step(monkeypatch):
    monkeypatch.setattr(bluez, "pairing_tools", lambda: ["bluetui"])
    report = doctor.Report()
    doctor._phone(report, bluez.devices_from(objects(HEADSET)), None)
    (item,) = report.items
    assert item.level == doctor.FAIL
    assert item.title == "No paired phone offers a network over Bluetooth."
    assert item.detail == "Paired, without a network: JBL TOUR ONE M2 (40:72:18:00:00:01)."
    assert report.steps() == [bluez.pairing_help(["bluetui"])]


def test_the_network_and_the_firewall_share_one_setup_step(monkeypatch):
    monkeypatch.setattr(net, "unit_active", lambda unit: True)
    monkeypatch.setattr(net, "ipv4_of", lambda interface: None)
    monkeypatch.setattr(net, "zone_file_settings", lambda: None)
    monkeypatch.setattr(system_setup, "network_file_current", lambda: None)
    monkeypatch.setattr(system_setup, "link_file_current", lambda: None)
    monkeypatch.setattr(net, "renamed_pan", lambda: None)
    monkeypatch.setattr(net, "ifindex_of", lambda interface: None)  # no PAN up right now
    args = SimpleNamespace(port=5000, tcp=False)
    report = doctor.Report()
    doctor._network(report, args, None)
    doctor._firewall(report, args)
    assert [item.level for item in report.items] == [doctor.FAIL] * 3
    assert report.steps() == [
        f"Install the network and firewall settings:\n`{system_setup.sudo_setup(5000)}`"
    ]


def test_a_system_gpsd_on_the_port_is_stopped_now_and_at_boot(monkeypatch):
    # Debian and Ubuntu start gpsd.socket at boot: stopping it only until the next boot is no fix.
    monkeypatch.setattr(doctor, "find_gpsd", lambda: None)
    monkeypatch.setattr(net, "tcp_port_free", lambda port: False)
    monkeypatch.setattr(net, "unit_active", lambda unit: unit == "gpsd.socket")
    report = doctor.Report()
    doctor._gpsd(report, SimpleNamespace(gpsd_port=2947, tcp=True), None)
    assert report.items[-1].title == "gpsd port 2947 is taken by the system gpsd (gpsd.socket)."
    assert report.steps()[-1].endswith(":\n`sudo systemctl disable --now gpsd.socket gpsd`")


def _renamed(monkeypatch, running, link_file=None):
    monkeypatch.setattr(net, "unit_active", lambda unit: True)
    monkeypatch.setattr(net, "renamed_pan", lambda: "enp0s20f0u10")
    monkeypatch.setattr(system_setup, "network_file_current", lambda: True)
    monkeypatch.setattr(system_setup, "link_file_current", lambda: link_file)
    monkeypatch.setattr(net, "ifindex_of", lambda interface: None)
    args = SimpleNamespace(port=5000, tcp=False)
    report = doctor.Report()
    doctor._network(report, args, running)
    return report, args


def test_a_renamed_pan_comes_first_with_how_to_close_it(monkeypatch):
    report, args = _renamed(monkeypatch, running={"pid": 4242})
    first = report.items[0]
    assert first.level == doctor.FAIL
    assert first.title.startswith("udev renamed the phone's network to enp0s20f0u10:")
    assert "through the phone" in first.detail
    close, setup = report.steps()
    assert close.startswith("Stop `asterpipe up` with Ctrl+C now")
    assert setup == doctor._setup_step(args)


def test_a_renamed_pan_without_up_is_closed_from_the_phone(monkeypatch):
    report, _ = _renamed(monkeypatch, running=None, link_file=True)
    assert report.steps() == ["Turn off Bluetooth tethering on the phone now, which closes it."]
    assert report.items[-1].title == "udev keeps the name bnep* for the phone's network."


def test_in_tcp_mode_setup_leaves_the_firewall_alone():
    step = doctor._setup_step(SimpleNamespace(port=5000, tcp=True))
    assert step.startswith("Install the network settings:\n")
    assert step.endswith(" setup --no-firewall`")


RUNNING = {
    "pid": 1,
    "mode": "udp",
    "port": 5000,
    "link": {
        "bluetooth": True,
        "up": True,
        "interface": "bnep0",
        "ipv4": "192.168.44.23/24",
        "tcp": None,
    },
    "feed": {"rate": 4.8, "last_age_s": 0.3, "bad_checksum": 0, "malformed": 0, "foreign": 0},
    "fix": {"mode": 3, "count": 25, "used": 9, "seen": 12, "eph": 4.6},
    "positions": {
        "interval_s": 1.0,
        "last_age_s": 0.4,
        "lag_s": 0.62,
        "lag_min_s": 0.48,
        "lag_max_s": 0.91,
        "lag_samples": 25,
    },
}


def _running(**changes):
    """RUNNING with changes named section__key, such as feed__last_age_s=None."""
    status = copy.deepcopy(RUNNING)
    for name, value in changes.items():
        section, key = name.split("__")
        status[section][key] = value
    return status


def _live(running, synchronized=True):
    report = doctor.Report()
    doctor._live(report, running, synchronized)
    return report


def test_without_up_the_live_checks_are_only_a_note():
    report = _live(None)
    (item,) = report.items
    assert item.level == doctor.NOTE
    assert not report.failed and not report.steps()


def test_a_working_session_shows_data_fix_and_lag():
    report = _live(_running())
    assert [item.level for item in report.items] == [doctor.OK] * 3
    assert [item.title for item in report.items] == [
        "NMEA from the phone: 4.8 sentences/s, the last one 0.3 s ago.",
        "Fix 3D: 9/12 sat, ±5 m, a position every 1.0 s, the last one 0.4 s ago.",
        "Positions arrive 0.62 s after their GNSS time (median of 25).",
    ]
    assert '"received", they are 0.62 s late' in report.items[2].detail


def test_no_nmea_yet_points_to_the_phone_settings():
    (item,) = _live(_running(feed__last_age_s=None)).items
    assert (item.level, item.title) == (doctor.FAIL, "No NMEA from the phone yet.")
    assert "`asterpipe phone`" in item.step


def test_nmea_that_stopped_is_a_failure():
    (item,) = _live(_running(feed__last_age_s=42.0)).items
    assert (item.level, item.title) == (
        doctor.FAIL,
        "No NMEA for 42 s: the phone stopped sending it.",
    )


def test_data_without_a_fix_yet_is_a_warning():
    running = _running(fix__count=0, fix__mode=1, positions__last_age_s=None, positions__lag_s=None)
    nmea, fix = _live(running).items
    assert (nmea.level, fix.level) == (doctor.OK, doctor.WARN)
    assert fix.title.startswith("No fix yet")


def test_sparse_positions_are_a_warning():
    fix = _live(_running(positions__interval_s=5.0)).items[1]
    assert fix.level == doctor.WARN
    assert "a position every 5.0 s" in fix.title


def test_the_lag_needs_a_synchronized_clock():
    timing = _live(_running(), synchronized=False).items[-1]
    assert timing.level == doctor.WARN
    assert "not synchronized" in timing.detail


def test_bursts_are_a_warning_with_the_battery_step():
    running = _running(positions__lag_s=1.2, positions__lag_min_s=0.1, positions__lag_max_s=7.7)
    timing = _live(running).items[-1]
    assert timing.level == doctor.WARN
    assert timing.title == (
        "Positions arrive in bursts: up to 7.7 s after their GNSS time (median 1.2 s, of the "
        "last 25)."
    )
    assert 'by "received", up to 7.7 s late' in " ".join(timing.detail.split())
    assert timing.step == texts.wrap(texts.BATTERY)
    assert all(path in timing.step for path in texts.BATTERY_PATHS)


def test_while_bluetooth_is_down_only_that_is_reported():
    (item,) = _live(_running(link__up=False)).items
    assert item.level == doctor.FAIL
    assert all(path in item.step for path in texts.TETHERING_PATHS)


def _pan_network(monkeypatch, link, address=("192.168.44.23", 24)):
    monkeypatch.setattr(net, "ipv4_of", lambda interface: address)
    monkeypatch.setattr(net, "dhcp_server_of", lambda interface: "192.168.44.1")
    monkeypatch.setattr(net, "networkd_link", lambda interface: link)
    report = doctor.Report()
    doctor._pan_network(report, "bnep0", file_present=True)
    return report


def test_our_network_file_on_the_pan_is_fine(monkeypatch):
    (item,) = _pan_network(monkeypatch, ("configured", str(net.NETWORK_FILE))).items
    assert item.level == doctor.OK
    assert item.title == (
        "systemd-networkd configured bnep0, 192.168.44.23/24 from the phone (192.168.44.1)."
    )


def test_a_network_file_that_sorts_first_is_a_failure(monkeypatch):
    other = "/etc/systemd/network/10-all.network"
    (item,) = _pan_network(monkeypatch, ("configured", other)).items
    assert item.level == doctor.FAIL
    assert other in item.title and other in item.step


def test_an_unmanaged_pan_with_the_file_in_place_needs_a_reload(monkeypatch):
    (item,) = _pan_network(monkeypatch, ("unmanaged", None), address=None).items
    assert item.level == doctor.FAIL
    assert "`sudo networkctl reload`" in item.step
