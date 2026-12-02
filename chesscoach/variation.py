"""A line of moves you try out from a puzzle position, kept free of Qt.

It starts at the puzzle position, optionally preloaded with the engine's
line, and you step through it (back, forward, start, end). Playing a move
where the line has a different one branches off: the rest of the line is
dropped and your move takes its place, like a one-line analysis board.
Playing the move the line already has just steps forward, so you stay on
the engine line.
"""

from __future__ import annotations

import chess


class Variation:
    def __init__(self, start: chess.Board, line_san: list[str] | None = None) -> None:
        self.start = start.copy(stack=False)
        self.moves: list[chess.Move] = []
        board = self.start.copy()
        for san in line_san or []:
            try:
                move = board.parse_san(san)
            except ValueError:
                break
            board.push(move)
            self.moves.append(move)
        # The first `engine_moves` moves are still the engine's line.
        self.engine_moves = len(self.moves)
        self.pos = 0  # how many of `moves` are on the board

    @property
    def board(self) -> chess.Board:
        board = self.start.copy()
        for move in self.moves[: self.pos]:
            board.push(move)
        return board

    @property
    def last_move(self) -> chess.Move | None:
        return self.moves[self.pos - 1] if self.pos else None

    @property
    def on_engine_line(self) -> bool:
        return self.pos <= self.engine_moves

    def play(self, move: chess.Move) -> None:
        """Play ``move`` (legal on :attr:`board`) at the current position."""
        if move not in self.board.legal_moves:
            raise ValueError(f"Illegal move here: {move.uci()}")
        if self.pos < len(self.moves) and self.moves[self.pos] == move:
            self.pos += 1
            return
        self.moves = self.moves[: self.pos] + [move]
        self.engine_moves = min(self.engine_moves, self.pos)
        self.pos += 1

    def back(self, n: int = 1) -> None:
        self.pos = max(0, self.pos - n)

    def forward(self, n: int = 1) -> None:
        self.pos = min(len(self.moves), self.pos + n)

    def to_start(self) -> None:
        self.pos = 0

    def to_end(self) -> None:
        self.pos = len(self.moves)

    def numbered(self) -> list[tuple[str, int]]:
        """Every move as ("12. Nf3" / "12... Nf6" / "Nf6", index), for display."""
        board = self.start.copy()
        out = []
        for i, move in enumerate(self.moves):
            san = board.san(move)
            if board.turn == chess.WHITE:
                label = f"{board.fullmove_number}. {san}"
            elif i == 0:
                label = f"{board.fullmove_number}... {san}"
            else:
                label = san
            out.append((label, i))
            board.push(move)
        return out
