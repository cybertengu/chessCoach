import os

import chess
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")
QtCore = pytest.importorskip("PySide6.QtCore")

from chesscoach.gui.board import BoardWidget  # noqa: E402
from chesscoach.gui.main_window import MainWindow  # noqa: E402
from chesscoach.pgn import read_game  # noqa: E402
from conftest import DATA, requires_stockfish  # noqa: E402


@pytest.fixture(scope="module")
def qapp(tmp_path_factory):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    app.setOrganizationName("chessCoach-tests")
    app.setApplicationName("chessCoach-tests")
    QtCore.QSettings.setPath(
        QtCore.QSettings.Format.NativeFormat, QtCore.QSettings.Scope.UserScope,
        str(tmp_path_factory.mktemp("settings")),
    )
    return app


def wait_until(app, predicate, timeout_ms=60_000):
    timer = QtCore.QElapsedTimer()
    timer.start()
    while not predicate():
        app.processEvents(QtCore.QEventLoop.ProcessEventsFlag.AllEvents, 50)
        if timer.elapsed() > timeout_ms:
            raise TimeoutError("condition not met")


def test_board_square_mapping(qapp):
    board = BoardWidget()
    board.resize(400, 400)
    rect = board.square_rect(chess.A1)
    assert board.square_at(rect.center()) == chess.A1
    board.set_flipped(True)
    assert board.square_at(board.square_rect(chess.H8).center()) == chess.H8
    assert board.square_rect(chess.H8).top() > 300  # h8 is bottom-left when flipped


@requires_stockfish
def test_load_game_and_list_mistakes(qapp, monkeypatch):
    window = MainWindow()
    monkeypatch.setattr(window, "_ask_my_color", lambda headers: chess.WHITE)
    window.load_game(read_game((DATA / "hung_queen.pgn").read_text()), "test")
    wait_until(qapp, lambda: window.analysis is not None)

    assert window.move_table.item(2, 0).text() == "Qxe5+??"
    texts = [window.mistakes.item(i).text() for i in range(window.mistakes.count())]
    assert any(t.startswith("3. Qxe5+??") for t in texts)

    # Browsing to the mistake explains it but keeps the answer secret.
    window.go_to(5)
    assert "Blunder" in window.details.text()
    best_san = window.judgements[4].move.best_move_san
    assert best_san not in window.details.text()
    assert window.board.arrows == []
    assert not any(best_san in t for t in texts)

    # Selecting the mistake in the list starts the puzzle at the position before it.
    window.mistakes.setCurrentRow(0)
    assert window.retry_ply == 5
    assert window.board.board.fen() == window.boards[4].fen()
    assert window.board.arrows == []
    window.close()


@requires_stockfish
def test_retry_mode_judges_attempts(qapp, monkeypatch):
    window = MainWindow()
    monkeypatch.setattr(window, "_ask_my_color", lambda headers: chess.WHITE)
    window.load_game(read_game((DATA / "hung_queen.pgn").read_text()), "test")
    wait_until(qapp, lambda: window.analysis is not None)

    window.go_to(5)  # 3. Qxe5+??
    assert window.retry_button.isVisibleTo(window)
    window.start_retry()
    assert window.retry_ply == 5
    assert window.board.board.fen() == window.boards[4].fen()
    assert window.board.interactive_color == chess.WHITE

    # Repeating the blunder is rejected and shows the refutation.
    window.board.move_made.emit(chess.Move.from_uci("h5e5"))
    wait_until(qapp, lambda: "✗" in window.retry_panel.feedback.text())
    assert "Nxe5" in window.retry_panel.feedback.text()

    # Undo puts the position back for another try.
    assert window.retry_panel.undo_button.isEnabled()
    window.retry_panel.undo_button.click()
    assert window.board.board.fen() == window.boards[4].fen()
    assert window.board.interactive_color == chess.WHITE
    assert not window.retry_panel.undo_button.isEnabled()

    # A sound developing move fixes it and ticks the mistake off.
    window.board.move_made.emit(chess.Move.from_uci("f1c4"))
    wait_until(qapp, lambda: "✓" in window.retry_panel.feedback.text())
    assert 5 in window.solved
    assert window.mistakes.item(0).text().startswith("✓")

    # Navigating away leaves retry mode.
    window.go_to(0)
    assert window.retry_ply is None and window.board.interactive_color is None
    window.close()


