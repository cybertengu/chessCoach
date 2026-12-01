"""Trying out moves from a puzzle position (P), without it counting as an attempt.

You move pieces for both sides and step back and forth. Once the puzzle is
solved or its answer shown, the engine line is loaded too, so you can step
through it and branch off it; before that, nothing here shows or judges
anything. q (or Esc) puts the puzzle back exactly as you left it: board,
arrows, marks, feedback.
"""

from __future__ import annotations

from dataclasses import dataclass

import chess
from PySide6.QtGui import QColor

from ..variation import Variation
from .board import Arrow
from .interactive import InteractiveBoard
from .retry_panel import RetryPanel


@dataclass
class _BoardState:
    board: chess.Board
    highlight: tuple[chess.Square, chess.Square] | None
    highlight_color: QColor
    arrows: list[Arrow]
    marks: list[tuple[chess.Square, QColor]]
    interactive_color: chess.Color | None
    hint_square: chess.Square | None


class TryMoves:
    """Try-moves mode for one board and :class:`RetryPanel`."""

    def __init__(self, board: InteractiveBoard, panel: RetryPanel) -> None:
        self.board = board
        self.panel = panel
        self.variation: Variation | None = None
        self.with_line = False
        self._saved: _BoardState | None = None
        self._start_highlight: tuple[chess.Square, chess.Square] | None = None

    @property
    def active(self) -> bool:
        return self.variation is not None

    def enter(self, start: chess.Board, line_san: list[str] | None) -> None:
        """Start from the puzzle position ``start``; ``line_san`` only once the answer is out."""
        b = self.board
        self._saved = _BoardState(
            b.board.copy(), b.highlight, b.highlight_color, list(b.arrows), list(b.marks),
            b.interactive_color, b.hint_square,
        )
        self._start_highlight = b.highlight if b.board.fen() == start.fen() else None
        self.with_line = bool(line_san)
        self.variation = Variation(start, line_san)
        self.panel.set_try_mode(True)
        self._show()

    def leave(self) -> None:
        """Back to the puzzle, as it was."""
        saved = self._saved
        self.cancel()
        if saved is None:
            return
        b = self.board
        b.set_position(saved.board, arrows=saved.arrows)
        b.highlight = saved.highlight
        b.highlight_color = saved.highlight_color
        b.set_marks(saved.marks)
        b.set_interactive(saved.interactive_color)
        b.set_hint(saved.hint_square)

    def cancel(self) -> None:
        """Stop trying without touching the board (the puzzle is going away anyway)."""
        self.variation = None
        self._saved = None
        self.panel.set_try_mode(False)

    # --- moving -------------------------------------------------------------

    def play(self, move: chess.Move) -> None:
        if self.variation is None or move not in self.variation.board.legal_moves:
            return
        self.variation.play(move)
        self._show()

    def back(self, n: int = 1) -> None:
        if self.variation is not None:
            self.variation.back(n)
            self._show()

    def forward(self, n: int = 1) -> None:
        if self.variation is not None:
            self.variation.forward(n)
            self._show()

    def to_start(self) -> None:
        if self.variation is not None:
            self.variation.to_start()
            self._show()

    def to_end(self) -> None:
        if self.variation is not None:
            self.variation.to_end()
            self._show()

    # --- showing --------------------------------------------------------------

    def _show(self) -> None:
        v = self.variation
        if v is None:
            return
        board = v.board
        last = v.last_move
        self.board.set_position(board, last_move=last)
        if last is None and self._start_highlight is not None:
            self.board.highlight = self._start_highlight  # the opponent's move before the puzzle
        self.board.set_marks([])
        self.board.set_interactive(None if board.is_game_over() else board.turn)
        self.board.set_hint(None)
        self.panel.try_back_button.setEnabled(v.pos > 0)
        self.panel.try_forward_button.setEnabled(v.pos < len(v.moves))
        self.panel.set_try_text(self.text())

    def text(self) -> str:
        v = self.variation
        if v is None:
            return ""
        lines = [
            "<b>Trying moves</b>: nothing here counts. Move pieces for both sides; "
            "<b>←</b>/<b>→</b> step back and forth, <b>q</b> brings the puzzle back."
        ]
        if v.moves:
            parts = []
            for label, i in v.numbered():
                if i < v.engine_moves:
                    label = f"<i>{label}</i>"
                if i == v.pos - 1:
                    label = f"<b><u>{label}</u></b>"
                parts.append(label)
            start = "<b><u>start</u></b>" if v.pos == 0 else "start"
            lines.append(f"Moves: {start} · " + " ".join(parts))
        if self.with_line:
            if v.engine_moves:
                lines.append("<i>Italic</i>: the engine's line. Play another move to branch off.")
            else:
                lines.append("You've left the engine's line. Home goes back to the start.")
        else:
            lines.append("The engine's line shows up here once you solve the puzzle or reveal it.")
        board = v.board
        if board.is_checkmate():
            lines.append("<b>Checkmate.</b>")
        elif board.is_game_over():
            lines.append("<b>Draw.</b>")
        return "<br>".join(lines)
