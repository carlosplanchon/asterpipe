"""
BlueZ over D-Bus: pick the phone and hold the Bluetooth network (PAN) open.

Per org.bluez.Network(5), the connection that Network1.Connect("nap") opens is
closed when the client that asked for it leaves the bus. That is why `PanLink`
keeps its D-Bus connection open for the whole session: closing it drops the PAN.
BlueZ's D-Bus policy lets any user call org.bluez, so no root is needed.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass

from jeepney import DBusAddress, HeaderFields, MessageType, new_method_call
from jeepney.io.blocking import DBusConnection, open_dbus_connection

from asterpipe import texts

BLUEZ = "org.bluez"
ADAPTER = "org.bluez.Adapter1"
DEVICE = "org.bluez.Device1"
NETWORK = "org.bluez.Network1"
PROPERTIES = "org.freedesktop.DBus.Properties"
NAP_UUID = "00001116-0000-1000-8000-00805f9b34fb"

CALL_TIMEOUT = 10.0
# Finding the phone and bringing BNEP up can take several seconds; if the phone
# does not answer, Connect gives up sooner on its own.
CONNECT_TIMEOUT = 40.0


class BluezError(RuntimeError):
    """A D-Bus error reply, with its name (org.bluez.Error.Failed, ...)."""

    def __init__(self, name: str, message: str) -> None:
        super().__init__(f"{name}: {message}" if message else name)
        self.name = name
        self.message = message


class ChoiceError(RuntimeError):
    """
    Could not tell which device is the phone: `problem` says why and `fix`, if there
    is one, what to do about it. `str()` gives both.
    """

    def __init__(self, problem: str, fix: str | None = None) -> None:
        super().__init__(problem if fix is None else f"{problem}\n{fix}")
        self.problem = problem
        self.fix = fix


@dataclass(frozen=True)
class Adapter:
    path: str
    address: str
    name: str
    powered: bool


@dataclass(frozen=True)
class Device:
    path: str
    address: str
    name: str
    adapter: str
    paired: bool
    offers_nap: bool  # the phone advertises the network access point service (NAP)
    has_network: bool  # BlueZ gave it the org.bluez.Network1 interface
    pan_connected: bool
    pan_interface: str | None

    @property
    def label(self) -> str:
        return f"{self.name} ({self.address})"


def _value(props: dict, name: str, default=None):
    """Read a value from a jeepney property dict: {name: (signature, value)}."""
    item = props.get(name)
    return item[1] if item is not None else default


def adapters_from(objects: dict) -> list[Adapter]:
    adapters = []
    for path, interfaces in sorted(objects.items()):
        props = interfaces.get(ADAPTER)
        if props is not None:
            adapters.append(
                Adapter(
                    path=path,
                    address=_value(props, "Address", ""),
                    name=_value(props, "Alias", "") or _value(props, "Name", ""),
                    powered=bool(_value(props, "Powered", False)),
                )
            )
    return adapters


def devices_from(objects: dict) -> list[Device]:
    """The devices BlueZ knows, from GetManagedObjects."""
    devices = []
    for path, interfaces in sorted(objects.items()):
        props = interfaces.get(DEVICE)
        if props is None:
            continue
        network = interfaces.get(NETWORK)
        address = _value(props, "Address", "")
        uuids = [uuid.lower() for uuid in _value(props, "UUIDs", [])]
        devices.append(
            Device(
                path=path,
                address=address,
                name=_value(props, "Alias", "") or _value(props, "Name", "") or address,
                adapter=_value(props, "Adapter", ""),
                paired=bool(_value(props, "Paired", False)),
                offers_nap=NAP_UUID in uuids,
                has_network=network is not None,
                pan_connected=bool(_value(network, "Connected", False)) if network else False,
                pan_interface=(_value(network, "Interface") or None) if network else None,
            )
        )
    return devices


# Tools that pair from a menu, best first. Without them, bluetoothctl and its commands.
PAIRING_TOOLS = ("bluetui", "blueman-manager")

# With the phone's address in place of AA:BB:CC:DD:EE:FF.
BLUETOOTHCTL_PAIR = """\
    `bluetoothctl`
      `power on`
      `agent on`
      `default-agent`
      `scan on`              (wait for the phone to show up)
      `pair AA:BB:CC:DD:EE:FF`"""
BLUETOOTHCTL_AFTER = """\
      `trust AA:BB:CC:DD:EE:FF`
      `scan off`
      `exit`"""


def pairing_tools() -> list[str]:
    """The tools from PAIRING_TOOLS that are installed."""
    return [tool for tool in PAIRING_TOOLS if shutil.which(tool)]


# How each tool pairs and unpairs: bluetui's default keys (from its source, 0.8.3) and
# blueman-manager's buttons.
_PAIR = {
    "bluetui": (
        'press `s` to scan, then `Tab` to go to "Discovered devices". When the phone shows up '
        "there, pick it with the arrows and press `Enter` to pair it."
    ),
    "blueman-manager": 'press "Search". When the phone shows up, pick it and press "Pair".',
}
_UNPAIR = {
    "bluetui": 'pick the phone in "Paired Devices", press `u`, then `Tab` to "Yes" and `Enter`.',
    "blueman-manager": 'pick the phone and press "Remove".',
}
_ACCEPT = {
    "bluetui": (
        "Check that `bluetui` and the phone show the same code. Accept on the phone, and press "
        '`Enter` in `bluetui` ("Yes" is already selected). Then quit `bluetui` with `q`.'
    ),
    # The question comes from blueman-applet, the agent of the session.
    "blueman-manager": (
        'Check that the laptop and the phone show the same code: press "Confirm" in '
        "blueman's notification, and accept on the phone."
    ),
}
_ACCEPT_BLUETOOTHCTL = (
    "Check that `bluetoothctl` and the phone show the same code: answer `yes`, and accept "
    "on the phone. Then:\n" + BLUETOOTHCTL_AFTER
)


def _best_tool(tools: list[str] | None) -> str | None:
    tools = pairing_tools() if tools is None else tools
    return tools[0] if tools else None


def _pair_steps(tool: str | None, running: bool = False) -> list[str]:
    """Pairing from the laptop, with `tool`: already open if `running`."""
    if tool in _PAIR:
        where = f"in `{tool}`," if running else f"run `{tool}` and"
        return [f"On the laptop, {where} {_PAIR[tool]}", _ACCEPT[tool]]
    return [
        "On the laptop, with the phone's address in place of AA:BB:CC:DD:EE:FF (`scan on` "
        "shows it):\n" + BLUETOOTHCTL_PAIR,
        _ACCEPT_BLUETOOTHCTL,
    ]


def pairing_help(tools: list[str] | None = None) -> str:
    """How to pair the phone, step by step, with the best tool installed (`tools`, for tests)."""
    tool = _best_tool(tools)
    return "\n".join(
        [
            texts.wrap(texts.TETHERING),
            "Then pair the phone with the laptop:",
            texts.lettered(texts.VISIBLE, *_pair_steps(tool)),
        ]
    )


def repairing_help(phone: Device, tools: list[str] | None = None) -> str:
    """How to pair the phone again, so that BlueZ reads its services again."""
    tool = _best_tool(tools)
    if tool in _UNPAIR:
        unpair = f"On the laptop, unpair the phone: run `{tool}`, {_UNPAIR[tool]}"
    else:
        unpair = f"On the laptop, unpair the phone: `bluetoothctl remove {phone.address}`"
    steps = _pair_steps(tool, running=tool in _UNPAIR)
    return "\n".join(
        [
            texts.wrap(texts.TETHERING),
            "If tethering was already on, or the problem stays, pair the phone again:",
            texts.lettered(unpair, texts.FORGET, texts.VISIBLE, *steps),
        ]
    )


def _offers_network(device: Device) -> bool:
    return device.has_network or device.offers_nap


def choose_phone(devices: list[Device], wanted: str | None) -> Device:
    """
    The phone: the one `wanted` names (a MAC or part of the name) or, if none is
    named, the only paired device that offers a network over Bluetooth.
    """
    paired = [device for device in devices if device.paired]
    if wanted:
        key = wanted.strip().casefold()
        exact = [device for device in paired if device.address.casefold() == key]
        matches = exact or [device for device in paired if key in device.name.casefold()]
        if not matches:
            known = ", ".join(device.label for device in paired) or "none"
            raise ChoiceError(
                f'No paired device matches "{wanted}".\nPaired: {known}.', pairing_help()
            )
        if len(matches) > 1:
            names = ", ".join(device.label for device in matches)
            raise ChoiceError(
                f'"{wanted}" matches several devices: {names}.', "Use its MAC with `--phone`."
            )
        phone = matches[0]
        if not phone.has_network:
            raise ChoiceError(
                f"{phone.label} is paired, but BlueZ does not see its network service (NAP).",
                repairing_help(phone),
            )
        return phone

    candidates = [device for device in paired if _offers_network(device)]
    if len(candidates) == 1:
        phone = candidates[0]
        if not phone.has_network:
            raise ChoiceError(
                f"{phone.label} advertises NAP, but BlueZ has not enabled its network service.",
                repairing_help(phone),
            )
        return phone
    if not candidates:
        others = ", ".join(device.label for device in paired)
        detail = f"\nPaired, without a network: {others}." if others else ""
        raise ChoiceError(
            f"No paired phone offers a network over Bluetooth.{detail}", pairing_help()
        )
    names = ", ".join(device.label for device in candidates)
    raise ChoiceError(
        f"Several devices offer a network: {names}.",
        "Choose one with `--phone`: its MAC, or part of its name.",
    )


class Bus:
    """A connection to the system bus, whose calls do not wait forever."""

    def __init__(self) -> None:
        # ASTERPIPE_DBUS=SESSION (or a bus address) is for the tests, which run
        # a fake BlueZ on a private bus.
        bus = os.environ.get("ASTERPIPE_DBUS", "SYSTEM")
        self.connection: DBusConnection = open_dbus_connection(bus=bus)

    def call(
        self,
        path: str,
        interface: str,
        method: str,
        signature: str | None = None,
        body: tuple = (),
        timeout: float = CALL_TIMEOUT,
    ) -> tuple:
        address = DBusAddress(path, bus_name=BLUEZ, interface=interface)
        message = new_method_call(address, method, signature, body)
        try:
            reply = self.connection.send_and_get_reply(message, timeout=timeout)
        except TimeoutError:
            raise BluezError("timeout", f"BlueZ did not answer within {timeout:g} s") from None
        if reply.header.message_type == MessageType.error:
            name = reply.header.fields.get(HeaderFields.error_name, "error")
            text = str(reply.body[0]).strip() if reply.body else ""
            raise BluezError(name, text)
        return reply.body

    def objects(self) -> dict:
        return self.call("/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects")[0]

    def get(self, path: str, interface: str, name: str):
        value = self.call(path, PROPERTIES, "Get", "ss", (interface, name))[0]
        return value[1]

    def set(self, path: str, interface: str, name: str, signature: str, value) -> None:
        self.call(path, PROPERTIES, "Set", "ssv", (interface, name, (signature, value)))

    def close(self) -> None:
        self.connection.close()


def ensure_powered(bus: Bus, adapter_path: str) -> bool:
    """Power the adapter on if it is off. Returns True if it had to."""
    if bus.get(adapter_path, ADAPTER, "Powered"):
        return False
    bus.set(adapter_path, ADAPTER, "Powered", "b", True)
    return True


class PanLink:
    """The PAN to the phone, which lives as long as `bus` does."""

    def __init__(self, bus: Bus, phone: Device) -> None:
        self.bus = bus
        self.phone = phone
        self.owned = False  # we opened it (and close it on the way out)

    def state(self) -> tuple[bool, str | None]:
        """(connected, interface) according to BlueZ."""
        props = self.bus.call(self.phone.path, PROPERTIES, "GetAll", "s", (NETWORK,))[0]
        return bool(_value(props, "Connected", False)), _value(props, "Interface") or None

    def connect(self) -> str:
        """Connect to the phone's NAP and return the interface (bnep0)."""
        interface = self.bus.call(
            self.phone.path, NETWORK, "Connect", "s", ("nap",), timeout=CONNECT_TIMEOUT
        )[0]
        self.owned = True
        return interface

    def disconnect(self) -> None:
        if not self.owned:
            return
        self.owned = False
        try:
            self.bus.call(self.phone.path, NETWORK, "Disconnect", timeout=5.0)
        except (BluezError, OSError):
            # If it was no longer connected, or BlueZ is gone, there is nothing left to drop.
            pass


def connect_hint(error: BluezError) -> str:
    """What each Connect error usually means, in words."""
    text = f"{error.name} {error.message}".lower()
    if "refused" in text or "not permitted" in text or "notsupported" in text:
        return "Is Bluetooth tethering enabled on the phone?\n" + texts.wrap(
            texts.tethering("To turn it on,")
        )
    if "host is down" in text or "timeout" in text or "page" in text or "abort" in text:
        return "The phone does not answer: is its Bluetooth on, and is it nearby?"
    if "inprogress" in text or "in progress" in text or "busy" in text:
        return "A connection attempt was already under way."
    if "unknownobject" in text or "unknownmethod" in text:
        return "BlueZ no longer knows the phone: was it unpaired?"
    return "Check that Bluetooth tethering is enabled on the phone."