@requires_stockfish
def test_show_correct_move_reveals_answer(qapp, monkeypatch, ollama):
    from chesscoach.explain import HOST_SETTING

    window = MainWindow()
    window.db.set_setting(HOST_SETTING, ollama)
    monkeypatch.setattr(window, "_ask_my_color", lambda headers: chess.WHITE)
    window.load_game(read_game((DATA / "hung_queen.pgn").read_text()), "test")
    wait_until(qapp, lambda: window.analysis is not None)

    window.start_retry(5)
    best = window.judgements[4].move
    assert best.best_move_san not in window.retry_panel.feedback.text()
    assert window.retry_panel.explain_button.isHidden()

    window.retry_panel.answer_button.click()
    assert 5 in window.revealed
    assert not window.retry_panel.explain_button.isHidden()  # the answer is out: it may be explained
    from chesscoach.gui.keymap import Command

    window.run_key_command(Command("explain"))
    wait_until(qapp, lambda: "Your knight was taken." in window.retry_panel.explanation.text())
    assert best.best_move_san in window.retry_panel.feedback.text()
    arrow = window.board.arrows[0]
    assert chess.Move(arrow.start, arrow.end).uci() == best.best_move_uci[:4]
    assert window.mistakes.item(0).text().startswith("👁")
    assert best.best_move_san in window.mistakes.item(0).text()
    # The board stays playable so the revealed move can be tried.
    assert window.board.interactive_color == chess.WHITE
    window.exit_retry()
    assert window.retry_panel.explanation.isHidden()
    # Back to browsing (q): the position after your move, with no leftover arrow.
    assert window.board.board.fen() == window.boards[5].fen()
    assert window.board.arrows == []
    assert f"Best was <b>{best.best_move_san}</b>" in window.details.text()
    window.close()


@requires_stockfish
def test_original_move_stays_marked_in_puzzle(qapp, monkeypatch):
    window = MainWindow()
    monkeypatch.setattr(window, "_ask_my_color", lambda headers: chess.WHITE)
    window.load_game(read_game((DATA / "hung_queen.pgn").read_text()), "test")
    wait_until(qapp, lambda: window.analysis is not None)

    window.start_retry(5)  # 3. Qxe5+?? was h5 -> e5
    marked = {sq for sq, _ in window.board.marks}
    assert marked == {chess.H5, chess.E5}
    assert "red" in window.retry_panel.prompt.text()  # a blunder is marked in red

    # Still marked after a (wrong) attempt and after undo.
    window.board.move_made.emit(chess.Move.from_uci("h5e5"))
    wait_until(qapp, lambda: "✗" in window.retry_panel.feedback.text())
    assert {sq for sq, _ in window.board.marks} == {chess.H5, chess.E5}
    window.retry_panel.undo_button.click()
    assert {sq for sq, _ in window.board.marks} == {chess.H5, chess.E5}

    window.exit_retry()
    assert window.board.marks == []
    window.close()


@requires_stockfish
def test_solving_the_last_mistake_does_not_offer_next(qapp, monkeypatch):
    window = MainWindow()
    monkeypatch.setattr(window, "_ask_my_color", lambda headers: chess.WHITE)
    window.load_game(read_game((DATA / "hung_queen.pgn").read_text()), "test")
    wait_until(qapp, lambda: window.analysis is not None)
    assert window._unsolved_plies() == [5]  # Qxe5+?? is White's only mistake

    window.start_retry(5)
    assert not window.retry_panel.next_button.isEnabled()  # nothing else to go to
    window.board.move_made.emit(chess.Move.from_uci("f1c4"))
    wait_until(qapp, lambda: "✓" in window.retry_panel.feedback.text())

    text = window.retry_panel.feedback.text()
    assert "last one" in text
    assert "Next mistake" not in text
    assert not window.retry_panel.next_button.isEnabled()
    window.close()


@requires_stockfish
def test_mistakes_and_retries_are_saved_to_the_database(qapp, monkeypatch):
    from chesscoach.db import MistakeDB

    def open_and_analyze():
        window = MainWindow()
        monkeypatch.setattr(window, "_ask_my_color", lambda headers: chess.WHITE)
        window.load_game(read_game((DATA / "hung_queen.pgn").read_text()), "test")
        wait_until(qapp, lambda: window.analysis is not None)
        return window

    window = open_and_analyze()
    mine = [j.move.ply for j in window.judgements if j.judgement.is_error and j.move.mover == chess.WHITE]
    assert sorted(window.mistake_ids) == mine and 5 in mine
    assert "saved" in window.statusBar().currentMessage()

    window.start_retry(5)
    window.board.move_made.emit(chess.Move.from_uci("h5e5"))  # the blunder again
    wait_until(qapp, lambda: "✗" in window.retry_panel.feedback.text())
    window.retry_panel.answer_button.click()
    window.retry_panel.answer_button.click()  # a second click is not a second reveal
    window.board.move_made.emit(chess.Move.from_uci(window.judgements[4].move.best_move_uci))
    wait_until(qapp, lambda: "✓" in window.retry_panel.feedback.text())
    window.close()

    # Opening the same game again adds nothing, and remembers the puzzle's outcome.
    window = open_and_analyze()
    assert "already" in window.statusBar().currentMessage()
    assert 5 in window.solved and 5 in window.revealed
    assert window.mistakes.item(0).text().startswith("✓")
    window.close()

    with MistakeDB().connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM mistakes").fetchone()[0] == len(mine)
        stats = conn.execute(
            "SELECT s.* FROM mistake_stats s JOIN mistakes m ON m.id = s.mistake_id WHERE m.ply = 5"
        ).fetchone()
        kinds = [r[0] for r in conn.execute("SELECT kind FROM retries ORDER BY id")]
    assert (stats["attempts"], stats["solved"], stats["revealed"]) == (2, 1, 1)
    assert kinds == ["attempt", "reveal", "attempt"]



