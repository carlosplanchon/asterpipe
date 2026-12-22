# asterpipe

![The asterpipe banner: GNSS over Bluetooth for Linux, beside an engraving of a woman holding an armillary sphere up to a satellite.](https://raw.githubusercontent.com/carlosplanchon/asterpipe/main/assets/asterpipe_banner.jpg)

[![tests](https://github.com/carlosplanchon/asterpipe/actions/workflows/tests.yml/badge.svg)](https://github.com/carlosplanchon/asterpipe/actions/workflows/tests.yml)
[![PyPI version](https://img.shields.io/pypi/v/asterpipe.svg)](https://pypi.org/project/asterpipe/)
[![Python versions](https://img.shields.io/pypi/pyversions/asterpipe.svg)](https://pypi.org/project/asterpipe/)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](https://opensource.org/licenses/Apache-2.0)
[![DeepWiki](https://img.shields.io/badge/Ask-DeepWiki-0394de.svg?labelColor=1e1b1b)](https://deepwiki.com/carlosplanchon/asterpipe)

Asterpipe turns your Android phone into a wireless GNSS receiver for Linux over Bluetooth PAN. It delivers validated NMEA data to a local gpsd instance without requiring a Wi-Fi connection or altering your system's default network routes.

It handles Bluetooth connectivity, automatic reconnection, network isolation, NMEA normalization, diagnostics, and timestamped GNSS logging.

```text
phone      GNSS → gpsdRelay ──UDP to the broadcast address──┐
                                                            │  Bluetooth PAN
laptop     bnep0 ◄──────────────────────────────────────────┘
           asterpipe: checks each sentence and ends it with CRLF
             └─► gpsd on 127.0.0.1:2947 ─┬─► cgps, gpspipe, other gpsd clients
                                         └─► Asterpipe's optional JSONL log
```

## Why not by hand

By hand, gpsdRelay → PAN → gpsd looks like a few commands, but each one has a gap:

| By hand | What happens | What asterpipe does |
|---|---|---|
| The laptop's IP as gpsdRelay's destination | The phone's DHCP can change it | Uses gpsdRelay's "Select broadcast" (`BCAST:<interface>`) and listens on every address |
| `gpsd udp://<laptop's IP>:5000` | It listens on that IP only, so it gets no broadcasts | gpsd listens on loopback, and asterpipe forwards the NMEA to it |
| Leaving the firewall as it is | firewalld puts `bnep0` in `public`, which rejects the UDP. tcpdump still shows the packets | `setup` creates the `asterpipe` zone, which on `bnep0` only opens the relay's UDP port |
| `dhcpcd bnep0` | By default it also takes the phone's default route and DNS, so the laptop's traffic can go out through the phone and its mobile data | `setup` adds a `.network` file for `bnep*`: an address over DHCP, with no default route, no DNS and no IPv6 |
| gpsdRelay's two NMEA options | "NMEA generation" makes up its own sentences: only `$GPRMC`, without altitude or accuracy | "NMEA relaying" on and "NMEA generation" off (`asterpipe phone`) |
| gpsd reading gpsdRelay's NMEA directly | If Android delivers it without CRLF, gpsd gets not a single position out of it (tested: 0 TPV) | Finds each sentence by its shape, validates the checksum and forwards it ending in CRLF |
| `sudo bt-network` in another terminal | Neither sudo nor bluez-tools is needed | Asks BlueZ for the PAN over D-Bus, holds it, reconnects it if it drops and closes it on exit |

## Requirements

- Linux with BlueZ, systemd-networkd and gpsd:
  - On Arch: `sudo pacman -S --needed bluez bluez-utils gpsd`.
  - On Debian and Ubuntu: `sudo apt install bluez gpsd`. That package also starts the system's
    gpsd at boot, on port 2947, the one asterpipe's gpsd uses: `asterpipe doctor` says how to
    stop it.
- Python 3.11 or newer, and [uv](https://docs.astral.sh/uv/).
- On the phone, [gpsdRelay](https://f-droid.org/packages/io.github.project_kaat.gpsdrelay/).
  What this README says about the app comes from reading the source code of version 2.2.

## Install

```bash
uv tool install asterpipe
```

`uv tool upgrade asterpipe` follows new releases. To work on asterpipe itself, see
[Development](#development).

## The first time

1. **Turn on Bluetooth tethering on the phone**, before pairing it: the laptop reads the
   phone's services when they pair. Search the phone's Settings for "Bluetooth" and pick the
   tethering option, or go to:

   | Phone   | Where                                                                  |
   | ------- | ---------------------------------------------------------------------- |
   | Pixel   | "Network & internet" → "Hotspot & tethering" → "Bluetooth tethering"   |
   | Samsung | "Connections" → "Mobile Hotspot and Tethering" → "Bluetooth tethering" |

   The labels change with the maker and the language; the search works on any phone.

2. **Pair the phone**. On the phone, swipe down from the top of the screen, touch and hold
   the Bluetooth tile, and tap "Pair new device" if it is there; leave that screen open, so
   that the laptop can find the phone. Then, on the laptop:

   - **`bluetui`**: press `s` to scan, then `Tab` to go to "Discovered devices". Pick the
     phone with the arrows and press `Enter`. Check that both show the same code, accept on
     the phone, and press `Enter` in `bluetui` ("Yes" is already selected). Quit with `q`.
   - **`blueman-manager`**: "Search", pick the phone, "Pair", and "Confirm" in blueman's
     notification if the code is the same as the phone's.
   - **`bluetoothctl`**, without them (answer `yes` to `pair` if the code is the same as the
     phone's):

     ```text
     bluetoothctl
       power on
       agent on
       default-agent
       scan on
       pair AA:BB:CC:DD:EE:FF
       trust AA:BB:CC:DD:EE:FF
       scan off
       exit
     ```

   `asterpipe doctor` gives these steps for whichever is installed.

3. **Check what is missing**: `asterpipe doctor`. It changes nothing, needs no root, and
   ends with the next steps to take, in order.

4. **Install the network and firewall settings**, once, as root. Use the full path, because
   `sudo` may not search `~/.local/bin`; run without root, `asterpipe setup` prints the
   exact command. It writes three things:

   - `/etc/systemd/network/10-asterpipe-bnep.link`, so that udev keeps the name `bnep0`.
     Without it, udev may rename it after the Bluetooth adapter's USB path (for example
     `enp0s20f0u10`), and then neither of the next two applies to it;
   - `/etc/systemd/network/60-asterpipe-bnep.network`: `bnep*` takes an address from the
     phone, with no default route, DNS or IPv6;
   - the firewalld zone `asterpipe`, which on `bnep0` only lets gpsdRelay's UDP in.


   ```bash
   asterpipe setup --dry-run          # what it will do
   sudo ~/.local/bin/asterpipe setup
   ```

5. **Set up gpsdRelay**: `asterpipe phone` gives the steps, with the app's exact labels.
   "Select broadcast" only lists the networks that are up, with an address, when it opens.
   So do this step with `asterpipe up` running, after it shows the laptop's IP: then it
   names the address to pick (the interface is usually `bt-pan`).

## Everyday use

Turn on location and Bluetooth tethering on the phone (see [step 1](#the-first-time)).
On the laptop, run `asterpipe up` for a live feed. Add `--log` and a filename to record
the session as well.

```bash
asterpipe up --log gps.jsonl
```

When it shows the laptop's IP ("IP … on bnep0"), start (or restart) the gpsdRelay service.
In broadcast mode, the app resolves the address when the service starts, and the phone's
end of the PAN only has its address once the laptop has its own.

```text
16:15:21 asterpipe 0.1.0 · gpsdRelay over UDP (broadcast), port 5000 · gpsd on 127.0.0.1:2947
16:15:21 Phone: Pixel (AA:BB:CC:DD:EE:01)
16:15:21 Connecting to Pixel over Bluetooth…
16:15:24 Bluetooth connected: Pixel → bnep0
16:15:25 IP 192.168.44.23/24 on bnep0
         Now start (or restart) the service in gpsdRelay.
         The first time, choose in its "Select broadcast" the interface with 192.168.44.255
         (usually bt-pan).
16:15:31 Receiving NMEA from the phone.
16:15:31 First fix 3D: -34.866667, -56.166667 (±5 m)
BT bnep0 192.168.44.23 · 4.8 NMEA/s · fix 3D 14/27 sat ±5 m · gpsd :2947
```

The last line is rewritten in place. Ctrl+C closes the PAN (if asterpipe opened it), stops
gpsd and sums up the session. If Bluetooth drops, it reconnects on its own. If no data
arrives, it says what to check.

Connect any gpsd client to `127.0.0.1:2947`. In another terminal, run `cgps -s` to see
the current fix or `gpspipe -w` to stream JSON reports. Use `asterpipe status` to check
the Bluetooth connection and the incoming data.

With `asterpipe up` running, `asterpipe doctor` also checks the session itself: that
systemd-networkd configures the PAN with asterpipe's file (a `.network` file that sorts
first and matches `bnep*` would take it, maybe with a default route through the phone), that
NMEA is arriving, that the fix is valid and recent, how often positions arrive, and how late
(see the lag, below).

On a terminal, the output is in colour: green for what works, yellow for what needs a look,
red for what stops it, and cyan for commands to type. `NO_COLOR=1` turns colours off, and
they are off whenever the output goes to a file or a pipe.

## The logs

- **`--log gps.jsonl`** appends one JSON object per gpsd TPV report, and the clock's own. Asterpipe adds
  `received`, the local arrival time with milliseconds and a UTC offset. The `time` field
  gives the GNSS time in UTC. Some reports have no fix (`mode` 1), and the first may
  lack `time` until gpsd knows the date.
  It also adds `received_boottime`, the same arrival in seconds since the laptop started, and
  `boot_id`, which says which start. Nothing sets that clock, so it lines this log up with
  another one from the same laptop even if NTP moves the time of day halfway through.
  A line of class `CLOCK` at the start, every minute and at the end says whether the clock is
  `synchronized` and, with systemd-timesyncd, when it last was (`last_sync`). If the clock is
  set during the session, `moved_s` says by how much. If positions start arriving over 2 s
  later or sooner than the minute before, `arrival_shift_s` says so: the phone's GNSS time
  jumped, or it holds them back differently. `asterpipe up` warns of each, log or no log.
- **`--log-sky`** includes SKY reports (satellites and DOP) in the same log.
- **`--raw nmea.txt`** appends each NMEA sentence preceded by its arrival time and a tab.

This `jq` command lists only reports with a position fix.

```bash
jq -c 'select(.mode >= 2) | {received, time, lat, lon, eph}' gps.jsonl
```

**Geotagging measurements.** To match a sensor reading to a position, convert the
reading's timestamp to UTC and compare it with `time`. Synchronize the clock that
timestamps the readings. If you record them on the laptop, `asterpipe doctor` checks
that clock. If they also carry `CLOCK_BOOTTIME`, as Enodia's do, match them through
`received_boottime` instead: `enodia --geotag` does. At walking pace, a one-second mismatch can shift a reading by about 1.4 m.
The fix itself may be off by several metres. Check `eph` for the estimated horizontal
error when available.

**Lag.** The difference between `received` and `time` includes delays on the phone,
over Bluetooth and in gpsd. While `asterpipe up` runs, `asterpipe status` and
`asterpipe doctor` show the median lag for up to 60 recent fixes. If the laptop's
clock is out of sync, the reported lag includes that clock error.

**Bursts.** Android's battery restrictions can delay several seconds of NMEA data and
deliver it all at once. The fixes keep their original GNSS timestamps, so Asterpipe
uses `time` to measure the fix rate. If `asterpipe doctor` reports "Positions arrive in
bursts", it explains how to lift the restrictions for gpsdRelay. You can also find
those steps in `asterpipe phone`.

## TCP mode

```bash
asterpipe up --tcp
```

gpsdRelay listens ("TCP Server", IPv4 `0.0.0.0`; see `asterpipe phone --tcp`), and the
laptop connects to the phone's IP, which it gets from systemd-networkd. For:

- no firewall changes needed;
- the start-up order does not matter.

Against, going by the app's code:

- while it runs, it listens on every network the phone is on;
- on reconnect it delivers up to 30 old queued sentences (asterpipe drops the first second
  of each connection).

## Without Bluetooth

`--no-bluetooth` only receives and feeds gpsd: for example with USB tethering (no 2.4 GHz
radio involved), or for testing. `--iface usb0` limits which interface data is accepted from.
In TCP mode it also needs `--phone-ip`.

## Troubleshooting

- **"No paired phone offers a network over Bluetooth"**: pair it with tethering turned on.
  If it was paired before, unpair it on both sides (on the laptop in `bluetui` or
  `blueman-manager`, or with `bluetoothctl remove MAC`; on the phone with "Forget", or
  "Unpair" on Samsung) and pair it again with tethering on, so that BlueZ reads its services
  again.
- **"Cannot connect, still trying: … Connection refused"**: Bluetooth tethering is off.
  asterpipe keeps trying on its own.
- **"udev renamed bnep0 to enp0s20f0u10"** (or another `en…` name): `setup` is from before
  the `.link` file. With the new name, a generic `.network` file (`Name=en*`) took the PAN,
  with a default route: the laptop's traffic went out through the phone, using its mobile
  data. `asterpipe up` now closes such a PAN at once. Run `setup` again, then
  `asterpipe up`.
- **`bt-pan` is not in "Select broadcast"**: the list only has the networks that are up,
  with an address, when it opens. Start `asterpipe up`, wait for "IP … on bnep0", and
  open "Select broadcast" again: `up` names the address to pick.
- **"bnep0 gets no IP address"**: `setup` has not been run, or the phone's DHCP does not
  answer (`networkctl status bnep0`).
- **"No data from the phone"**: restart the gpsdRelay service. If that does not help, run
  `asterpipe doctor`. `--raw` and `tcpdump -ni bnep0 udp port 5000` show whether packets
  arrive, but tcpdump sees them before the firewall does.
- **"Data is arriving, but the phone has no fix yet"**: it needs to see the sky.
- **"The PAN came up as bnep1"**: the zone covers `bnep0`. The message includes the command
  for that session; if it keeps happening, add the interface to the zone permanently.
- **Port 2947 is taken**: that is the system gpsd (`gpsd.socket`). Stop it, or use
  `--gpsd-port`.

## What is tested and what is not

Tested on this machine (`uv run pytest`):

- the NMEA handling, with and without CRLF;
- the UDP bridge, with its interface filter;
- TCP mode, with the old backlog and the reconnection;
- a real gpsd 3.28;
- the logs;
- the clean-up on exit;
- the whole Bluetooth cycle (refused attempt, connection, drop, reconnection and close)
  against a simulated BlueZ on a private D-Bus bus (`tests/fake_bluez.py`).

**Tested with a phone**, a Redmi Note 13 Pro 5G (HyperOS 3.0.304.0), with gpsdRelay over
UDP broadcast:

- the PAN, asked of BlueZ without sudo;
- `bnep0` keeping its name with the `.link` file. Before that file existed, udev renamed it
  to `enp0s20f0u10` (see Troubleshooting);
- the address over DHCP, with no default route and no DNS through the phone;
- the UDP through the `asterpipe` firewalld zone;
- the NMEA into gpsd, up to a 3D fix.

That phone sent its NMEA in bursts, between 0.15 and 14 s late (see "Bursts", above).

**Not tested with hardware**:

- TCP mode with a phone;
- tethering without mobile data;
- whether lifting gpsdRelay's battery limits stops the bursts;
- whether your phone delivers its NMEA with or without CRLF;
- how Bluetooth traffic affects Wi-Fi scans on a shared Wi-Fi and Bluetooth chip
  such as the MT7921.

## Uninstall

```bash
sudo ~/.local/bin/asterpipe setup --remove
uv tool uninstall asterpipe
```

## Development

```bash
git clone https://github.com/carlosplanchon/asterpipe
cd asterpipe
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run ty check asterpipe
```

`uv run asterpipe` runs the clone's code. For the installed `asterpipe` to run it too, also
under `sudo`, install the clone in its place, editable: `uv tool install -e .`. Code changes
then apply without reinstalling.

The integration tests need `gpsd` and `dbus-daemon`; without them, they are skipped. The
`ASTERPIPE_DBUS` variable (`SESSION` or a bus address) exists for those tests: it makes
asterpipe talk to the simulated BlueZ instead of the system's.

## Origins

Asterpipe was originally developed to provide an independent GNSS reference for [Enodia](https://github.com/carlosplanchon/enodia), a Wi-Fi-based positioning system, while keeping the laptop's wireless interface available for radio surveying.

Asterpipe is a standalone tool and does not require Enodia.
