"""Shared isolation for the whole suite.

Every test runs against a snapshot of os.environ and starts with the
process-wide caches empty, so no file needs its own restore helper and no
test can leak state into its neighbour.
"""

import os

import pytest


# The suite never asks the published compatibility index: with the default
# address every `winsteam-update.sh check` in a test would be a request to
# GitHub. A test that is about the fetch names an address of its own.
os.environ["WINSTEAM_COMPAT_INDEX_URL"] = "off"
# Nor does it make systemd scopes: a command that outlives a window would
# otherwise go into one on the machine running the tests (winsteam.logs).
# A test that is about the scope takes the variable out.
os.environ["WINSTEAM_SCOPE"] = "0"


@pytest.fixture(autouse=True)
def _isolated_process_state():
    saved_environ = dict(os.environ)
    yield
    os.environ.clear()
    os.environ.update(saved_environ)

    import winsteam.ui.icons
    import winsteam.ui.theme
    import winsteam.games

    winsteam.games._RENDERER_CACHE.clear()
    winsteam.games._GAME_BITNESS_CACHE.clear()
    winsteam.ui.icons._ICON_CACHE.clear()
