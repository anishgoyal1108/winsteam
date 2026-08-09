#!/usr/bin/env python3
"""
winsteam-hid.py: list the HID devices attached to this machine, so the
PROTON_ENABLE_HIDRAW list can be chosen from what is actually plugged in rather
than typed from memory.

Why this is a per-user setting and not a constant: which controller needs raw
HID depends on the hardware. Scoping it matters, too. PROTON_ENABLE_HIDRAW=1
turns *every* HID device into raw HID, and a game that enumerates HID at startup
then has to walk all of them -- on this machine that meant a controller puck's
seven interfaces plus a wireless receiver, mouse, headset and RGB node, and one
title stalled for 26 seconds before its own watchdog fired.

    winsteam-hid.py            human-readable list
    winsteam-hid.py --json     machine-readable, for the GUI
"""
import json
import re
import sys
from pathlib import Path

SYS_HID = Path("/sys/bus/hid/devices")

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
    out = {}
    for line in read(d / "uevent").splitlines():
        k, _, v = line.partition("=")
        out[k] = v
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
    out = []
    if not SYS_HID.is_dir():
        return out
    seen = {}
    for d in sorted(SYS_HID.iterdir()):
        ue = parse_uevent(d)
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
    return out


def main():
    devs = devices()
    if "--json" in sys.argv:
        json.dump(devs, sys.stdout, indent=1)
        print()
        return 0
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
    sys.exit(main())
