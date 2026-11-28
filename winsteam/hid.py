"""
winsteam_hid.py: list the HID devices attached to this machine, and work out
which of them a WinSteam session hands to Windows as raw HID
(PROTON_ENABLE_HIDRAW).

Two sources feed that list:

  the user's own list   WINSTEAM_HIDRAW, chosen in Settings from what is
                        plugged in rather than typed from memory.
  Steam Input devices   whatever the kernel's hid-steam driver handles, unless
                        WINSTEAM_HIDRAW_AUTO=0. Which devices those are is
                        asked of the kernel, not listed here: the ones the
                        driver is bound to now, and the products its module
                        says it binds, so that a controller plugged in after
                        the session started is covered too.

Why Steam Input devices need it: each controller interface also describes
itself as a mouse and a keyboard (the firmware's lizard mode), and Wine does
not hand a raw-HID mouse or keyboard to Windows unless told to. Without the
entry the Windows client sees only the receiver's control interface, keeps
the controller "disconnected", and games get a plain XInput pad with no Steam
Input: no per-game layout, no trackpads, no Steam button. With it the client
reads the controller itself (measured on a Steam Controller on its wireless
puck; the comment in run-winsteam-safe.sh has the details).

Why not simply every device: PROTON_ENABLE_HIDRAW=1 turns *every* HID device
into raw HID, and a game that enumerates HID at startup then has to walk all
of them -- on the machine this was written on the puck plus a wireless
receiver, mouse, headset and RGB node.

The interface count listed for a device is its number of entries under
/sys/bus/hid/devices, which is not always its number of USB interfaces: with
hid-steam bound, the puck's five interfaces are listed as nine.

    winsteam_hid.py            human-readable list
    winsteam_hid.py --json     machine-readable, for the GUI
    winsteam_hid.py raw-list   what a session would pass: the value on the
                               first line, where it came from on the second
"""
import json
import os
import re
import sys
from pathlib import Path
from typing import TypedDict

from winsteam.env import load_config

SYS_HID = Path("/sys/bus/hid/devices")


def hid_root():
    """Where the HID devices are listed.

    WINSTEAM_SYS_HID overrides it, the way XDG_DATA_HOME overrides where the
    icons go: without a seam, this cannot be pointed at a container's own /sys
    or anywhere else the tree is mounted.
    """
    override = os.environ.get("WINSTEAM_SYS_HID")
    return Path(override) if override else SYS_HID


# The kernel driver for Valve's controllers. A device it is bound to speaks
# the Steam Controller protocol, which is what the Windows client's Steam
# Input reads. The driver's name is the whole rule: no vendor or product is
# named in this file.
STEAM_INPUT_DRIVER = "hid-steam"

# Wine reads PROTON_ENABLE_HIDRAW into a buffer of this many characters, and
# a value that does not fit is not truncated: the query fails and the whole
# list is ignored (dlls/winebus.sys/main.c, is_hidraw_enabled).
RAW_LIST_LIMIT = 1023

# "alias hid:b0003g*v000028DEp00001304 hid_steam" in modules.alias. A
# wildcard vendor or product names no device and is skipped.
_HID_ALIAS = re.compile(
    r"^alias\s+hid:b[0-9A-Fa-f*]+g[0-9A-Fa-f*]+"
    r"v([0-9A-Fa-f]{8})p([0-9A-Fa-f]{8})\s+(\S+)\s*$")


def vidpid_tag(vid, pid):
    """A device as PROTON_ENABLE_HIDRAW spells it. Wine formats each device
    the same way and looks for it in the list, so the shape is not free."""
    return f"0x{vid:04X}/0x{pid:04X}"


def driver_of(d):
    """The kernel driver bound to one HID device, or "" for none."""
    try:
        return os.path.basename(os.readlink(d / "driver"))
    except OSError:
        return ""


def modules_alias_path() -> Path:
    """The running kernel's table of which module binds which device.

    WINSTEAM_MODULES_ALIAS overrides it, for the same reason WINSTEAM_SYS_HID
    exists.
    """
    override = os.environ.get("WINSTEAM_MODULES_ALIAS")
    if override:
        return Path(override)
    return Path("/lib/modules") / os.uname().release / "modules.alias"


def driver_module(driver):
    """The module a HID driver comes from, as the kernel names it."""
    try:
        return os.path.basename(
            os.readlink(hid_root().parent / "drivers" / driver / "module"))
    except OSError:
        return driver.replace("-", "_")


