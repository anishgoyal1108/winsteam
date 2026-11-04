#!/usr/bin/env python3
"""CLI entry point for Steam-install detection; the implementation lives in
winsteam.detect."""
import sys

from winsteam.detect import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
