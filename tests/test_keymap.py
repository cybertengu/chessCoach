import chess
import pytest

from chesscoach.gui.keymap import (
    BINDINGS,
    Command,
    KeyParser,
    Mode,
    check_no_clashes,
    parse_command_line,
)


def feed_all(parser, tokens, mode=Mode.NORMAL):
    out = []
    for t in tokens:
        cmd = parser.feed(t, mode)
        if cmd:
            out.append(cmd)
    return out


def test_no_key_is_bound_twice():
    assert check_no_clashes() == []


def test_every_binding_has_help():
    for bindings in BINDINGS.values():
        for b in bindings:
            assert b.help and b.keys


def test_simple_keys_and_aliases():
    p = KeyParser()
    assert feed_all(p, ["h", "Left", "l"]) == [Command("prev"), Command("prev"), Command("next")]


def test_counts():
    p = KeyParser()
    assert feed_all(p, ["5", "l"]) == [Command("next", 5)]
    assert feed_all(p, ["1", "2", "j"]) == [Command("down", 12)]
    assert Command("next").n == 1


def test_zero_alone_is_not_a_count():
    p = KeyParser()
    assert feed_all(p, ["0", "l"]) == [Command("next")]
    assert feed_all(p, ["1", "0", "G"]) == [Command("end", 10)]


def test_gg_prefix():
    p = KeyParser()
    assert feed_all(p, ["g", "g"]) == [Command("start")]
    assert feed_all(p, ["3", "g", "g"]) == [Command("start", 3)]
    # "g" followed by something else is dropped, and the next key works normally.
    assert feed_all(p, ["g", "x", "l"]) == [Command("next")]


def test_escape_clears_pending_before_acting():
    p = KeyParser()
    assert feed_all(p, ["5", "Esc", "l"]) == [Command("next")]
    assert feed_all(p, ["Esc"]) == [Command("cancel")]


def test_puzzle_mode_reuses_hjkl_for_cursor():
    p = KeyParser()
    assert feed_all(p, ["h", "Space", "u", "H", "s", "q"], Mode.PUZZLE) == [
        Command("cursor_left"), Command("pick"), Command("undo"),
        Command("hint"), Command("solution"), Command("done"),
    ]
    # gg/G mean nothing while solving.
    assert feed_all(p, ["g", "g", "G"], Mode.PUZZLE) == []


@pytest.mark.parametrize("text,expected", [
    ("e", "open"), (":paste", "paste"), ("cc", "chesscom"), ("q", "quit"), ("help", "help"),
])
def test_line_commands(text, expected):
    assert parse_command_line(text, chess.Board()).command == expected


@pytest.mark.parametrize("text,uci", [("Nf3", "g1f3"), ("e4", "e2e4"), ("e2e4", "e2e4"), ("G1F3", "g1f3")])
def test_line_moves(text, uci):
    assert parse_command_line(text, chess.Board()).move == chess.Move.from_uci(uci)


@pytest.mark.parametrize("text,uci", [
    ("nf3", "g1f3"), ("NF3", "g1f3"), ("nF3", "g1f3"), ("E4", "e2e4"),
])
def test_line_moves_in_any_case(text, uci):
    result = parse_command_line(text, chess.Board())
    assert result.move == chess.Move.from_uci(uci) and result.note is None


# White: pawn b4, bishop e3, knights b1 and f3, rooks a1 and h1 (castling allowed).
# Black's pawn on c5 can be taken by the b-pawn or the bishop.
BOTH_TAKE = "4k3/8/8/2p5/1P6/4BN2/8/RN2K2R w K - 0 1"


@pytest.mark.parametrize("text,uci,note", [
    ("bxc5", "b4c5", "bxc5 is the b-pawn; type Bxc5 for the bishop."),  # standard SAN: the pawn
    ("Bxc5", "e3c5", None),
    ("bd4", "e3d4", None),  # no pawn move is written "bd4": the bishop
    ("nbd2", "b1d2", None),  # disambiguation keeps working
    ("rg1", "h1g1", None),
    ("o-o", "e1g1", None),
    ("kd2", "e1d2", None),
])
def test_lowercase_moves_and_the_b_file(text, uci, note):
    result = parse_command_line(text, chess.Board(BOTH_TAKE))
    assert (result.move, result.note) == (chess.Move.from_uci(uci), note)


def test_a_capital_b_falls_back_to_the_pawn():
    board = chess.Board("4k3/8/8/2p5/1P6/8/8/4K3 w - - 0 1")  # no bishop
    assert parse_command_line("Bxc5", board).move == chess.Move.from_uci("b4c5")


def test_line_errors():
    assert parse_command_line("Ke5", chess.Board()).error
    assert parse_command_line("ke5", chess.Board()).error
    assert parse_command_line("Nf3", None).error
    assert parse_command_line("  ", chess.Board()) == parse_command_line("", None)


def test_enter_only_starts_puzzles():
    # Enter means "try a better move" when browsing; in a puzzle it does nothing,
    # so a double-press can't pick up a piece by accident.
    p = KeyParser()
    assert feed_all(p, ["Enter"]) == [Command("retry")]
    assert feed_all(p, ["Enter"], Mode.PUZZLE) == []
    assert not p.handles("Enter", Mode.PUZZLE)


def test_try_mode_keys():
    p = KeyParser()
    assert feed_all(p, ["P"], Mode.PUZZLE) == [Command("try_moves")]
    got = feed_all(p, ["Left", "u", "Right", "Home", "End", "l", "Space", "q", "Esc"], Mode.TRY)
    assert [c.name for c in got] == [
        "try_back", "try_back", "try_forward", "try_start", "try_end",
        "cursor_right", "pick", "try_exit", "try_exit",
    ]
    assert not p.handles("n", Mode.TRY)  # no jumping to another puzzle from here