def driver_products(driver: str = STEAM_INPUT_DRIVER) -> list[str]:
    """Every product the driver's module says it binds, plugged in or not.

    Empty when the table cannot be read or does not list the module, which
    is the case for a driver built into the kernel: the devices bound now
    are then all there is to go on.
    """
    module = driver_module(driver)
    try:
        text = modules_alias_path().read_text(errors="replace")
    except OSError:
        return []
    found: set[str] = set()
    for line in text.splitlines():
        m = _HID_ALIAS.match(line)
        if m and m.group(3) == module:
            found.add(vidpid_tag(int(m.group(1), 16), int(m.group(2), 16)))
    return sorted(found)

# HID usage pages worth calling out, so the list is skimmable.
KIND = {
    (0x01, 0x02): "mouse",
    (0x01, 0x04): "joystick",
    (0x01, 0x05): "gamepad",
    (0x01, 0x06): "keyboard",
    (0x01, 0x07): "keypad",
    (0x0C, 0x01): "consumer",
}


def read(p, default=""):
    try:
        return p.read_text(errors="replace").strip()
    except OSError:
        return default


def parse_uevent(d: Path) -> dict[str, str] | None:
    """The KEY=VALUE settings in a device's uevent.

    None when the file is there and cannot be read, which is not the same as
    a device with nothing in it: an unreadable one otherwise disappears from
    the listing with nothing said, on exactly the hardened /sys or container
    where this tool is most needed.
    """
    try:
        text = (d / "uevent").read_text(errors="replace")
    except FileNotFoundError:
        return {}
    except OSError:
        return None
    out: dict[str, str] = {}
    for line in text.splitlines():
        key, separator, value = line.partition("=")
        # Anything that is not KEY=VALUE is not a setting. Storing it as a key
        # with an empty value invented settings the file never carried, blank
        # lines included.
        if not separator or not key.strip():
            continue
        out[key.strip()] = value
    return out


def guess_kind(d: Path) -> str:
    """Best-effort device class from the report descriptor's usage page/usage."""
    try:
        blob = (d / "report_descriptor").read_bytes()
    except OSError:
        return ""
    page: int | None = None
    usage: int | None = None
    i = 0
    while i < len(blob) and i < 64:
        b = blob[i]
        size = b & 3
        size = 4 if size == 3 else size
        tag = b & 0xFC
        val = int.from_bytes(blob[i + 1:i + 1 + size], "little") if size else 0
        if tag == 0x04 and page is None:      # Usage Page
            page = val
        elif tag == 0x08 and usage is None:   # Usage
            usage = val
        if page is not None and usage is not None:
            break
        i += 1 + size
    if page is None or usage is None:
        return ""
    return KIND.get((page, usage), "")


class HidDevice(TypedDict):
    """One device of scan(), as `winsteam_hid.py --json` prints it."""
    vidpid: str         # "0x28DE/0x1304", the form PROTON_ENABLE_HIDRAW takes
    vendor: str         # "28de"
    product: str        # "1304"
    name: str
    interfaces: int     # its entries under /sys/bus/hid/devices
    kinds: list[str]    # what its report descriptors say it is
    steam_input: bool   # hid-steam is bound to one of its interfaces


class RawHidAnswer(TypedDict):
    """What raw_hid() decides; its docstring says what each list holds."""
    every: bool
    auto: bool
    chosen: list[str]
    bound: list[str]
    known: list[str]
    dropped: list[str]


def devices() -> list[HidDevice]:
    """Every HID device that could be read."""
    return scan()[0]


def scan() -> tuple[list[HidDevice], list[Path]]:
    """(devices, unreadable) -- what was found, and what could not be asked."""
    out: list[HidDevice] = []
    unreadable: list[Path] = []
    root = hid_root()
    if not root.is_dir():
        return out, unreadable
    seen: dict[str, HidDevice] = {}
    for d in sorted(root.iterdir()):
        ue = parse_uevent(d)
        if ue is None:
            unreadable.append(d)
            continue
        # HID_ID looks like "0003:000028DE:00001304" (bus:vendor:product)
        m = re.match(r"^([0-9a-fA-F]+):([0-9a-fA-F]+):([0-9a-fA-F]+)$", ue.get("HID_ID", ""))
        if not m:
            continue
        vid, pid = int(m.group(2), 16), int(m.group(3), 16)
        name = ue.get("HID_NAME", d.name)
        tag = vidpid_tag(vid, pid)
        rec = seen.get(tag)
        if rec is None:
            rec = {"vidpid": tag, "vendor": f"{vid:04x}", "product": f"{pid:04x}",
                   "name": name, "interfaces": 0, "kinds": [],
                   "steam_input": False}
            seen[tag] = rec
            out.append(rec)
        rec["interfaces"] += 1
        # One interface bound is enough: the driver takes the controller
        # interfaces and may leave another of the same device alone.
        if driver_of(d) == STEAM_INPUT_DRIVER:
            rec["steam_input"] = True
        k = guess_kind(d)
        if k and k not in rec["kinds"]:
            rec["kinds"].append(k)
    return out, unreadable