@requires_stockfish
def test_database_errors_do_not_break_the_window(qapp, monkeypatch, tmp_path):
    from chesscoach.db import MistakeDB

    blocker = tmp_path / "not-a-dir"
    blocker.write_text("")
    window = MainWindow()
    window.db = MistakeDB(blocker / "mistakes.sqlite3")
    monkeypatch.setattr(window, "_ask_my_color", lambda headers: chess.WHITE)
    window.load_game(read_game((DATA / "hung_queen.pgn").read_text()), "test")
    wait_until(qapp, lambda: window.analysis is not None)

    assert "could not save" in window.statusBar().currentMessage()
    assert window.mistakes.count() > 0
    window.start_retry(5)
    window.board.move_made.emit(chess.Move.from_uci("f1c4"))
    wait_until(qapp, lambda: "✓" in window.retry_panel.feedback.text())
    window.close()


@requires_stockfish
def test_tags_hide_the_missed_pattern_until_solved_or_revealed(qapp, monkeypatch):
    from chesscoach.tags import Tag

    window = MainWindow()
    monkeypatch.setattr(window, "_ask_my_color", lambda headers: chess.WHITE)
    window.load_game(read_game((DATA / "hung_queen.pgn").read_text()), "test")
    wait_until(qapp, lambda: window.analysis is not None)
    assert window.tags[5] == [Tag.HUNG_PIECE, Tag.OPENING]
    assert window.mistakes.item(0).text().endswith("Hung a piece · Opening")

    # Pretend the engine's move was a fork: that tag is a spoiler.
    window.tags[5] = [Tag.HUNG_PIECE, Tag.MISSED_FORK, Tag.OPENING]
    window._populate_mistakes()
    window.go_to(5)
    assert "Missed fork" not in window.mistakes.item(0).text()
    assert "Hung a piece" in window.details.text() and "Missed fork" not in window.details.text()
    window.start_retry(5)
    assert "Missed fork" not in window.retry_panel.feedback.text()

    # Solving the puzzle shows it ...
    window.board.move_made.emit(chess.Move.from_uci("f1c4"))
    wait_until(qapp, lambda: "✓" in window.retry_panel.feedback.text())
    assert "Pattern: <b>Missed fork</b>" in window.retry_panel.feedback.text()
    assert "Missed fork" in window.mistakes.item(0).text()

    # ... and so does revealing the answer.
    window.solved.clear()
    window._populate_mistakes()
    assert "Missed fork" not in window.mistakes.item(0).text()
    window.retry_panel.answer_button.click()
    assert "Missed fork" in window.retry_panel.feedback.text()
    assert "Missed fork" in window.mistakes.item(0).text()
    window.close()


@requires_stockfish
def test_opponents_mistakes_show_every_tag(qapp, monkeypatch):
    from chesscoach.tags import Tag

    window = MainWindow()
    monkeypatch.setattr(window, "_ask_my_color", lambda headers: chess.BLACK)
    window.load_game(read_game((DATA / "hung_queen.pgn").read_text()), "test")
    wait_until(qapp, lambda: window.analysis is not None)
    window.tags[5] = [Tag.MISSED_FORK]
    window.go_to(5)  # White's blunder; you played Black, so its answer is no secret
    assert "Tags: Missed fork" in window.details.text()
    window.close()


