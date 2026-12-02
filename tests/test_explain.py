import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import chess
import pytest

from chesscoach import cli
from chesscoach.analysis import Evaluation
from chesscoach.db import MistakeDB
from chesscoach.explain import (
    DEFAULT_MODEL,
    MODEL_SETTING,
    Explainer,
    ExplainError,
    Ollama,
    client_for,
    describe_move,
    facts,
    load_mistake,
)

# 1. e4 e5 2. Nf3 Nc6, and White plays 3. Ng5?? into the queen; 3. Bb5 was better.
FEN = "r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3"


def _store_mistake(db: MistakeDB) -> int:
    with db.connect() as conn:
        game = conn.execute(
            "INSERT INTO games (key, white, black, date, my_color) "
            "VALUES ('k', 'UsagiTengu', 'Opp', '2026-11-01', 'white')"
        ).lastrowid
        mistake = conn.execute(
            """
            INSERT INTO mistakes (game_id, ply, move_number, color, fen, move_uci, move_san,
                best_uci, best_san, best_line_san, refutation_line_san, eval_before_cp,
                eval_after_cp, win_before, win_after, win_loss, judgement)
            VALUES (?, 5, 3, 'white', ?, 'f3g5', 'Ng5', 'f1b5', 'Bb5', 'Bb5 a6 Ba4 Nf6',
                    'Qxg5 d4 Qg6', 40, -300, 54, 22, 32, 'blunder')
            """,
            (game, FEN),
        ).lastrowid
        conn.execute("INSERT INTO mistake_tags VALUES (?, 'hung_piece')", (mistake,))
    return mistake