def raw_hid(explicit: str = "", auto: bool = True) -> RawHidAnswer:
    """What a session passes as PROTON_ENABLE_HIDRAW, and why.

    explicit is WINSTEAM_HIDRAW: a comma-separated device list, or "1" for
    every device. auto is WINSTEAM_HIDRAW_AUTO. The answer keeps the three
    sources apart so the caller can say where each entry came from:

        chosen   the user's own entries, as written
        bound    Steam Input devices plugged in now
        known    products the driver would bind when plugged in
        dropped  known products left out because the list would not fit
    """
    chosen = list(dict.fromkeys(
        value.strip() for value in explicit.split(",") if value.strip()))
    answer: RawHidAnswer = {"every": "1" in chosen, "auto": bool(auto),
                            "chosen": chosen, "bound": [], "known": [],
                            "dropped": []}
    if answer["every"]:
        answer["chosen"] = ["1"]
        return answer
    if not auto:
        return answer
    have = {value.upper() for value in chosen}

    def add(tag, to):
        if tag.upper() not in have:
            have.add(tag.upper())
            to.append(tag)

    for dev in devices():
        if dev["steam_input"]:
            add(dev["vidpid"], answer["bound"])
    for tag in driver_products():
        add(tag, answer["known"])
    # A product that is not plugged in is the one thing that can be left out
    # without changing anything now, so those go first when the list is long.
    while answer["known"] and len(raw_hid_value(answer)) > RAW_LIST_LIMIT:
        answer["dropped"].insert(0, answer["known"].pop())
    return answer


def raw_hid_value(answer: RawHidAnswer) -> str:
    """The PROTON_ENABLE_HIDRAW value for an answer of raw_hid()."""
    return ",".join(answer["chosen"] + answer["bound"] + answer["known"])


def raw_hid_reason(answer: RawHidAnswer) -> str:
    """One line for the session log: which entry came from where."""
    if answer["every"]:
        return "every HID device, as configured"
    parts = []
    if answer["chosen"]:
        parts.append(f"{len(answer['chosen'])} configured")
    if answer["bound"]:
        parts.append(f"{', '.join(answer['bound'])} automatic, handled by "
                     f"{STEAM_INPUT_DRIVER}")
    if answer["known"]:
        parts.append(f"{len(answer['known'])} more that {STEAM_INPUT_DRIVER} "
                     "handles when plugged in")
    if answer["dropped"]:
        parts.append(f"{len(answer['dropped'])} left out, the list was full")
    if not answer["auto"]:
        parts.append("Steam Input devices are not added: "
                     "WINSTEAM_HIDRAW_AUTO=0")
    elif not answer["bound"] and not answer["known"]:
        parts.append(f"no device handled by {STEAM_INPUT_DRIVER} was found")
    if len(raw_hid_value(answer)) > RAW_LIST_LIMIT:
        parts.append(f"TOO LONG: Wine ignores a list of more than "
                     f"{RAW_LIST_LIMIT} characters")
    return "; ".join(parts)


def _setting(name, default=""):
    """A setting as winsteam-env.sh resolves it: the environment unless it
    is empty, then the config file. The session scripts export both settings;
    a person running this by hand has only the file."""
    value = os.environ.get(name)
    if value:
        return value
    return load_config().get(name, default)


def raw_list_main() -> int:
    answer = raw_hid(_setting("WINSTEAM_HIDRAW"),
                     _setting("WINSTEAM_HIDRAW_AUTO", "1") != "0")
    print(raw_hid_value(answer))
    print(raw_hid_reason(answer))
    return 0


def main(argv: list[str]) -> int:
    if "raw-list" in argv[1:]:
        return raw_list_main()
    devs, unreadable = scan()
    for path in unreadable:
        print(f"  warning: {path} could not be read, so it is not listed",
              file=sys.stderr)
    if "--json" in argv:
        json.dump(devs, sys.stdout, indent=1)
        print()
        # The same answer the human form gives: an empty bus is a machine with
        # no HID devices on it, and a caller has to be able to tell.
        return 0 if devs else 1
    if not devs:
        print("no HID devices found (is /sys/bus/hid mounted?)")
        return 1
    print(f"{'VID/PID':<16} {'ifaces':>6}  {'kinds':<22} name")
    for d in devs:
        mark = "  [Steam Input]" if d["steam_input"] else ""
        print(f"{d['vidpid']:<16} {d['interfaces']:>6}  "
              f"{','.join(d['kinds']) or '-':<22} {d['name'][:44]}{mark}")
    print("\nPick the controller(s) that need raw HID; several can be "
          "comma-separated.\nDevices marked [Steam Input] are passed "
          "automatically unless WINSTEAM_HIDRAW_AUTO=0.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