@requires_stockfish
def test_report_lists_mistakes_and_opens_one_as_a_puzzle(qapp, monkeypatch):
    from chesscoach.db import MistakeDB

    window = MainWindow()
    monkeypatch.setattr(window, "_ask_my_color", lambda headers: chess.WHITE)
    window.load_game(read_game((DATA / "hung_queen.pgn").read_text()), "test")
    wait_until(qapp, lambda: window.analysis is not None)
    best_san = window.judgements[4].move.best_move_san
    window.close()

    window = MainWindow()
    window.show_report()
    text = window._report.browser.toPlainText()
    assert "My top mistakes" in text and "Hung a piece" in text and "By phase" in text
    assert "Retry" in text
    assert best_san not in window._report.browser.toHtml()

    # Clicking Retry opens the game and starts the puzzle without asking for your side.
    def no_asking(headers):
        raise AssertionError("the database knows your side")

    monkeypatch.setattr(window, "_ask_my_color", no_asking)
    with MistakeDB().connect() as conn:
        mistake_id = conn.execute("SELECT id FROM mistakes WHERE ply = 5").fetchone()[0]
    window._report._link_clicked(QtCore.QUrl(f"mistake:{mistake_id}"))
    assert not window._report.isVisible()
    wait_until(qapp, lambda: window.retry_ply == 5)
    assert window.my_color == chess.WHITE
    assert window.board.board.fen() == window.boards[4].fen()
    assert window.board.arrows == []

    # Filters that match nothing say so.
    window._report.time_control.setCurrentIndex(window._report.time_control.findText("Bullet"))
    assert "No games match" in window._report.browser.toPlainText()
    window.close()


def test_report_on_an_empty_database(qapp):
    window = MainWindow()
    window.show_report()
    assert "No games in your mistake database yet" in window._report.browser.toPlainText()
    window.close()


def _stored_hung_queen(qapp, monkeypatch):
    """Analyze the hung-queen game once so its blunder is in the mistake database."""
    window = MainWindow()
    monkeypatch.setattr(window, "_ask_my_color", lambda headers: chess.WHITE)
    window.load_game(read_game((DATA / "hung_queen.pgn").read_text()), "test")
    wait_until(qapp, lambda: window.analysis is not None)
    best = window.judgements[4].move
    window.close()
    return best


@requires_stockfish
def test_practice_session_grades_cards_and_replays_a_missed_one(qapp, monkeypatch):
    import datetime as dt

    from chesscoach.db import MistakeDB
    from chesscoach.deck import Deck
    from chesscoach.gui.practice_window import PracticeWindow
    from chesscoach.tags import Tag

    best = _stored_hung_queen(qapp, monkeypatch)
    today = dt.date(2026, 11, 26)
    window = PracticeWindow(MistakeDB(), today=today)
    window.show()
    window.start()
    card = window.card
    assert card is not None and card.mistake.ply == 5
    assert "Card 1 of 1 · new card" in window.header.text()
    # Set up from the FEN, your side to move, the opponent's last move (2... Nc6) highlighted.
    assert window.board.board.fen() == card.mistake.fen_before
    assert window.board.interactive_color == chess.WHITE
    assert window.board.highlight == (chess.B8, chess.C6)
    assert "Qxe5+??" in window.retry_panel.prompt.text()
    shown = window.retry_panel.prompt.text() + window.retry_panel.feedback.text() + window.info.text()
    assert best.best_move_san not in shown and window.board.arrows == []
    assert "Open the game" not in window.info.text()

    # A "missed" tag stays hidden until the card is solved or revealed in this review.
    object.__setattr__(card, "tags", [Tag.HUNG_PIECE, Tag.MISSED_FORK, Tag.OPENING])
    window._update_info()
    assert "Hung a piece" in window.info.text() and "Missed fork" not in window.info.text()

    window.board.move_made.emit(chess.Move.from_uci("h5e5"))  # the blunder again
    wait_until(qapp, lambda: "✗" in window.retry_panel.feedback.text())
    window.retry_panel.answer_button.click()
    assert best.best_move_san in window.retry_panel.feedback.text()
    assert "Missed fork" in window.info.text() and "Open the game" in window.info.text()
    window.board.move_made.emit(chess.Move.from_uci(best.best_move_uci))
    wait_until(qapp, lambda: "✓" in window.retry_panel.feedback.text())

    # Revealed before solving: a miss. It comes back once at the end, ungraded.
    window.retry_panel.next_button.click()
    assert "Missed" in window.last_result.text()
    assert "Once more, not graded: 1 of 1" in window.header.text()
    assert "Missed fork" not in window.info.text()
    window.board.move_made.emit(chess.Move.from_uci(best.best_move_uci))
    wait_until(qapp, lambda: "✓" in window.retry_panel.feedback.text())
    window.retry_panel.next_button.click()
    assert window.finished
    assert "1 card reviewed" in window.header.text() and "1 missed" in window.header.text()
    assert "Tomorrow: 1 card due" in window.header.text()
    window.close()

    deck = Deck(MistakeDB())
    assert (deck.card(card.mistake_id).box, deck.card(card.mistake_id).due) == (
        1, today + dt.timedelta(days=1),
    )
    with MistakeDB().connect() as conn:
        grades = [r[0] for r in conn.execute("SELECT grade FROM reviews")]
        kinds = [r[0] for r in conn.execute("SELECT kind FROM retries ORDER BY id")]
    assert grades == ["fail"]  # the replay was not graded
    assert kinds == ["attempt", "reveal", "attempt", "attempt"]

    # The next day it's due; finding a good move first try is a pass.
    window = PracticeWindow(MistakeDB(), today=today + dt.timedelta(days=1))
    window.show()
    window.start()
    assert "box 1 of 7" in window.header.text()
    window.board.move_made.emit(chess.Move.from_uci("f1c4"))
    wait_until(qapp, lambda: "✓" in window.retry_panel.feedback.text())
    window.run_key_command("done")  # q ends the session and grades the card
    assert "1 pass" in window.header.text()
    window.close()
    assert deck.card(card.mistake_id).box == 2


