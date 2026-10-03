#!/usr/bin/env python3
"""Command-line face of winsteam_gpu, for the shell scripts.

    winsteam-gpu.py list            what is present
    winsteam-gpu.py env <selector>  KEY=VALUE pairs to export, or nothing
    winsteam-gpu.py current         the selector matching the current override
    winsteam-gpu.py same <a> <b>    whether two selectors name the same GPU
    winsteam-gpu.py confirm <a> <b> confirm using GPU a instead of GPU b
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
            if val in (g.pci_id, g.pci_slot,
                       "pci-" + g.pci_slot.replace(":", "_").replace(".", "_")):
                return g.vendor
    return "auto"


def confirm_alignment(interface_selector, game_selector):
    """Show the shared GPU warning and report whether alignment was accepted."""
    interface_gpu = G.resolve(interface_selector)
    game_gpu = G.resolve(game_selector)
    if interface_gpu is None or game_gpu is None:
        return 2

    from PyQt6.QtWidgets import QApplication
    from winsteam_theme import apply_app_theme
    from winsteam_ui import choose_gpu_alignment

    app = QApplication(sys.argv[:1])
    app.setApplicationName("WinSteam")
    apply_app_theme(app)
    choice = choose_gpu_alignment(
        None,
        G.device_label(interface_gpu),
        G.device_label(game_gpu),
    )
    # The shell caller can only force the interface GPU onto the game, so
    # "use_game_for_interface" and "cancel" both mean "do not proceed" here.
    return 0 if choice == "use_interface_for_game" else 1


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
    if cmd == "same":
        if len(sys.argv) < 4:
            return 2
        return 0 if G.same_device(sys.argv[2], sys.argv[3]) else 1
    if cmd == "confirm":
        if len(sys.argv) < 4:
            return 2
        return confirm_alignment(sys.argv[2], sys.argv[3])
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
