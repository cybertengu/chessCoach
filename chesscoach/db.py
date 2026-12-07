"""A local SQLite database of your own mistakes and how your retries went.

One row per flagged move you made (``mistakes``), the game it came from
(``games``), and every retry event: each attempt and each time you revealed
the answer (``retries``). The ``mistake_stats`` view sums the retries up per
mistake, and ``mistake_tags`` holds each mistake's pattern tags. The practice
deck keeps its schedule in ``deck`` and its graded reviews in ``reviews``.

The schema is versioned with ``PRAGMA user_version``; to change it, append a
script to ``MIGRATIONS``. Never edit a script that has already shipped.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import sqlite3
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import chess
import chess.pgn

from .analysis import Evaluation, GameAnalysis, MoveAnalysis
from .classify import MoveJudgement, flagged_moves
from .retry import AttemptResult
from .tags import TAGGER_VERSION, Tag, sort_tags, tag_mistake

ENV_VAR = "CHESSCOACH_DB"

# MIGRATIONS[i] upgrades the schema from version i to version i + 1.
MIGRATIONS: list[str] = [
    """
    CREATE TABLE games (
        id INTEGER PRIMARY KEY,
        key TEXT NOT NULL UNIQUE,          -- see game_key()
        link TEXT,                         -- PGN Link/Site URL, if any
        white TEXT,
        black TEXT,
        result TEXT,
        date TEXT,                         -- ISO yyyy-mm-dd, NULL if unknown
        time_control TEXT,                 -- raw PGN TimeControl, e.g. "600+5"
        base_seconds INTEGER,              -- parsed from time_control, NULL if not "base+inc"
        increment_seconds INTEGER,
        my_color TEXT NOT NULL CHECK (my_color IN ('white', 'black')),
        nodes INTEGER,                     -- engine node budget the verdicts came from
        added_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
    ) STRICT;

    CREATE TABLE mistakes (
        id INTEGER PRIMARY KEY,
        game_id INTEGER NOT NULL REFERENCES games(id) ON DELETE CASCADE,
        ply INTEGER NOT NULL,
        move_number INTEGER NOT NULL,
        color TEXT NOT NULL CHECK (color IN ('white', 'black')),
        fen TEXT NOT NULL,                 -- position before the move
        move_uci TEXT NOT NULL,
        move_san TEXT NOT NULL,
        best_uci TEXT,
        best_san TEXT,
        best_line_san TEXT,                -- space-separated engine line
        eval_before_cp INTEGER NOT NULL,   -- White's point of view, mates folded in
        eval_before_mate INTEGER,
        eval_after_cp INTEGER NOT NULL,
        eval_after_mate INTEGER,
        win_before REAL NOT NULL,          -- mover's win %, 0-100
        win_after REAL NOT NULL,
        win_loss REAL NOT NULL,
        judgement TEXT NOT NULL CHECK (judgement IN ('inaccuracy', 'mistake', 'blunder')),
        clock_seconds REAL,                -- mover's clock after the move, if recorded
        UNIQUE (game_id, ply)
    ) STRICT;

    CREATE TABLE retries (
        id INTEGER PRIMARY KEY,
        mistake_id INTEGER NOT NULL REFERENCES mistakes(id) ON DELETE CASCADE,
        kind TEXT NOT NULL CHECK (kind IN ('attempt', 'reveal')),
        move_uci TEXT,                     -- attempts only
        move_san TEXT,
        judgement TEXT,
        win_after REAL,
        solved INTEGER CHECK (solved IN (0, 1)),
        created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
    ) STRICT;

    CREATE INDEX retries_by_mistake ON retries (mistake_id);

    CREATE VIEW mistake_stats AS
    SELECT
        m.id AS mistake_id,
        COUNT(r.id) FILTER (WHERE r.kind = 'attempt') AS attempts,
        COALESCE(MAX(r.solved), 0) AS solved,
        COALESCE(MAX(r.kind = 'reveal'), 0) AS revealed
    FROM mistakes m LEFT JOIN retries r ON r.mistake_id = m.id
    GROUP BY m.id;
    """,
    # 2: pattern tags (see chesscoach.tags).
    """
    -- The opponent's best reply line after your move, space-separated SAN.
    ALTER TABLE mistakes ADD COLUMN refutation_line_san TEXT;
    -- TAGGER_VERSION the tags were computed with; NULL = not tagged yet.
    ALTER TABLE mistakes ADD COLUMN tags_version INTEGER;

    CREATE TABLE mistake_tags (
        mistake_id INTEGER NOT NULL REFERENCES mistakes(id) ON DELETE CASCADE,
        tag TEXT NOT NULL,                 -- a chesscoach.tags.Tag value, e.g. 'hung_piece'
        PRIMARY KEY (mistake_id, tag)
    ) STRICT;

    CREATE INDEX mistake_tags_by_tag ON mistake_tags (tag);
    """,
    # 3: keep the game itself, so a report can open an example position.
    """
    ALTER TABLE games ADD COLUMN pgn TEXT;  -- NULL for games saved before this
    """,
    # 4: the practice deck (see chesscoach.deck).
    """
    -- One row per mistake that has entered the deck (been reviewed at least once).
    CREATE TABLE deck (
        mistake_id INTEGER PRIMARY KEY REFERENCES mistakes(id) ON DELETE CASCADE,
        box INTEGER NOT NULL CHECK (box >= 1),  -- Leitner box, see chesscoach.deck.INTERVALS
        due TEXT NOT NULL,                 -- local yyyy-mm-dd the card is due again
        lapses INTEGER NOT NULL DEFAULT 0, -- how many reviews were failed
        added_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
    ) STRICT;

    CREATE INDEX deck_by_due ON deck (due);

    -- Every graded review, oldest first.
    CREATE TABLE reviews (
        id INTEGER PRIMARY KEY,
        mistake_id INTEGER NOT NULL REFERENCES mistakes(id) ON DELETE CASCADE,
        reviewed_on TEXT NOT NULL,         -- local yyyy-mm-dd
        grade TEXT NOT NULL CHECK (grade IN ('pass', 'hard', 'fail')),
        wrong_attempts INTEGER NOT NULL,
        used_hint INTEGER NOT NULL CHECK (used_hint IN (0, 1)),
        box_before INTEGER NOT NULL,       -- 0 = a new card
        box_after INTEGER NOT NULL,
        due_after TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
    ) STRICT;

    CREATE INDEX reviews_by_mistake ON reviews (mistake_id);
    CREATE INDEX reviews_by_day ON reviews (reviewed_on);
    """,
    # 5: settings shared by the app and the CLI (see MistakeDB.setting).
    """
    CREATE TABLE settings (
        key TEXT PRIMARY KEY,              -- e.g. 'deck.new_per_day'
        value TEXT NOT NULL
    ) STRICT;
    """,
    # 6: explanations written by a local LLM (see chesscoach.explain).
    """
    CREATE TABLE explanations (
        mistake_id INTEGER NOT NULL REFERENCES mistakes(id) ON DELETE CASCADE,
        model TEXT NOT NULL,               -- the Ollama model, e.g. 'qwen2.5:3b'
        prompt_version INTEGER NOT NULL,   -- chesscoach.explain.PROMPT_VERSION
        text TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
        PRIMARY KEY (mistake_id, model)
    ) STRICT;
    """,
]

SCHEMA_VERSION = len(MIGRATIONS)


class DatabaseError(RuntimeError):
    """The mistake database could not be opened or written."""


def default_db_path() -> Path:
    """``$CHESSCOACH_DB``, else ``$XDG_DATA_HOME/chesscoach/mistakes.sqlite3``."""
    if os.environ.get(ENV_VAR):
        return Path(os.environ[ENV_VAR])
    base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(base) / "chesscoach" / "mistakes.sqlite3"


def _migrate(conn: sqlite3.Connection) -> None:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version > SCHEMA_VERSION:
        raise DatabaseError(
            f"The mistake database is from a newer chessCoach (schema {version}, "
            f"this version knows {SCHEMA_VERSION})."
        )
    for target in range(version + 1, SCHEMA_VERSION + 1):
        # executescript() commits first, so run the script and the version
        # bump inside one explicit transaction.
        conn.executescript(
            f"BEGIN; {MIGRATIONS[target - 1]}; PRAGMA user_version = {target}; COMMIT;"
        )


def game_key(headers: dict[str, str], moves: list[str], start_fen: str) -> str:
    """What makes two imports "the same game".

    The game's URL when the PGN has one (Chess.com's ``Link``, Lichess's
    ``Site``); otherwise a hash of the moves, players and date.
    """
    link = game_link(headers)
    if link:
        return f"link:{link}"
    data = {
        "fen": start_fen,
        "moves": moves,
        **{k: headers.get(k, "") for k in ("White", "Black", "Date", "UTCDate", "UTCTime")},
    }
    return "moves:" + hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def game_link(headers: dict[str, str]) -> str | None:
    for name in ("Link", "Site"):
        value = headers.get(name, "").strip()
        if value.startswith(("http://", "https://")):
            return value
    return None


def parse_date(headers: dict[str, str]) -> str | None:
    """PGN ``Date`` (or ``UTCDate``) as ISO ``yyyy-mm-dd``; None if incomplete."""
    for name in ("Date", "UTCDate"):
        m = re.fullmatch(r"(\d{4})\.(\d{2})\.(\d{2})", headers.get(name, "").strip())
        if m:
            return "-".join(m.groups())
    return None


def parse_time_control(value: str | None) -> tuple[int | None, int | None]:
    """``"600+5"`` → (600, 5); ``"300"`` → (300, 0); anything else → (None, None)."""
    m = re.fullmatch(r"(\d+)(?:\+(\d+))?", (value or "").strip())
    if not m:
        return None, None
    return int(m.group(1)), int(m.group(2) or 0)


@dataclass(frozen=True)
class GameProgress:
    """How far you've got retrying one stored game's mistakes."""

    mistakes: int  # your flagged moves in the game
    solved: int  # of those, ever solved
    shown: int  # of those, never solved but with the answer revealed

    @property
    def done(self) -> bool:
        """True when no mistake is left to puzzle out (each one solved or shown)."""
        return self.solved + self.shown >= self.mistakes


@dataclass(frozen=True)
class RecordedGame:
    game_id: int
    mistake_ids: dict[int, int]  # ply -> mistakes.id, for every stored mistake of the game
    added: int  # how many of those were new
    tags: dict[int, list[Tag]]  # ply -> pattern tags, for the same mistakes
    # Plies of the mistakes ever solved / whose answer was ever revealed (any session).
    solved: frozenset[int] = frozenset()
    revealed: frozenset[int] = frozenset()


# Finds the opponent's best reply line after a stored mistake: (mistake, node budget) -> SAN.
ReplyFinder = Callable[[MoveAnalysis, int | None], list[str]]

_NEEDS_TAGS = "(m.tags_version IS NULL OR m.tags_version < ?)"


class MistakeDB:
    """The mistake database at ``path`` (default: :func:`default_db_path`).

    Every method opens its own short-lived connection, so one instance can be
    used from any thread.
    """

    def __init__(self, path: str | os.PathLike[str] | None = None):
        self.path = Path(path) if path else default_db_path()

    @contextlib.contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """A migrated connection; commits on success, rolls back on error."""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self.path, timeout=10)
        except (OSError, sqlite3.Error) as exc:
            raise DatabaseError(f"Could not open {self.path}: {exc}") from exc
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            _migrate(conn)
            with conn:
                yield conn
        except sqlite3.Error as exc:
            raise DatabaseError(f"Mistake database error: {exc}") from exc
        finally:
            conn.close()

    def setting(self, key: str) -> str | None:
        """The stored value of setting ``key``; None if it was never set."""
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def set_setting(self, key: str, value: str | None) -> None:
        """Store setting ``key``; None removes it, so its default applies again."""
        with self.connect() as conn:
            if value is None:
                conn.execute("DELETE FROM settings WHERE key = ?", (key,))
            else:
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?)"
                    " ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                    (key, value),
                )

    def record_game(
        self,
        analysis: GameAnalysis,
        judgements: list[MoveJudgement],
        my_color: chess.Color,
        pgn: str | None = None,
    ) -> RecordedGame:
        """Store your flagged moves from ``analysis``. Safe to call again for the same game.

        ``pgn`` is the game itself, kept so the game can be opened again from
        the database; a stored PGN is never replaced with None.

        Mistakes already stored are kept as they are (with their retry
        history). If you now say you played the other side, the mistakes
        stored for the old side are removed: they were not yours.
        """
        headers = analysis.headers
        color = "white" if my_color == chess.WHITE else "black"
        start_fen = analysis.moves[0].fen_before if analysis.moves else chess.STARTING_FEN
        key = game_key(headers, [m.uci for m in analysis.moves], start_fen)
        base, inc = parse_time_control(headers.get("TimeControl"))

        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO games (key, link, white, black, result, date, time_control,
                                   base_seconds, increment_seconds, my_color, nodes, pgn)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (key) DO UPDATE SET
                    my_color = excluded.my_color,
                    pgn = COALESCE(excluded.pgn, games.pgn)
                """,
                (
                    key, game_link(headers), headers.get("White"), headers.get("Black"),
                    headers.get("Result"), parse_date(headers), headers.get("TimeControl"),
                    base, inc, color, analysis.nodes, pgn,
                ),
            )
            game_id = conn.execute("SELECT id FROM games WHERE key = ?", (key,)).fetchone()[0]
            conn.execute("DELETE FROM mistakes WHERE game_id = ? AND color != ?", (game_id, color))

            added = 0
            for j in flagged_moves(judgements, my_color):
                m = j.move
                refutation = refutation_line(analysis, m.ply)
                cur = conn.execute(
                    """
                    INSERT INTO mistakes (game_id, ply, move_number, color, fen, move_uci,
                        move_san, best_uci, best_san, best_line_san, eval_before_cp,
                        eval_before_mate, eval_after_cp, eval_after_mate, win_before,
                        win_after, win_loss, judgement, clock_seconds,
                        refutation_line_san)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (game_id, ply) DO NOTHING
                    """,
                    (
                        game_id, m.ply, m.move_number, m.color, m.fen_before, m.uci, m.san,
                        m.best_move_uci, m.best_move_san, " ".join(m.best_line_san),
                        m.eval_before.cp, m.eval_before.mate, m.eval_after.cp,
                        m.eval_after.mate, j.win_before, j.win_after, j.win_loss,
                        j.judgement.value, m.clock_seconds,
                        None if refutation is None else " ".join(refutation),
                    ),
                )
                added += cur.rowcount
                if refutation is not None:
                    # Mistakes stored before the reply line was kept get it now.
                    conn.execute(
                        """
                        UPDATE mistakes SET refutation_line_san = ?, tags_version = NULL
                        WHERE game_id = ? AND ply = ? AND refutation_line_san IS NULL
                        """,
                        (" ".join(refutation), game_id, m.ply),
                    )
            rows = conn.execute(
                f"""
                SELECT m.*, g.base_seconds FROM mistakes m JOIN games g ON g.id = m.game_id
                WHERE m.game_id = ? AND {_NEEDS_TAGS}
                """,
                (game_id, TAGGER_VERSION),
            ).fetchall()
            for row in rows:
                _store_tags(conn, row)
            ids = dict(conn.execute("SELECT ply, id FROM mistakes WHERE game_id = ?", (game_id,)))
            tags = _tags_by_ply(conn, game_id)
            stats = conn.execute(
                """SELECT m.ply, s.solved, s.revealed FROM mistake_stats s
                   JOIN mistakes m ON m.id = s.mistake_id WHERE m.game_id = ?""",
                (game_id,),
            ).fetchall()
        solved = frozenset(r["ply"] for r in stats if r["solved"])
        revealed = frozenset(r["ply"] for r in stats if r["revealed"])
        return RecordedGame(game_id, ids, added, tags, solved, revealed)

    def is_stored(self, game: chess.pgn.Game) -> bool:
        """True if ``game`` is saved together with its PGN."""
        board = game.board()
        key = game_key(dict(game.headers), [m.uci() for m in game.mainline_moves()], board.fen())
        with self.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM games WHERE key = ? AND pgn IS NOT NULL", (key,)
            ).fetchone()
        return row is not None

    def progress_by_link(self, links: list[str]) -> dict[str, GameProgress]:
        """Retry progress for each stored game whose link is in ``links``.

        Games never analyzed here are left out; one analyzed with no mistakes
        of yours has ``mistakes == 0``.
        """
        if not links:
            return {}
        marks = ", ".join("?" * len(links))
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT g.link,
                       COUNT(s.mistake_id) AS mistakes,
                       COALESCE(SUM(s.solved), 0) AS solved,
                       COALESCE(SUM(s.revealed AND NOT s.solved), 0) AS shown
                FROM games g
                LEFT JOIN mistakes m ON m.game_id = g.id
                LEFT JOIN mistake_stats s ON s.mistake_id = m.id
                WHERE g.link IN ({marks})
                GROUP BY g.id
                """,
                list(links),
            ).fetchall()
        return {r["link"]: GameProgress(r["mistakes"], r["solved"], r["shown"]) for r in rows}

    def mistake_game(self, mistake_id: int) -> sqlite3.Row | None:
        """The game a stored mistake came from: its ``pgn``, ``link``, ``my_color`` and the ``ply``."""
        with self.connect() as conn:
            return conn.execute(
                """SELECT g.pgn, g.link, g.my_color, m.ply FROM mistakes m
                   JOIN games g ON g.id = m.game_id WHERE m.id = ?""",
                (mistake_id,),
            ).fetchone()

    def retag(
        self,
        find_reply: ReplyFinder | None = None,
        progress: Callable[[int, int], None] | None = None,
    ) -> int:
        """Tag every stored mistake that has no tags yet or was tagged by older rules.

        ``find_reply`` fills in the opponent's reply line where it is missing
        (mistakes stored before it was kept); without it those are tagged
        from what is stored. Returns how many mistakes were tagged.
        """
        query = f"""
            SELECT m.*, g.base_seconds, g.nodes FROM mistakes m JOIN games g ON g.id = m.game_id
            WHERE {_NEEDS_TAGS} {"OR m.refutation_line_san IS NULL" if find_reply else ""}
            ORDER BY m.id
        """
        with self.connect() as conn:
            rows = conn.execute(query, (TAGGER_VERSION,)).fetchall()
        for done, row in enumerate(rows, 1):
            refutation = None
            if find_reply and row["refutation_line_san"] is None:
                # The engine search runs outside any open transaction.
                refutation = " ".join(find_reply(mistake_from_row(row), row["nodes"]))
            with self.connect() as conn:
                if refutation is not None:
                    conn.execute(
                        "UPDATE mistakes SET refutation_line_san = ? WHERE id = ?",
                        (refutation, row["id"]),
                    )
                    row = conn.execute(
                        """SELECT m.*, g.base_seconds FROM mistakes m
                           JOIN games g ON g.id = m.game_id WHERE m.id = ?""",
                        (row["id"],),
                    ).fetchone()
                _store_tags(conn, row)
            if progress:
                progress(done, len(rows))
        return len(rows)

    def tag_counts(self) -> dict[Tag, int]:
        """How many of your stored mistakes carry each tag, most common first."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT tag, COUNT(*) FROM mistake_tags GROUP BY tag ORDER BY COUNT(*) DESC, tag"
            ).fetchall()
        return {Tag(tag): n for tag, n in rows if tag in _TAG_VALUES}

    def record_attempt(self, mistake_id: int, result: AttemptResult) -> None:
        """Log one judged retry attempt."""
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO retries (mistake_id, kind, move_uci, move_san, judgement,
                                     win_after, solved)
                VALUES (?, 'attempt', ?, ?, ?, ?, ?)
                """,
                (
                    mistake_id, result.move_uci, result.san, result.judgement.value,
                    result.win_after, int(result.solved),
                ),
            )

    def record_reveal(self, mistake_id: int) -> None:
        """Log that the answer to a mistake was shown."""
        with self.connect() as conn:
            conn.execute("INSERT INTO retries (mistake_id, kind) VALUES (?, 'reveal')", (mistake_id,))


_TAG_VALUES = {t.value for t in Tag}


def _store_tags(conn: sqlite3.Connection, row: sqlite3.Row) -> None:
    """(Re)compute the tags of one stored mistake (a row with ``base_seconds``)."""
    reply = row["refutation_line_san"]
    tags = tag_mistake(
        mistake_from_row(row), None if reply is None else reply.split(), row["base_seconds"]
    )
    conn.execute("DELETE FROM mistake_tags WHERE mistake_id = ?", (row["id"],))
    conn.executemany(
        "INSERT INTO mistake_tags (mistake_id, tag) VALUES (?, ?)",
        [(row["id"], t.value) for t in tags],
    )
    conn.execute("UPDATE mistakes SET tags_version = ? WHERE id = ?", (TAGGER_VERSION, row["id"]))


def _tags_by_ply(conn: sqlite3.Connection, game_id: int) -> dict[int, list[Tag]]:
    result: dict[int, list[Tag]] = {
        ply: [] for (ply,) in conn.execute("SELECT ply FROM mistakes WHERE game_id = ?", (game_id,))
    }
    for ply, tag in conn.execute(
        """SELECT m.ply, t.tag FROM mistake_tags t JOIN mistakes m ON m.id = t.mistake_id
           WHERE m.game_id = ?""",
        (game_id,),
    ):
        if tag in _TAG_VALUES:  # skip tags a newer chessCoach may have written
            result[ply].append(Tag(tag))
    return {ply: sort_tags(tags) for ply, tags in result.items()}


def refutation_line(analysis: GameAnalysis, ply: int) -> list[str] | None:
    """The opponent's best line after the move at ``ply`` (1-based), in SAN.

    That is the engine line of the next position, which the analysis already
    has. None if unknown (the last move, in an analysis cached before the
    final position's line was kept).
    """
    if ply < len(analysis.moves):
        return analysis.moves[ply].best_line_san
    return analysis.final_line_san


def mistake_from_row(row: sqlite3.Row) -> MoveAnalysis:
    """Rebuild the :class:`MoveAnalysis` of a stored mistake, e.g. to retry it."""
    return MoveAnalysis(
        ply=row["ply"],
        move_number=row["move_number"],
        color=row["color"],
        san=row["move_san"],
        uci=row["move_uci"],
        fen_before=row["fen"],
        eval_before=Evaluation(row["eval_before_cp"], row["eval_before_mate"]),
        eval_after=Evaluation(row["eval_after_cp"], row["eval_after_mate"]),
        best_move_uci=row["best_uci"],
        best_move_san=row["best_san"],
        best_line_san=(row["best_line_san"] or "").split(),
        clock_seconds=row["clock_seconds"],
    )
