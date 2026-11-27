#!/usr/bin/env python3
"""winsteam_games.py refusal APPID

Whether a game can start under Windows Steam here, asked by winsteam-game.sh
before it starts anything: exit 5 and the reason when the game is installed
and cannot start yet (the launcher's own text), nothing and exit 0 when it
can. The implementation lives in winsteam.games.
"""
import sys

from winsteam.games import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
