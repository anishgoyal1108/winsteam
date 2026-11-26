"""
winsteam_hid.py: list the HID devices attached to this machine, so the
PROTON_ENABLE_HIDRAW list can be chosen from what is actually plugged in rather
than typed from memory.

Why this is a per-user setting and not a constant: which controller needs raw
HID depends on the hardware. A Steam Controller on its puck (0x28DE/0x1304)
does. Without it the Windows client sees only the puck's control interface, and
the controller reaches games as a plain XInput pad with no Steam Input; with it
the client reads the controller slots and Steam Input works (measured
2026-11-26 on wineland-11.0-20261124; the comment in run-winsteam-safe.sh has
the details).

Scoping it matters, too. PROTON_ENABLE_HIDRAW=1 turns *every* HID device into
raw HID, and a game that enumerates HID at startup then has to walk all of them
-- on this machine the puck plus a wireless receiver, mouse, headset and RGB
node.

The interface count listed for a device is its number of entries under
/sys/bus/hid/devices, which is not always its number of USB interfaces: with
hid-steam bound, the puck's five interfaces are listed as nine.

    winsteam_hid.py            human-readable list
    winsteam_hid.py --json     machine-readable, for the GUI
"""
import json
import os
import re
import sys
from pathlib import Path

SYS_HID = Path("/sys/bus/hid/devices")


def hid_root():
    """Where the HID devices are listed.

    WINSTEAM_SYS_HID overrides it, the way XDG_DATA_HOME overrides where the
    icons go: without a seam, this cannot be pointed at a container's own /sys
    or anywhere else the tree is mounted.
    """
    override = os.environ.get("WINSTEAM_SYS_HID")
    return Path(override) if override else SYS_HID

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


def parse_uevent(d):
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
    out = {}
    for line in text.splitlines():
        key, separator, value = line.partition("=")
        # Anything that is not KEY=VALUE is not a setting. Storing it as a key
        # with an empty value invented settings the file never carried, blank
        # lines included.
        if not separator or not key.strip():
            continue
        out[key.strip()] = value
    return out


def guess_kind(d):
    """Best-effort device class from the report descriptor's usage page/usage."""
    try:
        blob = (d / "report_descriptor").read_bytes()
    except OSError:
        return ""
    page = usage = None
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
    return KIND.get((page, usage), "")


def devices():
    """Every HID device that could be read."""
    return scan()[0]


def scan():
    """(devices, unreadable) -- what was found, and what could not be asked."""
    out, unreadable = [], []
    root = hid_root()
    if not root.is_dir():
        return out, unreadable
    seen = {}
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
        tag = f"0x{vid:04X}/0x{pid:04X}"
        rec = seen.get(tag)
        if rec is None:
            rec = {"vidpid": tag, "vendor": f"{vid:04x}", "product": f"{pid:04x}",
                   "name": name, "interfaces": 0, "kinds": []}
            seen[tag] = rec
            out.append(rec)
        rec["interfaces"] += 1
        k = guess_kind(d)
        if k and k not in rec["kinds"]:
            rec["kinds"].append(k)
    return out, unreadable


def main(argv: list[str]) -> int:
    devs, unreadable = scan()
    for d in unreadable:
        print(f"  warning: {d} could not be read, so it is not listed",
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
        print(f"{d['vidpid']:<16} {d['interfaces']:>6}  "
              f"{','.join(d['kinds']) or '-':<22} {d['name'][:44]}")
    print("\nPick the controller(s) that need raw HID; several can be comma-separated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
