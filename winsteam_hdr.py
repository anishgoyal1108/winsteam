#!/usr/bin/env python3
"""Turn HDR on or off for one or more outputs, on whatever desktop is running.

    winsteam_hdr.py enable  DP-2,HDMI-A-1
    winsteam_hdr.py disable DP-2
    winsteam_hdr.py status
    winsteam_hdr.py primary          the desktop's primary monitor, if it has one

Wide colour gamut is switched with HDR. On KDE they are separate settings, and
enabling HDR alone gives the brightness range while leaving colour primaries at
sRGB, which looks washed out and is usually reported as "HDR did nothing".
"""
import sys

import winsteam.ui.display as display


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    action = argv[1]
    if action == "status":
        print(display.describe())
        return 0
    if action == "primary":
        # One name, or nothing and exit 1: run-winsteam-safe.sh passes it to
        # Wine as it is.
        name = display.primary_output()
        if not name:
            return 1
        print(name)
        return 0
    if action not in ("enable", "disable"):
        print(__doc__)
        return 2

    names = [n.strip() for n in (argv[2] if len(argv) > 2 else "").split(",")
             if n.strip()]
    if not names:
        print("no outputs given")
        return 2

    known = {o.name: o for o in display.outputs()}
    driven = display.desktop_outputs(list(known.values()))
    rc = 0
    targets = []
    # What is said about each output, printed in the order the outputs were
    # given: the launch script makes the first one in HDR the session's
    # primary monitor, so "already on" and "enabled" lines must not be
    # sorted into two groups.
    said: dict[str, list[str]] = {}
    for n in names:
        if n in said:
            continue        # named twice: once is the same outcome
        lines = said[n] = []
        o = known.get(n)
        if o is None:
            # kscreen-doctor exits 0 for an unknown output, so this check is
            # what stops a typo from being reported as a success.
            lines.append(f"WARNING: output '{n}' is not present, skipping")
            rc = 1
            continue
        if not o.connected:
            lines.append(f"WARNING: output '{n}' is not connected, skipping")
            rc = 1
            continue
        if action == "enable" and not o.hdr_capable:
            lines.append(f"WARNING: '{n}' does not report HDR support in its "
                         "EDID, skipping")
            rc = 1
            continue
        if action == "enable" and driven is not None and n not in driven:
            # Plugged in, and nothing of the desktop is on it: a capture
            # device, or a monitor something else uses. The compositor's
            # tool exits 0 for an output it does not have, so without this
            # the switch was reported as done. Switching off stays
            # permissive, like the EDID test above: it is a harmless no-op.
            lines.append(f"WARNING: output '{n}' is connected, but the "
                         "desktop does not use it, skipping")
            rc = 1
            continue
        if action == "enable" and o.hdr_enabled is True:
            # On before the launch: a desktop kept in HDR. Not switched, so
            # the launch does not switch it off at its end either (it
            # switches off only the outputs it saw "enabled" for). Its
            # colour gamut is left as it is too.
            lines.append(f"HDR already on {n}, left as it is")
            continue
        targets.append(n)

    if targets:
        for name, ok, detail in display.set_hdr(targets, action == "enable",
                                                wcg=True):
            if ok:
                said[name].append(f"HDR {action}d on {name} "
                                  "(with wide colour gamut)")
            else:
                said[name].append(f"could not {action} HDR on {name}: {detail}")
                rc = 1
    for lines in said.values():
        for line in lines:
            print(line)
    return rc

if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