def test_practice_with_an_empty_deck(qapp):
    from chesscoach.db import MistakeDB
    from chesscoach.gui.practice_window import PracticeWindow

    window = PracticeWindow(MistakeDB())
    window.show()
    window.start()
    assert window.finished and "Nothing to practice" in window.header.text()
    assert "deck is empty" in window.header.text()
    window.close()


def test_practice_window_sets_new_cards_a_day(qapp):
    from chesscoach.db import MistakeDB
    from chesscoach.deck import Deck
    from chesscoach.gui.practice_window import PracticeWindow

    window = PracticeWindow(MistakeDB())
    assert window.new_per_day.value() == 10
    window.new_per_day.setValue(25)
    assert Deck(MistakeDB()).new_per_day == 25
    assert "next session" in window.message.text()
    window.close()
    assert PracticeWindow(MistakeDB()).new_per_day.value() == 25


@requires_stockfish
def test_leaving_a_card_untouched_skips_it(qapp, monkeypatch):
    from chesscoach.db import MistakeDB
    from chesscoach.gui.practice_window import PracticeWindow

    _stored_hung_queen(qapp, monkeypatch)
    window = PracticeWindow(MistakeDB())
    window.show()
    window.start()
    window.close()  # closing the window leaves the card: nothing done, nothing recorded
    with MistakeDB().connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM reviews").fetchone()[0] == 0


def test_ctrl_p_opens_practice(qapp):
    window = MainWindow()
    window.show_practice()
    assert window._practice.isVisible()
    first = window._practice
    window.show_practice()  # a running session is brought forward, not restarted
    assert window._practice is first
    window._practice.close()
    window.close()


@requires_stockfish
def test_practice_moves_can_be_typed_on_the_command_line(qapp, monkeypatch):
    from PySide6.QtTest import QTest

    from chesscoach.db import MistakeDB
    from chesscoach.gui.practice_window import PracticeWindow

    _stored_hung_queen(qapp, monkeypatch)
    window = PracticeWindow(MistakeDB())
    window.show()
    window.start()
    qapp.processEvents()

    QTest.keyClicks(window.board, ":")
    assert window.command_line.isVisible() and window.command_line.text() == ":"
    # Letters go to the line, not to the puzzle keys (H would be a hint, s the answer).
    QTest.keyClicks(window.command_line, "Hs")
    assert not window.review.used_hint and not window.revealed_now
    window.command_line.setText(":")

    QTest.keyClicks(window.command_line, "bc")  # lowercase works too
    assert window.board.preview_move() is None  # not a full move yet
    QTest.keyClicks(window.command_line, "4")
    assert window.board.preview_move() == chess.Move.from_uci("f1c4")  # blue preview arrow
    QTest.keyClick(window.command_line, QtCore.Qt.Key.Key_Return)
    assert not window.command_line.isVisible()
    wait_until(qapp, lambda: "✓" in window.retry_panel.feedback.text())
    assert window.review.grade is not None and window.review.grade.value == "pass"

    # While an attempt is shown, a typed move asks you to undo first.
    window.command_line.setText(":Nf3")
    window._run_command_line()
    assert "undo" in window.message.text()

    # App commands from the main window aren't available here; :q ends the session.
    window.command_line.setText(":report")
    window._run_command_line()
    assert "works in the main window" in window.message.text()
    window.command_line.setText(":q")
    window._run_command_line()
    assert window.finished and "1 pass" in window.header.text()
    window.close()


def test_explain_is_offered_only_once_the_answer_is_out(qapp):
    from test_explain import _store_mistake

    from chesscoach.db import MistakeDB
    from chesscoach.gui.practice_window import PracticeWindow

    db = MistakeDB()
    _store_mistake(db)
    # No Ollama: no button, even after revealing.
    window = PracticeWindow(db)
    window.show()
    window.start()
    window.reveal()
    assert not window.retry_panel.explain_button.isVisible()
    window.close()


