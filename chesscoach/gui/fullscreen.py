"""Window size, maximized and full screen (F11), remembered per window between runs."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QSettings, QSize, Qt
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import QWidget

MAIN_KEY = "window/main"
PRACTICE_KEY = "window/practice"


def _flag(key: str) -> bool:
    value = QSettings().value(key, False)
    return value is True or str(value).lower() == "true"


def wants_full_screen(key: str) -> bool:
    return _flag(f"{key}_full_screen")


def wants_maximized(key: str) -> bool:
    return _flag(f"{key}_maximized")


class _WindowMemory(QObject):
    """Saves a window's size and state whenever the user changes them.

    The window manager maximizes on a title-bar double-click without telling
    the app directly, so this listens for the window's own state and size events.
    """

    def __init__(self, window: QWidget, key: str) -> None:
        super().__init__(window)
        self.key = key
        window.installEventFilter(self)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        kind = event.type()
        if kind == QEvent.Type.WindowStateChange:
            state = obj.windowState()
            full = bool(state & Qt.WindowState.WindowFullScreen)
            settings = QSettings()
            settings.setValue(f"{self.key}_full_screen", full)
            if not full:  # full screen hides whether it was maximized underneath
                settings.setValue(
                    f"{self.key}_maximized", bool(state & Qt.WindowState.WindowMaximized)
                )
        elif kind == QEvent.Type.Resize and obj.isVisible() and not (
            obj.windowState()
            & (Qt.WindowState.WindowMaximized | Qt.WindowState.WindowFullScreen)
        ):
            # Only the normal size: un-maximizing should go back to it.
            QSettings().setValue(f"{self.key}_size", obj.size())
        return False


def show_window(window: QWidget, key: str) -> None:
    """Show ``window`` at the size and state you left it in last time."""
    size = QSettings().value(f"{key}_size")
    if isinstance(size, QSize) and size.isValid():
        window.resize(size)
    state = Qt.WindowState.WindowNoState
    if wants_maximized(key):
        state |= Qt.WindowState.WindowMaximized
    if wants_full_screen(key):
        state |= Qt.WindowState.WindowFullScreen
    window.setWindowState(state)
    _WindowMemory(window, key)
    window.show()


def toggle_full_screen(window: QWidget, key: str) -> None:
    """Switch full screen on or off, and remember the choice."""
    # Flip only the full-screen bit, so a maximized window comes back maximized.
    window.setWindowState(window.windowState() ^ Qt.WindowState.WindowFullScreen)
    QSettings().setValue(f"{key}_full_screen", bool(window.windowState() & Qt.WindowState.WindowFullScreen))


def add_full_screen_action(window: QWidget, key: str) -> QAction:
    """F11 toggles full screen in ``window``."""
    act = QAction("Full screen", window)
    act.setShortcut(QKeySequence("F11"))
    act.setToolTip("Full screen  (F11)")
    act.triggered.connect(lambda: toggle_full_screen(window, key))
    window.addAction(act)
    return act
