"""Instructions for the phone, using gpsdRelay's and Android's exact UI labels."""

from __future__ import annotations

import re
import string
import textwrap

from asterpipe.style import Style

# Wrapped instructions stay within 100 columns after doctor's or up's indent.
WIDTH = 88
# A `command`, or a "label" or a path of them ("A" → "B"), is never split across lines.
_KEEP_TOGETHER = re.compile(r'`[^`\n]+`|"[^"\n]+"(?: → "[^"\n]+")*')

# Where Android keeps the switch, from Google's and Samsung's help. The labels change with
# the maker and the language, but searching Settings for "Bluetooth" works on any phone.
TETHERING_WHERE = 'search Settings for "Bluetooth" and pick the tethering option, or go to:'
TETHERING_PATHS = (
    'Pixel:   "Network & internet" → "Hotspot & tethering" → "Bluetooth tethering"',
    'Samsung: "Connections" → "Mobile Hotspot and Tethering" → "Bluetooth tethering"',
)


def _with_paths(lead: str, where: str, paths: tuple[str, ...]) -> str:
    """`lead` and `where` as one sentence, then the menu paths, one per line."""
    return f"{lead} {where}\n" + "\n".join(f"  {path}" for path in paths)


def tethering(lead: str) -> str:
    """`lead`, then where the tethering switch is."""
    return _with_paths(lead, TETHERING_WHERE, TETHERING_PATHS)


TETHERING = tethering("Turn on Bluetooth tethering on the phone:")
# Other devices can find an Android phone while its Bluetooth settings are open.
VISIBLE = (
    "On the phone, swipe down from the top of the screen, touch and hold the Bluetooth tile, "
    'and tap "Pair new device" if it is there. Leave that screen open, so that the laptop '
    "can find the phone."
)
FORGET = (
    "On the phone, unpair the laptop too, if it is listed. In Settings:\n"
    '  Pixel:   "Connected devices" → ⚙ next to the laptop → "Forget"\n'
    '  Samsung: "Connections" → "Bluetooth" → ⚙ next to the laptop → "Unpair"'
)

PERMISSIONS = 'gpsdRelay permissions: precise location, and "Allow all the time".'

# Where Android lets an app work in the background without battery limits, from its App
# info: Google's help (Pixel), Samsung's community, and Xiaomi's FAQs (HyperOS 2 and 3).
# Without it, Android holds the NMEA back and sends it in bursts, seconds late.
BATTERY_WHERE = 'touch and hold its icon, tap "App info", and then:'
BATTERY_PATHS = (
    'Pixel:   "App battery usage" → "Allow background usage" → "Unrestricted"',
    'Samsung: "Battery" → "Unrestricted"',
    'Xiaomi:  "Power" (or "Battery saver") → "No restrictions", and turn on "Autostart"',
)


def battery(lead: str) -> str:
    """`lead`, then how to lift gpsdRelay's battery limits."""
    return _with_paths(lead, BATTERY_WHERE, BATTERY_PATHS)


BATTERY = battery("On the phone, let gpsdRelay work in the background without battery limits:")


def wrap(text: str, first: str = "", rest: str = "", width: int = WIDTH) -> str:
    """
    `text` wrapped, with `first` and `rest` as the indents of its first and other lines.
    Lines that start with a space (commands to type, menu paths) are kept as they are.
    """
    lines: list[str] = []
    for line in text.split("\n"):
        indent = rest if lines else first
        if line.startswith(" "):
            lines.append(indent + line)
            continue
        kept = _KEEP_TOGETHER.sub(lambda match: match.group(0).replace(" ", "\0"), line)
        wrapped = textwrap.wrap(
            kept,
            width=width,
            initial_indent=indent,
            subsequent_indent=rest,
            break_long_words=False,
            break_on_hyphens=False,
        )
        lines.extend(part.replace("\0", " ") for part in wrapped)
    return "\n".join(lines)


def lettered(*steps: str) -> str:
    """Steps a, b, c..., each wrapped under its letter."""
    return "\n".join(
        wrap(step, f"{letter}. ", "   ")
        for letter, step in zip(string.ascii_lowercase, steps, strict=False)
    )


def phone_setup(tcp: bool, port: int, style: Style | None = None) -> str:
    style = style or Style()
    once = style.paint("On the phone, once:", "bold")
    outing = style.paint("Every outing:", "bold")
    start = ", and start gpsdRelay (in any order)" if tcp else ""
    first = wrap(
        tethering(f"Turn on location and Bluetooth tethering{start}. For tethering,"),
        "  1. ",
        "     ",
    )
    permissions = wrap(
        battery(f"{PERMISSIONS} And no battery limits in the background:"), "  1. ", "     "
    )
    if tcp:
        text = f"""\
{once}
{permissions}
  2. In gpsdRelay, "+" → "TCP Server". IPv4: 0.0.0.0. Port: {port}.
     "NMEA relaying": on. "NMEA generation": off.
     Note: while it runs, it listens on every network the phone is on, not just Bluetooth.
{outing}
{first}
  2. On the laptop: `asterpipe up --tcp`"""
    else:
        text = f"""\
{once}
{permissions}
  2. In gpsdRelay, "+" → "UDP Server".
  3. With "`asterpipe up`" running, wait until it shows the laptop's IP. Then tap
     "Select broadcast" and pick the interface with the address it names (usually
     bt-pan). The list only has the networks that are up when it opens.
  4. Port: {port}. "NMEA relaying": on. "NMEA generation": off.
{outing}
{first}
  2. On the laptop: `asterpipe up`
  3. When it shows the laptop's IP, **start (or restart) the gpsdRelay service**:
     the broadcast address is resolved when the service starts."""
    return style.text(text)


def start_relay(broadcast: str) -> str:
    """
    Once the laptop has its IP, the phone's end of the PAN has its address too: gpsdRelay
    can resolve its broadcast address, and lists the interface in "Select broadcast".
    """
    return "**Now start (or restart) the service in gpsdRelay.**\n" + wrap(
        f'The first time, choose in its "Select broadcast" the interface with {broadcast} '
        "(usually bt-pan)."
    )


def silence_hint_udp(port: int) -> str:
    return f"""\
No data from the phone. In gpsdRelay:
  · the server must be "UDP Server", with "Select broadcast" → the tethering
    interface (bt-pan), Port {port} and "NMEA relaying" on;
  · if the service was already running before the laptop got its IP, **restart it**:
    the broadcast address is resolved when it starts."""
