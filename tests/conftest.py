import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from chesscoach.engine import EngineNotFoundError, find_stockfish, open_engine, open_engines

DATA = Path(__file__).parent / "data"


def _have_stockfish() -> bool:
    try:
        find_stockfish()
        return True
    except EngineNotFoundError:
        return False


requires_stockfish = pytest.mark.skipif(not _have_stockfish(), reason="Stockfish not installed")


@pytest.fixture(autouse=True)
def _private_cache_dir(tmp_path, monkeypatch):
    """Never read or write the user's real analysis cache."""
    monkeypatch.setenv("CHESSCOACH_CACHE_DIR", str(tmp_path / "cache"))


@pytest.fixture(scope="session")
def engine():
    if not _have_stockfish():
        pytest.skip("Stockfish not installed")
    with open_engine(threads=1) as eng:
        yield eng


@pytest.fixture(scope="session")
def engines():
    if not _have_stockfish():
        pytest.skip("Stockfish not installed")
    with open_engines(3) as engs:
        yield engs


@pytest.fixture(autouse=True)
def _private_mistake_db(tmp_path, monkeypatch):
    """Never read or write the user's real mistake database."""
    monkeypatch.setenv("CHESSCOACH_DB", str(tmp_path / "mistakes.sqlite3"))


@pytest.fixture(autouse=True)
def _no_real_ollama(monkeypatch):
    """Never talk to a real Ollama: port 9 (discard) refuses the connection."""
    monkeypatch.setenv("OLLAMA_HOST", "127.0.0.1:9")


class FakeOllama(BaseHTTPRequestHandler):
    """Answers like Ollama; remembers what it was asked."""

    models = ["qwen2.5:3b"]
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
    FakeOllama.models = ["qwen2.5:3b"]
    FakeOllama.requests = []
    server = HTTPServer(("127.0.0.1", 0), FakeOllama)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
