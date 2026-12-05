"""WinSteam's modules; importing the package refuses an interpreter too old to run them."""
import sys

MINIMUM_PYTHON = (3, 10)

if sys.version_info[:2] < MINIMUM_PYTHON:
    sys.exit("WinSteam needs Python %d.%d or newer; this is Python %d.%d"
             % (MINIMUM_PYTHON + tuple(sys.version_info[:2])))
