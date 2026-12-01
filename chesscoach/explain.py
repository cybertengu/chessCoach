"""Plain-language explanations of your mistakes, written by a local LLM.

The language model never judges a move. chessCoach works out the facts
itself, from what Stockfish found and the pattern tags: what you played, the
opponent's best reply line, the better move, what each line wins or loses.
Every move in those lines is spelled out in words ("your knight from f3 to
e5, capturing the pawn"), so the model only has to put the facts into a few
sentences and never has to read the board. It runs in Ollama
(https://ollama.com) on your own computer; nothing leaves the machine.

An explanation names the best move, so the app only offers one after the
puzzle is solved or its answer revealed. Explanations are saved in the
mistake database, one per mistake and model.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass

import chess

from .analysis import Evaluation, MoveAnalysis
from .classify import win_percent
from .db import _TAG_VALUES, MistakeDB, mistake_from_row
from .tags import Tag, material, sort_tags

DEFAULT_MODEL = "qwen2.5:3b"
DEFAULT_HOST = "http://localhost:11434"
MODEL_SETTING = "explain.model"
HOST_SETTING = "explain.host"
# Bump when the facts or the instructions change, so saved explanations are redone.
PROMPT_VERSION = 2
# How many moves of a line the facts spell out (more is just noise).
LINE_PLIES = 4
# A CPU-only laptop needs a while to load the model the first time.
TIMEOUT_SECONDS = 180

INSTRUCTIONS = """\
You are a friendly chess coach talking to a club player (about 1000 rating) \
about a mistake from one of their games. Write 2 or 3 short sentences, \
speaking to them as "you".

Rules:
- Use ONLY the facts given. The reason a move is good or bad must come from \
the facts: checkmate, material won or lost, or the winning chances. The \
line starting with "So" says what mattered; build on it.
- When both moves leave material the same, say the engine judged the \
position worse, with the winning chances.
- Never mention threats, plans, initiative, squares, piece activity, or any \
move that is not in the facts. If the facts give no concrete reason, just say \
what the facts say.
- Keep straight whose move is whose: "your" pieces versus "the opponent's".
- Plain sentences: no headings, no lists, no move numbers.

Example facts:
You played Ng5 (your knight from f3 to g5). It was a blunder: before it, \
your winning chances were about 54%; after it, about 22%.
The opponent's best answer is Qxg5 (the opponent's queen from d8 to g5, \
capturing your knight).
After your move and the opponent's best answers, you lose 3 points of material.
The better move was Bb5 (your bishop from f1 to b5).
After the better move and the best answers, material stays even.
So your move gave away 3 points of material; the better move keeps it safe.
Example answer:
Ng5 put your knight where the opponent's queen could take it with Qxg5, so \
you lose 3 points of material. Bb5 instead keeps the material even.

