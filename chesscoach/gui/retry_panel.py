"""Panel shown while the player retries a position where they made a mistake."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget


def _button(text: str, tip: str, signal) -> QPushButton:
    button = QPushButton(text)
    button.setToolTip(tip)
    button.clicked.connect(signal.emit)
    button.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # keys go to the board, not buttons
    return button


class RetryPanel(QWidget):
    hint_requested = Signal()
    answer_requested = Signal()
    undo_requested = Signal()
    next_requested = Signal()
    exit_requested = Signal()
    explain_requested = Signal()
    try_requested = Signal()
    try_back_requested = Signal()
    try_forward_requested = Signal()
    try_exit_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.prompt = QLabel()
        self.prompt.setWordWrap(True)
        self.prompt.setTextFormat(Qt.TextFormat.RichText)
        layout.addWidget(self.prompt)

        # The puzzle: feedback and its buttons. Hidden (not changed) while trying moves.
        self.puzzle_box = QWidget()
        puzzle = QVBoxLayout(self.puzzle_box)
        puzzle.setContentsMargins(0, 0, 0, 0)
        self.feedback = QLabel()
        self.feedback.setWordWrap(True)
        self.feedback.setTextFormat(Qt.TextFormat.RichText)
        self.feedback.setMinimumHeight(60)
        self.feedback.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        puzzle.addWidget(self.feedback)

        row = QHBoxLayout()
        self.undo_button = _button(
            "Undo  (u)", "Take back your attempt and try another move (u or Backspace)",
            self.undo_requested,
        )
        self.hint_button = _button("Hint  (H)", "Highlight the piece that should move", self.hint_requested)
        self.answer_button = _button(
            "Show correct move  (s)", "Give up and reveal the engine's move", self.answer_requested
        )
        self.next_button = _button("Next mistake  (n)", "", self.next_requested)
        self.exit_button = _button("Done  (q)", "", self.exit_requested)
        for button in (self.undo_button, self.hint_button, self.answer_button,
                       self.next_button, self.exit_button):
            row.addWidget(button)
        puzzle.addLayout(row)

        extra = QHBoxLayout()
        self.try_button = _button(
            "Try moves  (P)",
            "Move pieces for both sides to test ideas; nothing counts. q brings the puzzle back.",
            self.try_requested,
        )
        extra.addWidget(self.try_button)
        # Shown once the puzzle is solved or revealed (see gui.explaining).
        self.explain_button = _button(
            "Explain  (e)",
            "A local AI model (Ollama) explains the mistake in plain words, from the engine's facts",
            self.explain_requested,
        )
        self.explain_button.hide()
        extra.addWidget(self.explain_button)
        extra.addStretch(1)
        puzzle.addLayout(extra)
        layout.addWidget(self.puzzle_box)

        # Trying moves (see gui.try_moves).
        self.try_box = QWidget()
        trying = QVBoxLayout(self.try_box)
        trying.setContentsMargins(0, 0, 0, 0)
        self.try_text = QLabel()
        self.try_text.setWordWrap(True)
        self.try_text.setTextFormat(Qt.TextFormat.RichText)
        self.try_text.setMinimumHeight(60)
        self.try_text.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        trying.addWidget(self.try_text)
        row = QHBoxLayout()
        self.try_back_button = _button("◀ Back  (←)", "Back one move (← or u)", self.try_back_requested)
        self.try_forward_button = _button(
            "Forward  (→) ▶", "Forward one move along the line", self.try_forward_requested
        )
        self.try_exit_button = _button(
            "Back to the puzzle  (q)", "Leave and put the puzzle back as it was (q or Esc)",
            self.try_exit_requested,
        )
        for button in (self.try_back_button, self.try_forward_button, self.try_exit_button):
            row.addWidget(button)
        row.addStretch(1)
        trying.addLayout(row)
        self.try_box.hide()
        layout.addWidget(self.try_box)

        self.explanation = QLabel()
        self.explanation.setWordWrap(True)
        self.explanation.setTextFormat(Qt.TextFormat.RichText)
        self.explanation.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.explanation.hide()
        layout.addWidget(self.explanation)

    def set_undo_enabled(self, enabled: bool) -> None:
        self.undo_button.setEnabled(enabled)

    def set_prompt(self, html: str) -> None:
        self.prompt.setText(html)

    def set_feedback(self, html: str) -> None:
        self.feedback.setText(html)

    def set_explanation(self, html: str | None) -> None:
        self.explanation.setText(html or "")
        self.explanation.setVisible(bool(html))

    def set_try_text(self, html: str) -> None:
        self.try_text.setText(html)

    def set_try_mode(self, on: bool) -> None:
        """Swap the puzzle's feedback and buttons for the try-moves box, or back."""
        self.puzzle_box.setVisible(not on)
        self.try_box.setVisible(on)
