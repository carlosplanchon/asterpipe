"""
A fake BlueZ, to test the PAN state machine without a phone.

It takes the name org.bluez on whatever session bus it is given (in the tests, a
private one), publishes an adapter and a phone with Network1, and records every
Connect, Disconnect and simulated drop in a JSON Lines file.
"""

from __future__ import annotations

import argparse
import json
import time

from jeepney import HeaderFields, MessageType, new_error, new_method_return
from jeepney.bus_messages import message_bus
from jeepney.io.blocking import open_dbus_connection

ADAPTER_PATH = "/org/bluez/hci0"
PHONE_PATH = "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_01"
NAP = "00001116-0000-1000-8000-00805f9b34fb"
PHONE_NAME = "Test phone"


class FakeBluez:
    def __init__(self, args) -> None:
        self.args = args
        self.connected = False
        self.connected_at = 0.0
        self.failures_left = args.fail_first
        self.dropped = False
        self.events = open(args.events, "a", encoding="utf-8")

    def note(self, **event) -> None:
        self.events.write(json.dumps(event) + "\n")
        self.events.flush()

    def network(self) -> dict:
        props = {"Connected": ("b", self.connected)}
        if self.connected:
            props |= {"Interface": ("s", self.args.interface), "UUID": ("s", NAP)}
        return props

    def properties(self, path: str, interface: str) -> dict | None:
        if path == ADAPTER_PATH and interface == "org.bluez.Adapter1":
            return {
                "Address": ("s", "F8:89:D2:00:00:01"),
                "Alias": ("s", "notebook"),
                "Powered": ("b", True),
            }
        if path == PHONE_PATH and interface == "org.bluez.Device1":
            return {
                "Address": ("s", "AA:BB:CC:DD:EE:01"),
                "Alias": ("s", PHONE_NAME),
                "Adapter": ("o", ADAPTER_PATH),
                "Paired": ("b", True),
                "UUIDs": ("as", [NAP]),
            }
        if path == PHONE_PATH and interface == "org.bluez.Network1":
            return self.network()
        return None

    def objects(self) -> dict:
        return {
            ADAPTER_PATH: {
                "org.bluez.Adapter1": self.properties(ADAPTER_PATH, "org.bluez.Adapter1")
            },
            PHONE_PATH: {
                "org.bluez.Device1": self.properties(PHONE_PATH, "org.bluez.Device1"),
                "org.bluez.Network1": self.network(),
            },
        }

    def handle(self, msg):
        fields = msg.header.fields
        path = fields.get(HeaderFields.path)
        interface = fields.get(HeaderFields.interface)
        member = fields.get(HeaderFields.member)
        if interface == "org.freedesktop.DBus.ObjectManager" and member == "GetManagedObjects":
            return new_method_return(msg, "a{oa{sa{sv}}}", (self.objects(),))
        if interface == "org.freedesktop.DBus.Properties":
            props = self.properties(path, msg.body[0])
            if props is None:
                return new_error(msg, "org.freedesktop.DBus.Error.InvalidArgs", "s", ("No such",))
            if member == "GetAll":
                return new_method_return(msg, "a{sv}", (props,))
            if member == "Get" and msg.body[1] in props:
                return new_method_return(msg, "v", (props[msg.body[1]],))
            if member == "Set":
                return new_method_return(msg)
        if interface == "org.bluez.Network1" and path == PHONE_PATH:
            if member == "Connect":
                if self.failures_left > 0:
                    self.failures_left -= 1
                    self.note(event="Connect", result="refused")
                    return new_error(msg, "org.bluez.Error.Failed", "s", ("Connection refused",))
                self.connected, self.connected_at = True, time.monotonic()
                self.note(event="Connect", result=self.args.interface)
                return new_method_return(msg, "s", (self.args.interface,))
            if member == "Disconnect":
                self.connected = False
                self.note(event="Disconnect")
                return new_method_return(msg)
        return new_error(msg, "org.freedesktop.DBus.Error.UnknownMethod", "s", ("no",))

    def tick(self) -> None:
        if (
            self.args.drop_after is not None
            and self.connected
            and not self.dropped
            and time.monotonic() - self.connected_at > self.args.drop_after
        ):
            self.connected, self.dropped = False, True
            self.note(event="drop")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--events", required=True)
    parser.add_argument("--fail-first", type=int, default=0)
    parser.add_argument("--drop-after", type=float)
    parser.add_argument("--interface", default="lo")
    args = parser.parse_args()
    connection = open_dbus_connection(bus="SESSION")
    connection.send_and_get_reply(message_bus.RequestName("org.bluez"), timeout=5)
    bluez = FakeBluez(args)
    print("ready", flush=True)
    while True:
        bluez.tick()
        try:
            msg = connection.receive(timeout=0.2)
        except TimeoutError:
            continue
        if msg.header.message_type == MessageType.method_call:
            connection.send(bluez.handle(msg))


if __name__ == "__main__":
    main()
