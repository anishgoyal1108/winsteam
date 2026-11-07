"""Shared isolation for the whole suite.

Every test runs against a snapshot of os.environ and starts with the
process-wide caches empty, so no file needs its own restore helper and no
test can leak state into its neighbour.
"""

import os

import pytest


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
