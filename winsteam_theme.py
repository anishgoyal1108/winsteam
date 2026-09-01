"""Application-wide Qt widget styling for WinSteam.

The stylesheet is installed on QApplication, not an individual window.  Qt
implements combo-box popups and menus as separate top-level windows, so a
window-local stylesheet never reached them and their text fell back to the
desktop palette (black in several dark-theme combinations).
"""

WARN_ORANGE = "#ff8c1a"
UNKNOWN_YELLOW = "#e5c07b"


STEAM_QSS = """
QMainWindow, QDialog { background: #1b2838; }
QWidget { color: #c7d5e0; font-size: 10.5pt; }
QSplitter::handle { background: #2a475e; width: 2px; }

QWidget#pane { background: #1b2838; }
QScrollArea { background: #1b2838; border: none; }
QScrollArea > QWidget > QWidget#pane { background: #1b2838; }
QStackedWidget { background: #1b2838; }
QTabWidget::pane {
    background: #1b2838; border: 1px solid #2a475e;
    border-radius: 4px;
}
QTabBar::tab {
    background: #22303f; color: #8f98a0;
    border: 1px solid #2a475e; border-bottom: none;
    padding: 6px 12px; margin-right: 2px;
}
QTabBar::tab:selected { background: #1b2838; color: #ffffff; }
QTabBar::tab:hover:!selected { background: #2a475e; color: #ffffff; }

QLineEdit, QComboBox, QPlainTextEdit, QTableWidget {
    background: #16202d; color: #c7d5e0;
    border: 1px solid #2a475e; border-radius: 4px;
    padding: 5px; selection-background-color: #1a9fff;
    selection-color: #ffffff;
}
QLineEdit:focus, QComboBox:focus { border: 1px solid #66c0f4; }
QLineEdit:disabled, QComboBox:disabled {
    background: #22303f; color: #6a7d8f;
}
QComboBox::drop-down { border: none; width: 18px; }
QComboBox QAbstractItemView {
    background: #16202d; color: #c7d5e0;
    border: 1px solid #2a475e; outline: none;
    selection-background-color: #1a9fff; selection-color: #ffffff;
}
QComboBox QAbstractItemView::item { color: #c7d5e0; padding: 5px; }
QComboBox QAbstractItemView::item:selected {
    background: #1a9fff; color: #ffffff;
}

QListWidget {
    background: #16202d; color: #c7d5e0;
    border: 1px solid #2a475e; border-radius: 4px; outline: none;
}
QListWidget::item { color: #c7d5e0; padding: 5px 7px; border-radius: 4px; }
QListWidget::item:selected { background: #1a9fff; color: #ffffff; }
QListWidget::item:hover:!selected { background: #2a475e; color: #ffffff; }

QPushButton {
    background: #2a475e; border: 1px solid #37546d; border-radius: 4px;
    padding: 6px 14px; color: #c7d5e0;
}
QPushButton:hover { background: #37546d; border-color: #66c0f4; color: #ffffff; }
QPushButton:pressed { background: #1a9fff; color: #ffffff; }
QPushButton:disabled { color: #6a7d8f; background: #22303f; }
QPushButton#accent {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                                stop:0 #75b022, stop:1 #588a1b);
    border: none; color: #ffffff; font-weight: bold; padding: 8px 20px;
}
QPushButton#accent:hover { background: #8ed629; }
QPushButton#accent:disabled { background: #3d4a3a; color: #8a9a8a; }
QPushButton#steam {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                                stop:0 #2a475e, stop:1 #1b3549);
    border: 1px solid #66c0f4; color: #66c0f4; font-weight: bold;
    padding: 8px 12px;
}
QPushButton#steam:hover { background: #37546d; color: #ffffff; }
QPushButton#danger {
    background: #8b2635; border-color: #da4453; color: #ffffff;
    font-weight: bold;
}
QPushButton#danger:hover { background: #b32d42; border-color: #ff6478; }
QPushButton#danger:pressed { background: #6f1d2a; }
QPushButton#danger:disabled {
    background: #22303f; border-color: #37546d; color: #6a7d8f;
}

QGroupBox {
    border: 1px solid #2a475e; border-radius: 6px;
    margin-top: 9px; padding-top: 9px; font-weight: bold;
}
QGroupBox::title {
    subcontrol-origin: margin; left: 10px; padding: 0 5px;
    color: #66c0f4;
}
QGroupBox QLabel, QGroupBox QCheckBox, QGroupBox QLineEdit,
QGroupBox QComboBox, QGroupBox QListWidget, QGroupBox QPushButton {
    font-weight: normal;
}

QHeaderView::section {
    background: #2a475e; color: #c7d5e0; border: none; padding: 5px;
}
QTableWidget { gridline-color: #2a475e; }
QMenuBar { background: #171a21; color: #c7d5e0; }
QMenuBar::item { color: #c7d5e0; }
QMenuBar::item:selected { background: #2a475e; color: #ffffff; }
QMenu { background: #1b2838; color: #c7d5e0; border: 1px solid #2a475e; }
QMenu::item { color: #c7d5e0; padding: 5px 24px; }
QMenu::item:selected { background: #1a9fff; color: #ffffff; }
QMenu::item:disabled { color: #6a7d8f; }
QCheckBox { color: #c7d5e0; }
QCheckBox:disabled { color: #6a7d8f; }
QCheckBox::indicator {
    width: 15px; height: 15px; border: 1px solid #2a475e;
    border-radius: 3px; background: #16202d;
}
QCheckBox::indicator:checked { background: #66c0f4; border-color: #66c0f4; }
QScrollBar:vertical { background: #16202d; width: 11px; margin: 0; }
QScrollBar::handle:vertical { background: #2a475e; border-radius: 5px; min-height: 26px; }
QScrollBar::handle:vertical:hover { background: #66c0f4; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; }
QLabel#title { color: #ffffff; }
QLabel#section { color: #66c0f4; font-weight: bold; }
"""


def apply_app_theme(app):
    """Apply the theme to every widget, including popup windows."""
    app.setStyleSheet(STEAM_QSS)
