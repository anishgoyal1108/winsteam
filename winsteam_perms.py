#!/usr/bin/env python3
"""CLI entry point for sandbox permission checks; the implementation lives in winsteam.perms."""
import sys

from winsteam.perms import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
