#!/usr/bin/env python3
"""CLI entry point for GPU enumeration; the implementation lives in winsteam.gpu."""
import sys

from winsteam.gpu import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
