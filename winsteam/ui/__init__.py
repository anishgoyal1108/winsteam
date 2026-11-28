"""WinSteam's Qt toolkit.

widgets, theme and icons are what the windows are built from, art finds the
pictures they show, and wizard and wizard_ui are the first-time setup
window. art imports no Qt; every module that imports it does. Each is
imported by its own name (winsteam.ui.widgets, winsteam.ui.theme, ...); the
package itself exports nothing.

logs.py, review.py and launcher_ui.py are Qt modules too. They stay in the
flat winsteam/ package because every module that imports them is a Qt
module as well. Display control is winsteam/display.py: the HDR and GPU
command lines use it, and they load no Qt.
"""
