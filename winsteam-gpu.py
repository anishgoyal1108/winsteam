#!/usr/bin/env python3
"""Command-line face of winsteam_gpu, for the shell scripts.

    winsteam-gpu.py list            what is present
    winsteam-gpu.py env <selector>  KEY=VALUE pairs to export, or nothing
    winsteam-gpu.py current         the selector matching the current override
"""
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import winsteam_gpu as G


def current_profile():
    """What the Flatpak override currently points at, as a vendor name.

    Only meaningful under Flatpak; a native install has no persistent override
    to read back, so it reports "auto".
    """
    app = os.environ.get("WINSTEAM_FLATPAK_APP", "")
    if not app or os.environ.get("WINSTEAM_FLATPAK", "0") != "1":
        return "auto"
    try:
        r = subprocess.run(["flatpak", "override", "--user", "--show", app],
                           capture_output=True, text=True, timeout=20)
    except Exception:
        return "auto"
    for line in (r.stdout or "").splitlines():
        if not line.startswith("DRI_PRIME="):
            continue
        val = line.split("=", 1)[1].strip()
        for g in G.gpus():
            if val in (g["pci_id"], g["pci_slot"],
                       "pci-" + g["pci_slot"].replace(":", "_").replace(".", "_")):
                return g["vendor"]
    return "auto"


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "list"
    if cmd == "list":
        print(G.describe())
        return 0
    if cmd == "current":
        print(current_profile())
        return 0
    if cmd == "env":
        if len(sys.argv) < 3:
            return 2
        env = G.env_for(sys.argv[2])
        if not env:
            return 1
        print(" ".join(f"{k}={v}" for k, v in env.items()))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
