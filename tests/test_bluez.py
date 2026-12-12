import pytest

from asterpipe import bluez, doctor, texts
from asterpipe.style import Style

A2DP_SINK = "0000110b-0000-1000-8000-00805f9b34fb"
PANU = "00001115-0000-1000-8000-00805f9b34fb"


def device(address, name, uuids=(), paired=True, network=None):
    path = "/org/bluez/hci0/dev_" + address.replace(":", "_")
    interfaces = {
        bluez.DEVICE: {
            "Address": ("s", address),
            "Alias": ("s", name),
            "Adapter": ("o", "/org/bluez/hci0"),
            "Paired": ("b", paired),
            "UUIDs": ("as", list(uuids)),
        }
    }
    if network is not None:
        interfaces[bluez.NETWORK] = network
    return path, interfaces


def objects(*devices):
    adapter = {bluez.ADAPTER: {"Address": ("s", "F8:89:D2:00:00:01"), "Powered": ("b", True)}}
    return {"/org/bluez/hci0": adapter, **dict(devices)}


HEADSET = device("40:72:18:00:00:01", "JBL TOUR ONE M2", uuids=[A2DP_SINK])
PHONE = device(
    "AA:BB:CC:DD:EE:01",
    "Pixel",
    uuids=[bluez.NAP_UUID.upper(), PANU],
    network={"Connected": ("b", True), "Interface": ("s", "bnep0")},
)
OTHER_PHONE = device(
    "AA:BB:CC:DD:EE:02", "Moto", uuids=[bluez.NAP_UUID], network={"Connected": ("b", False)}
)


def test_devices_are_read_from_managed_objects():
    headset, phone = bluez.devices_from(objects(HEADSET, PHONE))
    assert headset.name == "JBL TOUR ONE M2"
    assert not headset.offers_nap and not headset.has_network
    assert phone.offers_nap and phone.has_network
    assert (phone.pan_connected, phone.pan_interface) == (True, "bnep0")


def test_adapters_are_read_too():
    (adapter,) = bluez.adapters_from(objects())
    assert adapter.powered


def test_the_only_phone_offering_a_network_is_chosen():
    phone = bluez.choose_phone(bluez.devices_from(objects(HEADSET, PHONE)), None)
    assert phone.name == "Pixel"


@pytest.fixture
def no_pairing_tools(monkeypatch):
    monkeypatch.setattr(bluez, "pairing_tools", list)


def test_no_phone_explains_how_to_pair_and_names_the_rest(no_pairing_tools):
    with pytest.raises(bluez.ChoiceError) as caught:
        bluez.choose_phone(bluez.devices_from(objects(HEADSET)), None)
    error = caught.value
    assert "JBL TOUR ONE M2" in error.problem
    assert "`bluetoothctl`" in error.fix
    assert str(error) == f"{error.problem}\n{error.fix}"


def _flat(text):
    """`text` on one line, as it reads: steps are wrapped."""
    return " ".join(text.split())


def test_pairing_says_where_tethering_is_and_how_to_pair():
    text = bluez.pairing_help(["bluetui", "blueman-manager"])
    assert all(path in text for path in texts.TETHERING_PATHS)
    flat = _flat(text)
    assert '"Pair new device"' in flat
    assert "run `bluetui` and press `s` to scan" in flat
    assert "quit `bluetui` with `q`" in flat
    assert "blueman" not in text and "bluetoothctl" not in text


def test_pairing_with_blueman_uses_its_buttons():
    flat = _flat(bluez.pairing_help(["blueman-manager"]))
    assert 'run `blueman-manager` and press "Search"' in flat
    assert 'press "Pair"' in flat


def test_pairing_tools_are_the_installed_ones(monkeypatch):
    installed = {"blueman-manager": "/usr/bin/blueman-manager"}
    monkeypatch.setattr(bluez.shutil, "which", installed.get)
    assert bluez.pairing_tools() == ["blueman-manager"]


def test_pairing_again_unpairs_on_both_sides_first():
    (phone,) = bluez.devices_from(objects(OTHER_PHONE))
    with_bluetoothctl = _flat(bluez.repairing_help(phone, []))
    assert "unpair the phone: `bluetoothctl remove AA:BB:CC:DD:EE:02`" in with_bluetoothctl
    with_bluetui = _flat(bluez.repairing_help(phone, ["bluetui"]))
    assert 'run `bluetui`, pick the phone in "Paired Devices", press `u`' in with_bluetui
    assert '"Forget"' in with_bluetui
    # bluetui is open by then.
    assert "in `bluetui`, press `s` to scan" in with_bluetui


