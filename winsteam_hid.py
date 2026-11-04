#!/usr/bin/env python3
"""CLI entry point for HID enumeration; the implementation lives in winsteam.hid."""
import sys

from winsteam.hid import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
