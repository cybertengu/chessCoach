import chess
import pytest

from chesscoach.variation import Variation

# White to move; the engine line is Nb5 Na6 Bf4.
START = chess.Board("r1bqkbnr/pppp1ppp/2n5/4p3/4P3/2N5/PPPP1PPP/R1BQKBNR w KQkq - 2 3")
LINE = ["Nb5", "a6", "Nc3"]


def sans(v: Variation) -> list[str]:
    return [label for label, _ in v.numbered()]


def test_starts_at_the_puzzle_position_with_the_line_ready():
    v = Variation(START, LINE)
    assert v.board.fen() == START.fen() and v.last_move is None
    assert sans(v) == ["3. Nb5", "a6", "4. Nc3"]
    v.forward(2)
    assert v.last_move == chess.Move.from_uci("a7a6") and v.on_engine_line
    v.to_end()
    assert v.pos == 3
    v.forward()  # past the end: stays
    assert v.pos == 3
    v.back(10)
    assert v.pos == 0


def test_playing_the_lines_move_stays_on_it():
    v = Variation(START, LINE)
    v.play(chess.Move.from_uci("c3b5"))
    assert v.pos == 1 and len(v.moves) == 3 and v.engine_moves == 3


def test_another_move_branches_off():
    v = Variation(START, LINE)
    v.forward()
    v.play(chess.Move.from_uci("d7d5"))
    assert sans(v) == ["3. Nb5", "d5"]
    assert v.engine_moves == 1 and not v.on_engine_line
    v.back()
    assert v.on_engine_line
    v.play(chess.Move.from_uci("g8f6"))  # branch again from the same spot
    assert sans(v) == ["3. Nb5", "Nf6"]


def test_without_a_line_it_is_free_play():
    v = Variation(START)
    assert v.moves == [] and v.engine_moves == 0
    v.play(chess.Move.from_uci("g1f3"))
    v.play(chess.Move.from_uci("g8f6"))
    assert sans(v) == ["3. Nf3", "Nf6"]
    with pytest.raises(ValueError):
        v.play(chess.Move.from_uci("e1e8"))


def test_black_to_move_numbers_and_bad_lines():
    board = START.copy()
    board.push_san("Nf3")
    v = Variation(board, ["Nf6", "Zz9", "Nc3"])  # stops at the first unreadable move
    assert sans(v) == ["3... Nf6"]
    assert v.start.move_stack == []