def test_explain_button_writes_and_keeps_an_explanation(qapp, ollama):
    from conftest import FakeOllama
    from test_explain import _store_mistake

    from chesscoach.db import MistakeDB
    from chesscoach.explain import HOST_SETTING
    from chesscoach.gui.practice_window import PracticeWindow

    db = MistakeDB()
    _store_mistake(db)
    db.set_setting(HOST_SETTING, ollama)
    window = PracticeWindow(db)
    window.show()
    window.start()
    panel = window.retry_panel
    assert not panel.explain_button.isVisible()  # unsolved: it would name the best move
    window.run_key_command("explain")
    assert FakeOllama.requests == [] and not panel.explanation.isVisible()

    window.reveal()
    assert panel.explain_button.isVisible()
    window.run_key_command("explain")
    wait_until(qapp, lambda: "Your knight was taken." in panel.explanation.text())
    assert not panel.explain_button.isVisible()
    window.undo()  # going back to the position keeps the explanation
    assert panel.explanation.isVisible()
    window.close()
    assert len(FakeOllama.requests) == 1


def test_try_moves_explores_without_counting_and_restores_the_puzzle(qapp):
    from test_explain import FEN, _store_mistake

    from chesscoach.db import MistakeDB
    from chesscoach.gui.keymap import Mode
    from chesscoach.gui.practice_window import PracticeWindow

    db = MistakeDB()
    _store_mistake(db)
    window = PracticeWindow(db)
    window.show()
    window.start()
    panel, board = window.retry_panel, window.board
    feedback = panel.feedback.text()
    marks = list(board.marks)

    window.run_key_command("try_moves")
    assert window.mode is Mode.TRY and not panel.try_box.isHidden() and panel.puzzle_box.isHidden()
    assert "once you solve the puzzle or reveal it" in panel.try_text.text()
    assert "Bb5" not in panel.try_text.text()  # no spoilers before the answer is out
    assert board.marks == [] and board.interactive_color == chess.WHITE
    # Both sides move; nothing is judged.
    window.board.move_made.emit(chess.Move.from_uci("f3g5"))
    assert board.interactive_color == chess.BLACK
    window.board.move_made.emit(chess.Move.from_uci("d8g5"))
    import re

    def plain() -> str:
        return re.sub(r"<[^>]+>", "", panel.try_text.text())

    assert "start · 3. Ng5 Qxg5" in plain()
    window.run_key_command("try_back")
    assert board.board.fen().startswith("r1bqkbnr/pppp1ppp/2n5/4p1N1")
    window.run_key_command("try_exit")

    assert window.mode is Mode.PUZZLE and panel.try_box.isHidden() and not panel.puzzle_box.isHidden()
    assert board.board.fen() == FEN and board.marks == marks
    assert board.interactive_color == chess.WHITE and panel.feedback.text() == feedback
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM retries").fetchone()[0] == 0

    # Once the answer is out, the engine line can be stepped through and branched off.
    window.reveal()
    arrows = list(board.arrows)
    window.run_key_command("try_moves")
    assert "<i>3. Bb5</i>" in panel.try_text.text()
    assert board.board.fen() == FEN  # still starts at the puzzle position
    window.run_key_command("try_end")
    assert board.board.fullmove_number == 5  # Bb5 a6 Ba4 Nf6 played
    window.run_key_command("try_start")
    window.run_key_command("try_forward")
    window.board.move_made.emit(chess.Move.from_uci("d7d6"))  # instead of a6
    assert "3. Bb5 d6" in plain() and "<i>3. Bb5</i>" in panel.try_text.text()
    assert "<i>d6" not in panel.try_text.text()  # your own move isn't the engine's
    window.run_key_command("try_exit")
    assert board.board.fen() == FEN and board.arrows == arrows  # the green answer arrow is back
    window.close()
    with db.connect() as conn:
        assert [r[0] for r in conn.execute("SELECT kind FROM retries")] == ["reveal"]


@requires_stockfish
def test_try_moves_in_the_main_window_keeps_a_wrong_attempt_on_screen(qapp, monkeypatch):
    from chesscoach.gui.keymap import Command, Mode

    window = MainWindow()
    monkeypatch.setattr(window, "_ask_my_color", lambda headers: chess.WHITE)
    window.load_game(read_game((DATA / "hung_queen.pgn").read_text()), "test")
    wait_until(qapp, lambda: window.analysis is not None)
    window.start_retry(5)
    window.board.move_made.emit(chess.Move.from_uci("h5e5"))  # the blunder again
    wait_until(qapp, lambda: "✗" in window.retry_panel.feedback.text())
    wait_until(qapp, lambda: not window._attempt_thread.isRunning())
    shown = (window.board.board.fen(), list(window.board.arrows), window.retry_panel.feedback.text())

    window.run_key_command(Command("try_moves"))
    assert window.mode is Mode.TRY and "TRY" in window.mode_label.text()
    assert window.board.board.fen() == window.boards[4].fen()  # the puzzle position, not the attempt
    window.board.move_made.emit(chess.Move.from_uci("f1c4"))
    assert window.retry_panel.feedback.text() == shown[2]  # not judged
    window.run_key_command(Command("try_exit"))
    assert window.mode is Mode.PUZZLE
    assert (window.board.board.fen(), window.board.arrows, window.retry_panel.feedback.text()) == shown
    assert window.board.interactive_color is None  # still showing the attempt; u to undo
    window.close()


