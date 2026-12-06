"""Suite-wide isolation: each test gets a snapshot of os.environ and empty caches."""

import atexit
import os
import shutil
import sys
import tempfile
import unittest

import pytest


# Variables that name where WinSteam keeps its files.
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
    # An empty Steam folder, so env does not pick the host's Steam installation.
    environ["WINSTEAM_STEAM_ROOT"] = os.path.join(base, "steam")


# Set before winsteam.env is first read, so tests and the scripts they start share these roots.
SUITE_ROOTS = tempfile.mkdtemp(prefix="winsteam-suite-")
atexit.register(shutil.rmtree, SUITE_ROOTS, ignore_errors=True)
redirect_roots(os.environ, SUITE_ROOTS)
SUITE_STEAM_ROOT = os.environ["WINSTEAM_STEAM_ROOT"]
os.mkdir(SUITE_STEAM_ROOT)

# The suite never fetches the published compatibility index.
os.environ["WINSTEAM_COMPAT_INDEX_URL"] = "off"
# No systemd scopes on the machine that runs the tests.
os.environ["WINSTEAM_SCOPE"] = "0"
# A kscreen-doctor that reports no outputs is first on PATH.
SUITE_BIN = os.path.join(SUITE_ROOTS, "bin")
os.mkdir(SUITE_BIN)
with open(os.path.join(SUITE_BIN, "kscreen-doctor"), "w") as _tool:
    _tool.write('#!/bin/sh\necho \'{"outputs": []}\'\n')
os.chmod(_tool.name, 0o755)
os.environ["PATH"] = SUITE_BIN + os.pathsep + os.environ.get("PATH", "")
# Which Flatpak apps the machine has is not read: both installations are folders that do not exist.
os.environ["FLATPAK_USER_DIR"] = os.path.join(SUITE_ROOTS, "flatpak-user")
os.environ["FLATPAK_SYSTEM_DIR"] = os.path.join(SUITE_ROOTS, "flatpak-system")
# Whether this machine's AppArmor restricts user namespaces is not read either: the root has no switch.
os.environ["WINSTEAM_BWRAP_ROOT"] = os.path.join(SUITE_ROOTS, "no-switch")


def _enter_context(case, manager):
    """Enter a context for the length of one test, as unittest itself does from Python 3.11."""
    entered = type(manager).__enter__(manager)
    case.addCleanup(type(manager).__exit__, manager, None, None, None)
    return entered


if not hasattr(unittest.TestCase, "enterContext"):
    unittest.TestCase.enterContext = _enter_context


def _own_widgets():
    """The parentless widgets alive that a test made; one Qt made for itself has an owner that deletes it."""
    widgets = sys.modules.get("PyQt6.QtWidgets")
    if widgets is None or widgets.QApplication.instance() is None:
        return []
    from PyQt6 import sip
    return [widget for widget in widgets.QApplication.topLevelWidgets()
            if widget.parent() is None and sip.ispycreated(widget)]


def _delete_widgets_since(before):
    """Delete the widgets made since the list was taken: a change of the stylesheet walks every one alive."""
    known = {id(widget) for widget in before}
    made = [widget for widget in _own_widgets() if id(widget) not in known]
    for widget in made:
        widget.deleteLater()
    if made:
        from PyQt6.QtCore import QCoreApplication, QEvent
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.fixture(autouse=True)
def _isolated_process_state():
    saved_environ = dict(os.environ)
    widgets = _own_widgets()
    yield
    _delete_widgets_since(widgets)
    os.environ.clear()
    os.environ.update(saved_environ)
    # Empty again, so one test's build is not the next one's configured build.
    shutil.rmtree(SUITE_STEAM_ROOT, ignore_errors=True)
    os.makedirs(SUITE_STEAM_ROOT, exist_ok=True)

    import winsteam.env
    import winsteam.games
    import winsteam.ui.art
    import winsteam.ui.icons
    import winsteam.ui.theme

    # Reload after os.environ is back, so env resolves from the suite's environment.
    winsteam.env.env.reload()
    winsteam.games.clear_detection_caches()
    winsteam.ui.art.clear_cache()
    winsteam.ui.theme.reset_theme()
    winsteam.ui.icons._ICON_CACHE.clear()
    winsteam.ui.icons._SYSTEM_ICON_CACHE.clear()
