#!/usr/bin/env python3
"""CLI entry point for the login check; the implementation lives in winsteam.login."""
import sys

from winsteam.login import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
