"""Shared isolation for the whole suite.

Every test runs against a snapshot of os.environ and starts with the
process-wide caches and the suite's Steam folder empty, so no file needs its
own restore helper and no test can leak state into its neighbour.
"""

import atexit
import os
import shutil
import tempfile

import pytest


# Variables that name where WinSteam keeps its files. One set in the shell
# that runs the suite would point every test at the real files again.
_LOCATION_VARIABLES = ("WINSTEAM_CONFIG", "WINSTEAM_STATE", "WINSTEAM_CACHE",
                       "WINSTEAM_LOG_DIR", "WINSTEAM_GAMES_CONF",
                       "WINSTEAM_PREFIX_ROOT")


def redirect_roots(environ, base):
    """Point the config, state, cache and Steam roots below base."""
    for name in _LOCATION_VARIABLES:
        environ.pop(name, None)
    environ["XDG_CONFIG_HOME"] = os.path.join(base, "config")
    environ["XDG_STATE_HOME"] = os.path.join(base, "state")
    environ["XDG_CACHE_HOME"] = os.path.join(base, "cache")
    # An empty Steam folder. Without it env picks the Steam installation of
    # the machine running the suite, with its newest patched build and its
    # libraries, and a test passes or fails by what is installed there. A
    # test about the Steam root names its own.
    environ["WINSTEAM_STEAM_ROOT"] = os.path.join(base, "steam")


# Before winsteam.env is first read, so no test reads the developer's config,
# state, cache or Steam installation, and the shell scripts the tests start
# inherit the same roots.
SUITE_ROOTS = tempfile.mkdtemp(prefix="winsteam-suite-")
atexit.register(shutil.rmtree, SUITE_ROOTS, ignore_errors=True)
redirect_roots(os.environ, SUITE_ROOTS)
SUITE_STEAM_ROOT = os.environ["WINSTEAM_STEAM_ROOT"]
os.mkdir(SUITE_STEAM_ROOT)

# The suite never asks the published compatibility index: with the default
# address every `winsteam-update.sh check` in a test would be a request to
# GitHub. A test that is about the fetch names an address of its own.
os.environ["WINSTEAM_COMPAT_INDEX_URL"] = "off"
# Nor does it make systemd scopes: a command that outlives a window would
# otherwise go into one on the machine running the tests (winsteam.logs).
# A test that is about the scope takes the variable out.
os.environ["WINSTEAM_SCOPE"] = "0"
# Nor does it ask the desktop: a kscreen-doctor that reports no outputs is first on PATH.
SUITE_BIN = os.path.join(SUITE_ROOTS, "bin")
os.mkdir(SUITE_BIN)
with open(os.path.join(SUITE_BIN, "kscreen-doctor"), "w") as _tool:
    _tool.write('#!/bin/sh\necho \'{"outputs": []}\'\n')
os.chmod(_tool.name, 0o755)
os.environ["PATH"] = SUITE_BIN + os.pathsep + os.environ.get("PATH", "")


@pytest.fixture(autouse=True)
def _isolated_process_state():
    saved_environ = dict(os.environ)
    yield
    os.environ.clear()
    os.environ.update(saved_environ)
    # Empty again for the next test: a build one test left there would be
    # the next one's configured build.
    shutil.rmtree(SUITE_STEAM_ROOT, ignore_errors=True)
    os.makedirs(SUITE_STEAM_ROOT, exist_ok=True)

    import winsteam.env
    import winsteam.games
    import winsteam.ui.art
    import winsteam.ui.icons
    import winsteam.ui.theme

    # After os.environ is back, so the next read of env resolves it from
    # the suite's environment. A test that patched env and saved (which
    # reloads env) otherwise left it half restored for the next one.
    winsteam.env.env.reload()
    winsteam.games.clear_detection_caches()
    winsteam.ui.art.clear_cache()
    winsteam.ui.theme.reset_theme()
    winsteam.ui.icons._ICON_CACHE.clear()
    winsteam.ui.icons._SYSTEM_ICON_CACHE.clear()