def test_full_screen_is_remembered_per_window(qapp):
    from chesscoach.gui.fullscreen import MAIN_KEY, PRACTICE_KEY, toggle_full_screen, wants_full_screen

    QtCore.QSettings().remove("window")
    window = MainWindow()
    window.show()
    toggle_full_screen(window, MAIN_KEY)
    assert window.isFullScreen() and wants_full_screen(MAIN_KEY)
    assert not wants_full_screen(PRACTICE_KEY)  # each window keeps its own choice

    window.show_practice()  # opens the way it was left: not full screen
    assert not window._practice.isFullScreen()
    toggle_full_screen(window._practice, PRACTICE_KEY)
    window._practice.close()
    window.show_practice()  # a new session comes back full screen
    assert window._practice.isFullScreen()
    window._practice.close()

    toggle_full_screen(window, MAIN_KEY)
    assert not window.isFullScreen() and not wants_full_screen(MAIN_KEY)
    window.close()


def test_maximized_and_size_are_remembered_per_window(qapp):
    from chesscoach.gui.fullscreen import MAIN_KEY, show_window, wants_maximized

    QtCore.QSettings().remove("window")
    window = MainWindow()
    show_window(window, MAIN_KEY)
    window.showMaximized()  # what a title-bar double-click does
    assert wants_maximized(MAIN_KEY)

    window.show_practice()
    assert not window._practice.isMaximized()
    window._practice.showNormal()
    window._practice.resize(950, 650)
    window._practice.showMaximized()
    window._practice.close()
    window.show_practice()  # a new session comes back maximized
    assert window._practice.isMaximized()
    window._practice.showNormal()  # and un-maximizes to the size it had
    assert window._practice.size() == QtCore.QSize(950, 650)
    window._practice.close()
    window.close()

    again = MainWindow()
    show_window(again, MAIN_KEY)
    assert again.isMaximized()
    again.close()
    QtCore.QSettings().remove("window")


def test_menu_bar_has_alt_letters_and_follows_the_puzzle_state(qapp):
    window = MainWindow()
    menus = {a.text(): a.menu() for a in window.menuBar().actions()}
    assert list(menus) == ["&File", "&Game", "P&uzzle", "P&ractice", "&Help"]
    letters = [t[t.index("&") + 1].lower() for t in menus]
    assert len(set(letters)) == len(letters)  # every Alt letter opens one menu
    for menu in menus.values():
        items = [a.text() for a in menu.actions() if not a.isSeparator()]
        item_letters = [t[t.index("&") + 1].lower() for t in items]
        assert len(set(item_letters)) == len(item_letters), items

    puzzle = window.puzzle_menu
    puzzle.aboutToShow.emit()
    texts = {a.text().split("\t")[0]: a for a in puzzle.actions() if not a.isSeparator()}
    assert texts["&Hint"].text() == "&Hint\tH"  # the key is shown, not made a shortcut
    assert texts["&Hint"].shortcut().isEmpty()
    assert not any(a.isEnabled() for a in texts.values())  # no puzzle open
    toolbar_texts = [a.iconText() for a in window.findChild(QtWidgets.QToolBar).actions() if a.text()]
    assert "Chess.com…" in toolbar_texts and not any("&" in t or "\t" in t for t in toolbar_texts)
    window.close()


@requires_stockfish
def test_puzzle_menu_items_work_in_a_puzzle(qapp, monkeypatch):
    window = MainWindow()
    monkeypatch.setattr(window, "_ask_my_color", lambda headers: chess.WHITE)
    window.load_game(read_game((DATA / "hung_queen.pgn").read_text()), "test")
    wait_until(qapp, lambda: window.analysis is not None)
    window.start_retry(5)
    puzzle = window.puzzle_menu
    puzzle.aboutToShow.emit()
    texts = {a.text().split("\t")[0]: a for a in puzzle.actions() if not a.isSeparator()}
    assert texts["&Hint"].isEnabled() and texts["&Try moves"].isEnabled()
    assert not texts["&Undo your attempt"].isEnabled() and not texts["&Back to the puzzle"].isEnabled()
    texts["&Try moves"].trigger()
    assert window.trying.active
    puzzle.aboutToShow.emit()
    assert texts["&Back to the puzzle"].isEnabled() and not texts["&Hint"].isEnabled()
    texts["&Back to the puzzle"].trigger()
    puzzle.aboutToShow.emit()  # the menu refreshes each time it opens
    texts["&Show correct move"].trigger()
    assert 5 in window.revealed
    texts["&Done"].trigger()
    assert window.retry_ply is None
    window.close()