class FakeOllama(BaseHTTPRequestHandler):
    """Answers like Ollama; remembers what it was asked."""

    models = [DEFAULT_MODEL]
    requests: list[dict] = []

    def _reply(self, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802
        self._reply({"models": [{"name": n} for n in self.models]})

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeOllama.requests.append(body)
        self._reply({"message": {"role": "assistant", "content": " Your knight was taken. "}})

    def log_message(self, *args):
        pass


@pytest.fixture
def ollama():
    FakeOllama.models = [DEFAULT_MODEL]
    FakeOllama.requests = []
    server = HTTPServer(("127.0.0.1", 0), FakeOllama)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def test_moves_are_spelled_out_from_your_side():
    board = chess.Board(FEN)
    assert describe_move(board, board.parse_san("Ng5"), chess.WHITE) == (
        "your knight from f3 to g5"
    )
    board.push_san("Ng5")
    assert describe_move(board, board.parse_san("Qxg5"), chess.WHITE) == (
        "the opponent's queen from d8 to g5, capturing your knight"
    )
    assert board.fen().startswith("r1bqkbnr")  # describing a move doesn't play it
    mate = chess.Board("6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1")
    assert describe_move(mate, mate.parse_san("Ra8#"), chess.WHITE).endswith(", checkmate")
    castle = chess.Board("r3k2r/8/8/8/8/8/8/R3K2R b KQkq - 0 1")
    assert describe_move(castle, castle.parse_san("O-O-O"), chess.WHITE) == (
        "the opponent castles queenside"
    )


def test_facts_cover_both_moves_and_what_mattered():
    text = facts(load_mistake(MistakeDB(), _store_mistake(MistakeDB())))
    for expected in (
        "You played Ng5 (your knight from f3 to g5). It was a blunder: before it, your "
        "winning chances were about 54%; after it, about 25%.",
        "The opponent's best answer is Qxg5 (the opponent's queen from d8 to g5, capturing your knight).",
        "After your move and the opponent's best answers, you lose 3 points of material.",
        "The better move was Bb5 (your bishop from f1 to b5).",
        "After the better move and the best answers, material stays even.",
        "So your move gave away 3 points of material; the better move keeps it safe.",
        "Patterns: Hung a piece.",
    ):
        assert expected in text, expected
    assert "d4" not in text  # only the first move of a line is spelled out


@pytest.mark.parametrize(
    "before, after, bad, good, expected",
    [
        (Evaluation(300), Evaluation(-30000, -2), 0, 0, "allowed the opponent a forced checkmate in 2"),
        (Evaluation(30000, 3), Evaluation(400), 0, 5, "missing a forced checkmate in 3"),
        (Evaluation(300), Evaluation(0), 0, 1, "did not lose material; the mistake was missing the chance to win 1 point"),
        (Evaluation(300), Evaluation(0), -3, 2, "gave away 3 points of material, while the better move would have won 2"),
        (Evaluation(-100), Evaluation(-500), -2, -1, "the better move comes out 1 point of material ahead"),
        (Evaluation(300), Evaluation(0), 0, 0, "material is not the difference"),
    ],
)
def test_the_so_sentence_says_what_mattered(before, after, bad, good, expected):
    from dataclasses import replace

    from chesscoach.explain import _so

    mistake = load_mistake(MistakeDB(), _store_mistake(MistakeDB()))
    mistake = replace(mistake, move=replace(mistake.move, eval_before=before, eval_after=after))
    assert expected in _so(mistake, bad, good)


def test_mates_are_named_in_the_chances():
    from dataclasses import replace

    mistake = load_mistake(MistakeDB(), _store_mistake(MistakeDB()))
    move = replace(mistake.move, eval_after=Evaluation(-30000, -1))
    text = facts(replace(mistake, move=move))
    assert "after it, 0% (the opponent can force checkmate in 1)" in text


def test_explanations_are_asked_for_once_and_saved(ollama):
    db = MistakeDB()
    mistake = _store_mistake(db)
    explainer = Explainer(db, Ollama(host=ollama))
    assert explainer.saved(mistake) is None
    assert explainer.explain(mistake) == "Your knight was taken."
    assert explainer.explain(mistake) == "Your knight was taken."
    assert len(FakeOllama.requests) == 1  # the second one came from the database
    request = FakeOllama.requests[0]
    assert request["model"] == DEFAULT_MODEL and request["stream"] is False
    system, user = request["messages"]
    assert "ONLY the facts" in system["content"]
    assert "capturing your knight" in user["content"]
    # Another model writes its own.
    assert Explainer(db, Ollama("llama3.2:3b", ollama)).saved(mistake) is None


def test_a_missing_model_or_ollama_is_a_clear_error(ollama):
    FakeOllama.models = ["something-else:latest"]
    client = Ollama(host=ollama)
    assert not client.available()
    with pytest.raises(ExplainError, match="ollama pull qwen2.5:3b"):
        Explainer(MistakeDB(), client).explain(_store_mistake(MistakeDB()))
    down = Ollama(host="http://127.0.0.1:9")
    assert not down.available()
    with pytest.raises(ExplainError, match="isn't running"):
        down.models()


def test_model_and_host_come_from_the_settings(monkeypatch):
    db = MistakeDB()
    monkeypatch.setenv("OLLAMA_HOST", "127.0.0.1:5000")
    assert client_for(db).host == "http://127.0.0.1:5000"
    assert client_for(db).model == DEFAULT_MODEL
    db.set_setting(MODEL_SETTING, "gemma3:4b")
    assert client_for(db).model == "gemma3:4b"


def test_cli_explain(ollama, capsys):
    db = MistakeDB()
    mistake = _store_mistake(db)
    assert cli.main(["explain", "--host", ollama]) == 0
    assert "Ready." in capsys.readouterr().out
    assert cli.main(["explain", str(mistake), "--facts"]) == 0
    assert "Patterns: " in capsys.readouterr().out
    assert FakeOllama.requests == []
    assert cli.main(["explain", str(mistake)]) == 0
    assert capsys.readouterr().out.strip() == "Your knight was taken."
    assert cli.main(["explain", "--model", "nope:1b"]) == 1
    assert "ollama pull nope:1b" in capsys.readouterr().out
