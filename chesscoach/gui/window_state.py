"""Remember whether each window was left maximized or full screen (F11)."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QSettings, Qt
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import QWidget

MAIN_KEY = "window/main"
PRACTICE_KEY = "window/practice"

_REMEMBERED = {
    "maximized": Qt.WindowState.WindowMaximized,
    "full_screen": Qt.WindowState.WindowFullScreen,
}


def _flag(value: object) -> bool:
    return value is True or str(value).lower() == "true"


def saved_state(key: str) -> Qt.WindowState:
    """The maximized / full-screen state ``key``'s window was left in."""
    settings = QSettings()
    state = Qt.WindowState.WindowNoState
    for name, bit in _REMEMBERED.items():
        if _flag(settings.value(f"{key}/{name}", False)):
            state |= bit
    return state


def _save_state(window: QWidget, key: str) -> None:
    settings = QSettings()
    state = window.windowState()
    for name, bit in _REMEMBERED.items():
        settings.setValue(f"{key}/{name}", bool(state & bit))


class _StateWatcher(QObject):
    """Saves the window's state whenever it is maximized, restored or made full screen."""

    def __init__(self, window: QWidget, key: str) -> None:
        super().__init__(window)
        self._key = key

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.WindowStateChange and obj.isVisible():
            _save_state(obj, self._key)
        return False


def show_window(window: QWidget, key: str) -> None:
    """Show ``window`` the way you left it last time, and keep remembering."""
    window.setWindowState(saved_state(key))
    window.show()
    window.installEventFilter(_StateWatcher(window, key))


def toggle_full_screen(window: QWidget) -> None:
    """Switch full screen on or off."""
    # Flip only the full-screen bit, so a maximized window comes back maximized.
    window.setWindowState(window.windowState() ^ Qt.WindowState.WindowFullScreen)


def add_full_screen_action(window: QWidget) -> QAction:
    """F11 toggles full screen in ``window``."""
    act = QAction("Full screen", window)
    act.setShortcut(QKeySequence("F11"))
    act.setToolTip("Full screen  (F11)")
    act.triggered.connect(lambda: toggle_full_screen(window))
    window.addAction(act)
    return act