def test_alt_letters_are_underlined_only_while_alt_is_held(qapp):
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QStyle

    from chesscoach.gui import mnemonics

    old = qapp.style().name()
    style = mnemonics.install(qapp)
    try:
        hint = QStyle.StyleHint.SH_UnderlineShortcut
        assert qapp.style().styleHint(hint) == 0
        window = MainWindow()
        press = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Alt, Qt.KeyboardModifier.AltModifier)
        release = QKeyEvent(QEvent.Type.KeyRelease, Qt.Key.Key_Alt, Qt.KeyboardModifier.NoModifier)
        QtWidgets.QApplication.sendEvent(window, press)
        assert style.showing and qapp.style().styleHint(hint) == 1
        QtWidgets.QApplication.sendEvent(window, release)
        assert not style.showing
        window.close()
    finally:
        qapp.removeEventFilter(style.watcher)
        qapp.setStyle(old)


def test_practice_asks_before_n_leaves_a_started_card(qapp, monkeypatch):
    from test_explain import _store_mistake

    from chesscoach.db import MistakeDB
    from chesscoach.gui import dialogs

    db = MistakeDB()
    _store_mistake(db)
    asked = []
    answer = {"leave": False}

    def confirmed(self):
        asked.append(self.text())
        return answer["leave"]

    monkeypatch.setattr(dialogs.LeavePuzzleDialog, "confirmed", confirmed)
    from chesscoach.gui.practice_window import PracticeWindow

    window = PracticeWindow(db)
    window.show()
    window.start()
    card = window.card
    window.hint()
    window.run_key_command("next_mistake")  # n by accident: stay
    assert window.card is card and not window.finished and len(asked) == 1
    assert "counts as missed" in asked[0]
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM reviews").fetchone()[0] == 0
    answer["leave"] = True
    window.retry_panel.next_button.click()  # the button asks too
    assert window.replay and len(asked) == 2  # left as missed: its extra look comes next
    window.hint()
    window.next_card()
    assert "extra look" in asked[2] and window.finished
    window.close()


def test_practice_leaves_an_untouched_or_revealed_card_without_asking(qapp, monkeypatch):
    from test_explain import _store_mistake

    from chesscoach.db import MistakeDB
    from chesscoach.gui import dialogs
    from chesscoach.gui.practice_window import PracticeWindow

    def confirmed(self):
        raise AssertionError("asked")

    monkeypatch.setattr(dialogs.LeavePuzzleDialog, "confirmed", confirmed)
    db = MistakeDB()
    _store_mistake(db)
    window = PracticeWindow(db)
    window.show()
    window.start()
    window.next_card()  # untouched: a skip
    assert window.finished
    window.close()

    window = PracticeWindow(db)
    window.show()
    window.start()
    window.hint()
    window.reveal()
    window.next_card()  # the answer is out: nothing to lose
    window.close()


def test_leave_dialog_keys(qapp):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QKeyEvent

    from chesscoach.gui.dialogs import LeavePuzzleDialog

    for key, text, leaves in [(Qt.Key.Key_N, "n", False), (Qt.Key.Key_Y, "y", True)]:
        dialog = LeavePuzzleDialog("Go anyway?")
        dialog.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier, text))
        assert (dialog.clickedButton() is dialog.leave) is leaves
    assert LeavePuzzleDialog("x").defaultButton().text().startswith("Stay")


@requires_stockfish
def test_main_window_asks_before_n_leaves_a_tried_puzzle(qapp, monkeypatch):
    from chesscoach.gui import dialogs
    from chesscoach.gui.keymap import Command

    asked = []
    monkeypatch.setattr(dialogs.LeavePuzzleDialog, "confirmed", lambda self: asked.append(1) or False)
    window = MainWindow()
    monkeypatch.setattr(window, "_ask_my_color", lambda headers: chess.WHITE)
    window.load_game(read_game((DATA / "hung_queen.pgn").read_text()), "test")
    wait_until(qapp, lambda: window.analysis is not None)
    window.filter_box.setCurrentIndex(0)  # all mistakes: two to step between
    window.start_retry(5)
    window.run_key_command(Command("prev_mistake"))  # untouched: no question
    assert window.retry_ply == 3 and asked == []
    window.run_key_command(Command("hint"))
    window.run_key_command(Command("next_mistake"))
    assert window.retry_ply == 3 and asked == [1]  # stayed
    window.run_key_command(Command("solution"))  # revealed: free to go
    window.run_key_command(Command("next_mistake"))
    assert window.retry_ply == 5 and asked == [1]
    window.close()
