"""WinSteam's Qt toolkit and presentation layer.

Groups the widget helpers, theme engine, icon set, wizard, and display control
that together make up most of the GUI surface, so the flat winsteam/ package no
longer mixes them with the Steam-data and system-integration modules.

The toolkit widgets that used to live in winsteam/ui.py are re-exported here so
`from winsteam.ui import CommandRow` keeps resolving after the move; the other
members are reached through their submodules (winsteam.ui.theme, .icons, ...).
"""
from winsteam.ui.widgets import *  # noqa: F401,F403
