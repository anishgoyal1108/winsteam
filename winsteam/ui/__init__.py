"""WinSteam's Qt toolkit, and display control.

widgets, theme and icons are what the windows are built from, art finds the
pictures they show, and wizard and wizard_ui are the first-time setup
window. display enumerates outputs and switches HDR; it and art import no
Qt. Each is imported by its own name (winsteam.ui.widgets,
winsteam.ui.theme, ...); the package itself exports nothing.

logs.py, review.py and launcher_ui.py are Qt modules too. They stay in the
flat winsteam/ package because every module that imports them is a Qt
module as well.
"""