Example facts:
You played a3 (your pawn from a2 to a3). It was a mistake: before it, your \
winning chances were about 70%; after it, about 52%.
The opponent's best answer is Nc6 (the opponent's knight from b8 to c6).
After your move and the opponent's best answers, material stays even.
The better move was Bxf7+ (your bishop from c4 to f7, capturing the \
opponent's pawn, check).
After the better move and the best answers, you win 1 point of material.
So your move did not lose material; the mistake was missing the chance to \
win 1 point of material.
Example answer:
a3 doesn't lose anything, but it lets a chance slip: Bxf7+ would have \
captured a pawn with check and won you 1 point of material."""

PIECE_NAMES = {
    chess.PAWN: "pawn", chess.KNIGHT: "knight", chess.BISHOP: "bishop",
    chess.ROOK: "rook", chess.QUEEN: "queen", chess.KING: "king",
}


class ExplainError(RuntimeError):
    """No explanation: Ollama isn't running, the model is missing, or it failed."""


# --- the facts --------------------------------------------------------------


@dataclass(frozen=True)
class Mistake:
    """A stored mistake with everything the facts are made from."""

    mistake_id: int
    move: MoveAnalysis
    judgement: str  # "inaccuracy", "mistake" or "blunder"
    reply_line_san: list[str] | None  # the opponent's best line after your move
    tags: list[Tag]


def load_mistake(db: MistakeDB, mistake_id: int) -> Mistake | None:
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM mistakes WHERE id = ?", (mistake_id,)).fetchone()
        if row is None:
            return None
        tags = [
            Tag(t)
            for (t,) in conn.execute("SELECT tag FROM mistake_tags WHERE mistake_id = ?", (mistake_id,))
            if t in _TAG_VALUES
        ]
    reply = row["refutation_line_san"]
    return Mistake(
        mistake_id,
        mistake_from_row(row),
        row["judgement"],
        None if reply is None else reply.split(),
        sort_tags(tags),
    )


def describe_move(board: chess.Board, move: chess.Move, you: chess.Color) -> str:
    """``move`` (legal on ``board``) in words: "your knight from g1 to f3, ..."."""
    piece = board.piece_at(move.from_square)
    owner = "your" if board.turn == you else "the opponent's"
    if board.is_castling(move):
        side = "kingside" if chess.square_file(move.to_square) > 4 else "queenside"
        text = f"{'you castle' if board.turn == you else 'the opponent castles'} {side}"
    else:
        name = PIECE_NAMES[piece.piece_type] if piece else "piece"
        text = (
            f"{owner} {name} from {chess.square_name(move.from_square)} "
            f"to {chess.square_name(move.to_square)}"
        )
        if board.is_en_passant(move):
            text += ", capturing a pawn en passant"
        else:
            captured = board.piece_at(move.to_square)
            if captured:
                whose = "your" if captured.color == you else "the opponent's"
                text += f", capturing {whose} {PIECE_NAMES[captured.piece_type]}"
        if move.promotion:
            text += f", promoting to a {PIECE_NAMES[move.promotion]}"
    board.push(move)
    if board.is_checkmate():
        text += ", checkmate"
    elif board.is_check():
        text += ", check"
    board.pop()
    return text


def _describe_line(
    board: chess.Board, line_san: list[str], you: chess.Color, plies: int = LINE_PLIES
) -> list[str]:
    """Plays the start of ``line_san`` on ``board``, one description per move.

    About ``plies`` moves, but never stopping in the middle of a trade: while
    the last move was a capture and the next one is too, it goes on.
    """
    steps = []
    for san in line_san:
        try:
            move = board.parse_san(san)
        except ValueError:
            break
        if len(steps) >= plies and not (board.move_stack and _was_capture(board) and board.is_capture(move)):
            break
        steps.append(f"{san} ({describe_move(board, move, you)})")
        board.push(move)
    return steps


def _was_capture(board: chess.Board) -> bool:
    last = board.pop()
    try:
        return board.is_capture(last)
    finally:
        board.push(last)


def _points(n: int) -> str:
    return f"{abs(n)} point{'s' if abs(n) != 1 else ''} of material"


def _net(change: int) -> str:
    if change == 0:
        return "material stays even"
    return f"you {'win' if change > 0 else 'lose'} {_points(change)}"


def _mate_for_you(evaluation: Evaluation, you: chess.Color) -> int | None:
    """Moves to mate from your side: positive, you mate; negative, you get mated."""
    if evaluation.mate is None or evaluation.mate == 0:
        return None
    return evaluation.mate if you == chess.WHITE else -evaluation.mate


def _chances(evaluation: Evaluation, you: chess.Color) -> str:
    mate = _mate_for_you(evaluation, you)
    if mate is None:
        return f"about {win_percent(evaluation.pov(you)):.0f}%"
    if mate > 0:
        return f"100% (you could force checkmate in {mate})"
    return f"0% (the opponent can force checkmate in {-mate})"


def _so(mistake: Mistake, bad: int, good: int) -> str:
    """The one sentence that says what mattered, so the model doesn't guess."""
    m = mistake.move
    after = _mate_for_you(m.eval_after, m.mover)
    before = _mate_for_you(m.eval_before, m.mover)
    if after is not None and after < 0:
        return f"So your move allowed the opponent a forced checkmate in {-after}."
    if before is not None and before > 0:
        return f"So the mistake was missing a forced checkmate in {before} with the better move."
    if bad < 0 and good >= 0:
        rest = f", while the better move would have won {_points(good)}" if good > 0 else (
            "; the better move keeps it safe"
        )
        return f"So your move gave away {_points(bad)}{rest}."
    if 0 <= bad < good:
        return (
            "So your move did not lose material; the mistake was missing the chance to "
            f"win {_points(good - bad)}."
        )
    if bad < good:
        return f"So the better move comes out {_points(good - bad)} ahead of your move."
    return (
        "So material is not the difference: the engine judged the position after your move "
        "clearly worse."
    )


def facts(mistake: Mistake) -> str:
    """What the model is told: every fact the explanation may use, nothing more.

    Only the first move of each line is spelled out; a small model mixes up
    longer lines. What the lines lead to is given as the material each side
    ends up with, and a closing "So ..." sentence says what mattered.
    """
    m = mistake.move
    you = m.mover
    start = chess.Board(m.fen_before)
    before = material(start, you)
    article = "an" if mistake.judgement[0] in "aeiou" else "a"
    lines = [
        f"You played {m.san} ({describe_move(start, start.parse_san(m.san), you)}). "
        f"It was {article} {mistake.judgement}: before it, your winning chances were "
        f"{_chances(m.eval_before, you)}; after it, {_chances(m.eval_after, you)}."
    ]

    board = start.copy()
    board.push_san(m.san)
    if mistake.reply_line_san:
        steps = _describe_line(board, mistake.reply_line_san, you)
        if steps:
            lines.append(f"The opponent's best answer is {steps[0]}.")
    bad = material(board, you) - before
    lines.append(f"After your move and the opponent's best answers, {_net(bad)}.")

    good = bad
    if m.best_move_san:
        board = start.copy()
        best_line = list(m.best_line_san)
        if not best_line or best_line[0] != m.best_move_san:
            best_line = [m.best_move_san]
        steps = _describe_line(board, best_line, you)
        if steps:
            good = material(board, you) - before
            lines.append(f"The better move was {steps[0]}.")
            lines.append(f"After the better move and the best answers, {_net(good)}.")

    lines.append(_so(mistake, bad, good))
    patterns = [t.label for t in mistake.tags]
    if patterns:
        lines.append("Patterns: " + ", ".join(patterns) + ".")
    return "\n".join(lines)


# --- Ollama -----------------------------------------------------------------


class Ollama:
    """A minimal client for Ollama's HTTP API (standard library only)."""

    def __init__(self, model: str = DEFAULT_MODEL, host: str = DEFAULT_HOST) -> None:
        self.model = model
        self.host = host.rstrip("/")

    def _request(self, path: str, body: dict | None, timeout: float) -> dict:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(
            self.host + path, data=data, headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return json.load(response)

    def models(self, timeout: float = 1.0) -> list[str]:
        """The downloaded models; raises ExplainError if Ollama isn't running."""
        try:
            reply = self._request("/api/tags", None, timeout)
        except (OSError, ValueError) as exc:
            raise ExplainError(
                f"Ollama isn't running at {self.host} (start it with: systemctl start ollama)"
            ) from exc
        return [m.get("name", "") for m in reply.get("models", [])]

    def has_model(self, timeout: float = 1.0) -> bool:
        names = self.models(timeout)
        wanted = self.model if ":" in self.model else f"{self.model}:latest"
        return wanted in names or self.model in names

    def available(self, timeout: float = 1.0) -> bool:
        """Whether Ollama is running and the model is downloaded."""
        try:
            return self.has_model(timeout)
        except ExplainError:
            return False

    def chat(self, system: str, user: str, timeout: float = TIMEOUT_SECONDS) -> str:
        if not self.has_model():
            raise ExplainError(f"The model {self.model} isn't downloaded: ollama pull {self.model}")
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "stream": False,
            "options": {"temperature": 0, "num_predict": 200},
            "keep_alive": "15m",
        }
        try:
            reply = self._request("/api/chat", body, timeout)
        except urllib.error.HTTPError as exc:
            raise ExplainError(f"Ollama refused the request: {exc}") from exc
        except (OSError, ValueError) as exc:
            raise ExplainError(f"Ollama didn't answer: {exc}") from exc
        text = (reply.get("message") or {}).get("content", "").strip()
        if not text:
            raise ExplainError("Ollama returned an empty answer")
        return text


def client_for(db: MistakeDB) -> Ollama:
    """An :class:`Ollama` client with your model and host settings."""
    host = db.setting(HOST_SETTING) or os.environ.get("OLLAMA_HOST") or DEFAULT_HOST
    if not host.startswith(("http://", "https://")):
        host = "http://" + host  # OLLAMA_HOST is often just host:port
    return Ollama(db.setting(MODEL_SETTING) or DEFAULT_MODEL, host)


# --- explanations, saved ----------------------------------------------------


class Explainer:
    """Explains stored mistakes, keeping each explanation in the database."""

    def __init__(self, db: MistakeDB, client: Ollama | None = None) -> None:
        self.db = db
        self.client = client or client_for(db)

    def saved(self, mistake_id: int) -> str | None:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT text FROM explanations WHERE mistake_id = ? AND model = ?"
                " AND prompt_version = ?",
                (mistake_id, self.client.model, PROMPT_VERSION),
            ).fetchone()
        return row[0] if row else None

    def explain(self, mistake_id: int) -> str:
        """The explanation of a stored mistake: the saved one, else a new one (slow)."""
        text = self.saved(mistake_id)
        if text is not None:
            return text
        mistake = load_mistake(self.db, mistake_id)
        if mistake is None:
            raise ExplainError(f"No stored mistake with id {mistake_id}")
        text = self.client.chat(INSTRUCTIONS, "Facts:\n" + facts(mistake))
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO explanations (mistake_id, model, prompt_version, text)
                VALUES (?, ?, ?, ?)
                ON CONFLICT (mistake_id, model) DO UPDATE SET
                    prompt_version = excluded.prompt_version, text = excluded.text,
                    created_at = excluded.created_at
                """,
                (mistake_id, self.client.model, PROMPT_VERSION, text),
            )
        return text
