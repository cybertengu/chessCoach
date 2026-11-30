"""The "Explain" button of a puzzle: a local LLM puts the engine's facts into words.

An explanation names the best move, so it's only offered once the puzzle is
solved or its answer revealed, and only while Ollama is running with the
model downloaded. Writing one can take a while on a CPU, so it runs in a
background thread; nothing waits for it.
"""

from __future__ import annotations

import html
import threading

from PySide6.QtCore import QObject, Signal

from ..db import DatabaseError, MistakeDB
from ..explain import Explainer, ExplainError
from .retry_panel import RetryPanel


class ExplainRunner(QObject):
    """Drives the Explain button and text of one :class:`RetryPanel`."""

    _finished = Signal(int, str, bool)  # token, text, ok

    def __init__(self, db: MistakeDB, panel: RetryPanel, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.db = db
        self.panel = panel
        self.mistake_id: int | None = None
        self._token = 0
        self.busy = False
        panel.explain_requested.connect(self.explain)
        self._finished.connect(self._done)

    def _explainer(self) -> Explainer:
        return Explainer(self.db)  # reads the model setting each time

    def reset(self) -> None:
        """A new puzzle (or none): no button, no text, any running request forgotten."""
        self._token += 1
        self.mistake_id = None
        self.busy = False
        self.panel.set_explanation(None)
        self.panel.explain_button.hide()

    def offer(self, mistake_id: int | None) -> None:
        """The puzzle was solved or revealed: offer to explain it, if there's a model."""
        if mistake_id is None or mistake_id == self.mistake_id:
            return
        self.reset()
        self.mistake_id = mistake_id
        try:
            explainer = self._explainer()
            if explainer.saved(mistake_id) is None and not explainer.client.available():
                return
        except DatabaseError:
            return
        self.panel.explain_button.setEnabled(True)
        self.panel.explain_button.show()

    def explain(self) -> None:
        mistake_id = self.mistake_id
        if mistake_id is None or self.busy or self.panel.explain_button.isHidden():
            return
        explainer = self._explainer()
        try:
            saved = explainer.saved(mistake_id)
        except DatabaseError:
            saved = None
        if saved is not None:
            self._done(self._token, saved, True)
            return
        self.busy = True
        self.panel.explain_button.setEnabled(False)
        self.panel.set_explanation(
            f"<i>{explainer.client.model} is writing an explanation… "
            "(the first one can take a minute)</i>"
        )
        token = self._token

        def work() -> None:
            try:
                text, ok = explainer.explain(mistake_id), True
            except (ExplainError, DatabaseError) as exc:
                text, ok = str(exc), False
            try:
                self._finished.emit(token, text, ok)
            except RuntimeError:
                pass  # the window was closed meanwhile

        # A daemon thread, not a QThread: closing the window mustn't wait for the model.
        threading.Thread(target=work, daemon=True).start()

    def _done(self, token: int, text: str, ok: bool) -> None:
        if token != self._token:
            return
        self.busy = False
        if ok:
            self.panel.explain_button.hide()
            self.panel.set_explanation(f"💬 {html.escape(text)}")
        else:
            self.panel.explain_button.setEnabled(True)
            self.panel.set_explanation(f"⚠ No explanation: {html.escape(text)}")
