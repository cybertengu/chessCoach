"""Full screen on F11, remembered per window between runs."""

from __future__ import annotations

from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import QWidget

MAIN_KEY = "window/main_full_screen"
PRACTICE_KEY = "window/practice_full_screen"


def wants_full_screen(key: str) -> bool:
    value = QSettings().value(key, False)
    return value is True or str(value).lower() == "true"


def show_window(window: QWidget, key: str) -> None:
    """Show ``window`` full screen if that's how you left it last time."""
    if wants_full_screen(key):
        window.showFullScreen()
    else:
        window.show()


def toggle_full_screen(window: QWidget, key: str) -> None:
    """Switch full screen on or off, and remember the choice."""
    # Flip only the full-screen bit, so a maximized window comes back maximized.
    window.setWindowState(window.windowState() ^ Qt.WindowState.WindowFullScreen)
    QSettings().setValue(key, bool(window.windowState() & Qt.WindowState.WindowFullScreen))


def add_full_screen_action(window: QWidget, key: str) -> QAction:
    """F11 toggles full screen in ``window``."""
    act = QAction("Full screen", window)
    act.setShortcut(QKeySequence("F11"))
    act.setToolTip("Full screen  (F11)")
    act.triggered.connect(lambda: toggle_full_screen(window, key))
    window.addAction(act)
    return act
