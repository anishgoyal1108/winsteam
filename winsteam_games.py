#!/usr/bin/env python3
"""winsteam_games.py COMMAND APPID; the commands and their implementation live in winsteam.games."""
import sys

from winsteam.games import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
