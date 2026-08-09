#!/usr/bin/env python3
"""Turn HDR on or off for one or more outputs, on whatever desktop is running.

    winsteam-hdr.py enable  DP-2,HDMI-A-1
    winsteam-hdr.py disable DP-2
    winsteam-hdr.py status

Wide colour gamut is switched with HDR. On KDE they are separate settings, and
enabling HDR alone gives the brightness range while leaving colour primaries at
sRGB, which looks washed out and is usually reported as "HDR did nothing".
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import winsteam_display as D


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    action = sys.argv[1]
    if action == "status":
        print(D.describe())
        return 0
    if action not in ("enable", "disable"):
        print(__doc__)
        return 2

    names = [n.strip() for n in (sys.argv[2] if len(sys.argv) > 2 else "").split(",")
             if n.strip()]
    if not names:
        print("no outputs given")
        return 2

    known = {o["name"]: o for o in D.outputs()}
    rc = 0
    targets = []
    for n in names:
        o = known.get(n)
        if o is None:
            # kscreen-doctor exits 0 for an unknown output, so this check is
            # what stops a typo from being reported as a success.
            print(f"WARNING: output '{n}' is not present, skipping")
            rc = 1
            continue
        if not o["connected"]:
            print(f"WARNING: output '{n}' is not connected, skipping")
            rc = 1
            continue
        if action == "enable" and not o["hdr_capable"]:
            print(f"WARNING: '{n}' does not report HDR support in its EDID, "
                  "skipping")
            rc = 1
            continue
        targets.append(n)

    if not targets:
        return rc
    for name, ok, detail in D.set_hdr(targets, action == "enable", wcg=True):
        if ok:
            print(f"HDR {action}d on {name} (with wide colour gamut)")
        else:
            print(f"could not {action} HDR on {name}: {detail}")
            rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