@pytest.mark.parametrize("tools", [["bluetui"], ["blueman-manager"], []])
def test_the_pairing_steps_fit_in_100_columns(tools):
    (phone,) = bluez.devices_from(objects(OTHER_PHONE))
    for step in (bluez.pairing_help(tools), bluez.repairing_help(phone, tools)):
        report = doctor.Report()
        report.add(doctor.FAIL, "No phone.", step=step)
        assert max(len(line) for line in report.render_steps(Style()).splitlines()) <= 100


def test_two_phones_ask_which():
    with pytest.raises(bluez.ChoiceError, match="--phone"):
        bluez.choose_phone(bluez.devices_from(objects(PHONE, OTHER_PHONE)), None)


@pytest.mark.parametrize("wanted", ["aa:bb:cc:dd:ee:02", "moto", "MOT"])
def test_a_phone_can_be_asked_for_by_mac_or_name(wanted):
    devices = bluez.devices_from(objects(PHONE, OTHER_PHONE))
    assert bluez.choose_phone(devices, wanted).name == "Moto"


def test_asking_for_an_unknown_phone_lists_the_paired_ones():
    with pytest.raises(bluez.ChoiceError, match="Pixel"):
        bluez.choose_phone(bluez.devices_from(objects(PHONE)), "nokia")


def test_asking_for_a_device_without_network_says_why():
    with pytest.raises(bluez.ChoiceError, match="NAP"):
        bluez.choose_phone(bluez.devices_from(objects(HEADSET, PHONE)), "JBL")


def test_nap_announced_but_no_network_interface_needs_pairing_again():
    phone = device("AA:BB:CC:DD:EE:03", "Galaxy", uuids=[bluez.NAP_UUID])
    with pytest.raises(bluez.ChoiceError, match="pair the phone again"):
        bluez.choose_phone(bluez.devices_from(objects(phone)), None)


def test_unpaired_devices_are_not_candidates():
    stranger = device(
        "AA:BB:CC:DD:EE:04", "Stranger", uuids=[bluez.NAP_UUID], paired=False, network={}
    )
    with pytest.raises(bluez.ChoiceError):
        bluez.choose_phone(bluez.devices_from(objects(stranger)), None)


class FakeBus:
    def __init__(self, replies=None):
        self.calls = []
        self.replies = replies or {}

    def call(self, path, interface, method, signature=None, body=(), timeout=None):
        self.calls.append((interface, method, body))
        reply = self.replies.get(method, ())
        if isinstance(reply, Exception):
            raise reply
        return reply


def test_the_pan_is_closed_only_if_we_opened_it():
    (phone,) = bluez.devices_from(objects(OTHER_PHONE))
    bus = FakeBus({"Connect": ("bnep0",)})
    link = bluez.PanLink(bus, phone)
    link.disconnect()
    assert bus.calls == []
    assert link.connect() == "bnep0"
    assert bus.calls[-1] == (bluez.NETWORK, "Connect", ("nap",))
    link.disconnect()
    assert bus.calls[-1][1] == "Disconnect"
    link.disconnect()
    assert len(bus.calls) == 2


def test_disconnect_survives_bluez_errors():
    (phone,) = bluez.devices_from(objects(OTHER_PHONE))
    bus = FakeBus({"Connect": ("bnep0",), "Disconnect": bluez.BluezError("x.NotConnected", "")})
    link = bluez.PanLink(bus, phone)
    link.connect()
    link.disconnect()


@pytest.mark.parametrize(
    ("name", "message", "expected"),
    [
        ("org.bluez.Error.Failed", "Connection refused", "Is Bluetooth tethering enabled"),
        ("org.bluez.Error.Failed", "Host is down", "nearby"),
        ("org.bluez.Error.InProgress", "", "already under way"),
        ("org.freedesktop.DBus.Error.UnknownObject", "", "unpaired"),
    ],
)
def test_connect_errors_come_with_a_hint(name, message, expected):
    assert expected in bluez.connect_hint(bluez.BluezError(name, message))


def test_a_refused_connection_says_where_tethering_is():
    hint = bluez.connect_hint(bluez.BluezError("org.bluez.Error.Failed", "Connection refused"))
    assert all(path in hint for path in texts.TETHERING_PATHS)
