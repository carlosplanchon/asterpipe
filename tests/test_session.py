import time
from types import SimpleNamespace

import pytest

from asterpipe import net, system_setup
from asterpipe.style import WARN
from asterpipe.up import Positions, Session, SetupError

START = 1_800_000_000  # a whole UTC second


def _gnss(second: float) -> str:
    """A GNSS time the way gpsd writes it."""
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(second))


def test_rate_and_lag_are_medians_of_the_recent_positions():
    positions = Positions()
    for second, lag in enumerate([0.6, 0.7, 0.5, 3.0, 0.6]):
        positions.add(
            now=100.0 + second, wall=START + second + lag, gnss_time=_gnss(START + second)
        )
    assert positions.interval() == pytest.approx(1.0)
    assert positions.lag() == pytest.approx(0.6)  # the late one does not move it
    assert positions.lag_range() == pytest.approx((0.5, 3.0))


def test_positions_without_time_add_nothing():
    positions = Positions()
    positions.add(now=10.0, wall=START, gnss_time=None)
    positions.add(now=10.01, wall=START, gnss_time="not a time")
    assert positions.interval() is None
    assert positions.lag() is None
    assert positions.last_at is None


def test_an_epoch_reported_twice_counts_once():
    positions = Positions()
    positions.add(now=100.0, wall=START + 0.4, gnss_time=_gnss(START))
    positions.add(now=100.5, wall=START + 0.9, gnss_time=_gnss(START))  # gpsd again, after GGA
    positions.add(now=101.0, wall=START + 1.4, gnss_time=_gnss(START + 1))
    assert list(positions.lags) == pytest.approx([0.4, 0.4])
    assert positions.interval() == pytest.approx(1.0)
    assert positions.last_at == 101.0


def test_a_burst_widens_the_lag_but_not_the_rate():
    # Made once a second: nothing arrives for four seconds, and then the rest at once.
    positions = Positions()
    for epoch, arrival in enumerate([0.3, 4.9, 5.0, 5.1, 5.2, 5.3, 6.3]):
        positions.add(now=100.0 + arrival, wall=START + arrival, gnss_time=_gnss(START + epoch))
    assert positions.interval() == pytest.approx(1.0)
    assert positions.lag_range() == pytest.approx((0.3, 3.9))


def test_a_gnss_time_far_behind_starts_over():
    positions = Positions()
    positions.add(now=100.0, wall=START + 0.5, gnss_time=_gnss(START))
    positions.add(now=101.0, wall=START - 3599.5, gnss_time=_gnss(START - 3600))
    assert positions.last_time == pytest.approx(START - 3600)
    assert positions.interval() is None  # nothing measured across the jump
    assert list(positions.lags) == pytest.approx([0.5, 0.5])


class Recorder:
    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []

    def event(self, text: str, level: str = "info") -> None:
        self.events.append((text, level))


def _session() -> Session:
    """A session with only what the PAN's network checks use."""
    session = Session.__new__(Session)
    session.interface = "bnep0"
    session.console = Recorder()
    session.args = SimpleNamespace(port=5000, tcp=False)
    return session


def test_a_network_file_that_takes_the_pan_is_announced(monkeypatch):
    other = "/etc/systemd/network/10-all.network"
    monkeypatch.setattr(net, "networkd_link", lambda interface: ("configured", other))
    session = _session()
    session._check_network_file()
    ((text, level),) = session.console.events
    assert level == WARN
    assert text.startswith(f"bnep0 is configured by {other}, not by asterpipe's file.")


def test_our_network_file_on_the_pan_says_nothing(monkeypatch):
    monkeypatch.setattr(
        net, "networkd_link", lambda interface: ("configured", str(net.NETWORK_FILE))
    )
    session = _session()
    session._check_network_file()
    assert session.console.events == []


def test_no_address_on_an_unmanaged_pan_suggests_a_reload(monkeypatch, tmp_path):
    network_file = tmp_path / "60-asterpipe-bnep.network"
    network_file.write_text("")
    monkeypatch.setattr(net, "NETWORK_FILE", network_file)
    monkeypatch.setattr(net, "unit_active", lambda unit: True)
    monkeypatch.setattr(net, "networkd_link", lambda interface: ("unmanaged", None))
    assert "`sudo networkctl reload`" in _session()._no_ip_hint()


@pytest.mark.parametrize(
    ("zone", "blocked"), [(None, True), ("public", True), ("asterpipe", False)]
)
def test_silence_blames_the_firewall_only_outside_the_zone(monkeypatch, zone, blocked):
    monkeypatch.setattr(net, "unit_active", lambda unit: True)
    monkeypatch.setattr(net, "firewalld_zone_of", lambda interface: zone)
    session = _session()
    session.tcp = None
    session.bluetooth = True
    assert ("which blocks UDP 5000" in session._silence_hint()) is blocked


def _pan_without_bnep0(monkeypatch, renamed):
    """A session whose PAN is up, while bnep0 is gone."""
    monkeypatch.setattr(net, "ifindex_of", lambda interface: None)
    monkeypatch.setattr(net, "ipv4_of", lambda interface: None)
    monkeypatch.setattr(net, "renamed_pan", lambda: renamed)
    monkeypatch.setattr(system_setup, "link_file_current", lambda: None)
    session = _session()
    session.bluetooth = True
    session.pan_up = True
    session.pan = SimpleNamespace(owned=True)
    session.pan_since = 100.0
    session.next_address_check = 0.0
    session.address = None
    session.warned_no_ip = False
    return session


def test_a_renamed_pan_is_closed_at_once(monkeypatch):
    session = _pan_without_bnep0(monkeypatch, renamed="enp0s20f0u10")
    with pytest.raises(SetupError) as caught:
        session._tick_address(101.0)
    text = str(caught.value)
    assert text.startswith("udev renamed bnep0 to enp0s20f0u10. Closing it.\n")
    assert f"`{system_setup.sudo_setup(5000)}`" in text


def test_a_pan_that_is_just_gone_is_not_taken_for_a_renamed_one(monkeypatch):
    session = _pan_without_bnep0(monkeypatch, renamed=None)
    session._tick_address(101.0)
    assert session.console.events == []


def test_the_laptops_ip_says_which_broadcast_to_pick(monkeypatch):
    session = _pan_without_bnep0(monkeypatch, renamed=None)
    session.first_data_at = None
    # Now bnep0 is there, with the address the phone gave it.
    monkeypatch.setattr(net, "ifindex_of", lambda interface: 7)
    monkeypatch.setattr(net, "ipv4_of", lambda interface: ("10.143.187.64", 24))
    monkeypatch.setattr(
        net, "networkd_link", lambda interface: ("configured", str(net.NETWORK_FILE))
    )
    session._tick_address(101.0)
    ((text, _),) = session.console.events
    first, *rest = text.splitlines()
    assert first == "IP 10.143.187.64/24 on bnep0"
    assert rest[0] == "**Now start (or restart) the service in gpsdRelay.**"
    assert '"Select broadcast" the interface with 10.143.187.255' in " ".join(rest)
