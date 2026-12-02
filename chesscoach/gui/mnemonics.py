"""Underline Alt letters only while you hold Alt, like GNOME and Windows do.

Qt's Fusion style (the one chessCoach gets on GNOME) underlines the Alt
letters of menus all the time. :class:`AltMnemonicStyle` hides them until
Alt is pressed, and keeps them while a menu opened from the keyboard stays
open, so you can still see which letter picks which item. A mouse click
hides them again.
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import QApplication, QMenu, QProxyStyle, QStyle


class AltMnemonicStyle(QProxyStyle):
    def __init__(self, base: str | None = None) -> None:
        super().__init__(base) if base else super().__init__()
        self.showing = False

    def styleHint(self, hint, option=None, widget=None, data=None):  # noqa: N802
        if hint == QStyle.StyleHint.SH_UnderlineShortcut:
            return int(self.showing)
        return super().styleHint(hint, option, widget, data)


class _AltWatcher(QObject):
    """Turns the underlines on and off as Alt goes down and up."""

    def __init__(self, style: AltMnemonicStyle, app: QApplication) -> None:
        super().__init__(app)
        self.style = style

    def _set(self, showing: bool) -> None:
        if showing != self.style.showing:
            self.style.showing = showing
            for widget in QApplication.allWidgets():
                widget.update()

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        kind = event.type()
        if kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease) and event.key() == Qt.Key.Key_Alt:
            if kind == QEvent.Type.KeyPress:
                self._set(True)
            elif not isinstance(QApplication.activePopupWidget(), QMenu):
                self._set(False)  # keep them while a menu opened with Alt is open
        elif kind == QEvent.Type.MouseButtonPress:
            self._set(False)
        elif kind == QEvent.Type.Hide and isinstance(obj, QMenu):
            if not QApplication.queryKeyboardModifiers() & Qt.KeyboardModifier.AltModifier:
                self._set(False)
        return False


def install(app: QApplication) -> AltMnemonicStyle:
    """Use the current style, but with Alt letters underlined only while Alt is held."""
    style = AltMnemonicStyle(app.style().name())
    app.setStyle(style)
    style.watcher = _AltWatcher(style, app)
    app.installEventFilter(style.watcher)
    return style
