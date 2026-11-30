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
PROMPT_VERSION = 1
# How many moves of a line the facts spell out (more is just noise).
LINE_PLIES = 4
# A CPU-only laptop needs a while to load the model the first time.
TIMEOUT_SECONDS = 180

INSTRUCTIONS = """\
You are a friendly chess coach. A club player (about 1000 rating) made a \
mistake in one of their games. Explain it to them in 3 or 4 short sentences, \
speaking to them as "you".

Say what went wrong with the move they played, then what the better move \
does instead. Use ONLY the facts you are given: do not mention any move, \
square, piece, threat or evaluation that is not in the facts, and do not \
judge any move yourself. No headings, no lists, no move numbers."""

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


def _material_change(before: int, board: chess.Board, you: chess.Color) -> str:
    change = material(board, you) - before
    if change == 0:
        return "material stays even with what it was before your move"
    points = "point" if abs(change) == 1 else "points"
    return f"you {'win' if change > 0 else 'lose'} {abs(change)} {points} of material"


def _chances(evaluation: Evaluation, you: chess.Color) -> str:
    if evaluation.mate is not None:
        mate = evaluation.mate if you == chess.WHITE else -evaluation.mate
        if mate > 0:
            return f"you can force checkmate in {mate}"
        return f"the opponent can force checkmate in {-mate}" if mate < 0 else "checkmate"
    return f"your winning chances are about {win_percent(evaluation.pov(you)):.0f}%"


def facts(mistake: Mistake) -> str:
    """What the model is told: every fact the explanation may use, nothing more."""
    m = mistake.move
    you = m.mover
    start = chess.Board(m.fen_before)
    before = material(start, you)
    lines = [
        f"You were playing {'White' if you == chess.WHITE else 'Black'}.",
        f"Before your move, {_chances(m.eval_before, you)} with the best play.",
    ]

    board = start.copy()
    played = board.parse_san(m.san)
    lines.append(
        f"You played {m.san} ({describe_move(board, played, you)}). This was a {mistake.judgement}: "
        f"after it, {_chances(m.eval_after, you)}."
    )
    board.push(played)
    if mistake.reply_line_san:
        steps = _describe_line(board, mistake.reply_line_san, you)
        if steps:
            lines.append("The opponent's best answer: " + "; then ".join(steps) + ".")
            lines.append(f"After your move and that line, {_material_change(before, board, you)}.")

    if m.best_move_san:
        board = start.copy()
        best_line = list(m.best_line_san)
        if not best_line or best_line[0] != m.best_move_san:
            best_line = [m.best_move_san]
        steps = _describe_line(board, best_line, you)
        if steps:
            lines.append(f"The better move was {steps[0]}.")
            if len(steps) > 1:
                lines.append("A likely continuation after it: " + "; then ".join(steps[1:]) + ".")
            lines.append(f"After the better move and that line, {_material_change(before, board, you)}.")

    patterns = [t.label for t in mistake.tags]
    if patterns:
        lines.append("Patterns found: " + ", ".join(patterns) + ".")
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
            "options": {"temperature": 0.2, "num_predict": 250},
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
