"""Synthetic public-beta resilience probes; never use personal files or services.

Confirmed defects retain unmarked assertions for the required safe behavior.
They intentionally fail until the corresponding production behavior is fixed.
"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from adofai_publisher.config import Settings
from adofai_publisher.histdb import HistoryDB
from adofai_publisher.levellookup import DownloadCancelled, LevelLookup, LookupError
from adofai_publisher.models import Draft, LevelInfo
from adofai_publisher.wizard_state import load_draft, render_text


@pytest.mark.parametrize("field,value", [
    ("speed", "not-a-number"),
    ("judgements", [1, 2]),
    ("review_judgements", [1]),
    ("level", ["unexpected"]),
])
def test_bad_draft_field_does_not_prevent_startup(tmp_path, monkeypatch, field, value):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    payload = Draft(title="Retain this synthetic title").to_dict()
    payload[field] = value
    path = tmp_path / "draft.json"
    before = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    path.write_bytes(before)
    restored = load_draft()
    assert restored is None or isinstance(restored, Draft)
    assert path.read_bytes() == before


@pytest.mark.parametrize("template", [
    "{song.nonexistent}", "{song[not_an_index]}", "{song:{unknown}}",
])
def test_mistyped_custom_template_is_safe(template):
    assert isinstance(render_text(template, {"song": "Synthetic"}), str)


def test_main_window_recovers_from_bad_saved_draft(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    from adofai_publisher.ui.main_window import MainWindow

    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    monkeypatch.setattr("requests.sessions.Session.request",
                        lambda *a, **k: pytest.fail("external network"))
    app = QApplication.instance() or QApplication([])
    payload = Draft(title="Synthetic partially damaged draft").to_dict()
    payload["speed"] = "broken"
    (tmp_path / "draft.json").write_text(json.dumps(payload), encoding="utf-8")
    settings = Settings(tmp_path / "settings.json")
    settings.set("auto_check_updates", False)
    window = MainWindow(settings)
    assert window.workspace is not None
    window.deleteLater()
    app.processEvents()


def test_settings_ui_rejects_or_safely_handles_mistyped_template(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    from adofai_publisher.ui.main_window import MainWindow

    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    monkeypatch.setattr("requests.sessions.Session.request",
                        lambda *a, **k: pytest.fail("external network"))
    app = QApplication.instance() or QApplication([])
    settings = Settings(tmp_path / "settings.json")
    settings.set("auto_check_updates", False)
    window = MainWindow(settings)
    window.settings_page.title_template.setText("{song.nonexistent}")
    if window.settings_page.save() is not False:
        window.workspace._level = LevelInfo(tuf_id=900, song="Synthetic template")
        window.workspace._auto_fill_copy()
        assert window.workspace.title_input.text()
    window.deleteLater()
    app.processEvents()


@pytest.mark.parametrize("operation", ["add", "update", "delete", "clear"])
def test_failed_history_write_keeps_memory_and_disk_consistent(tmp_path, monkeypatch, operation):
    path = tmp_path / "records.json"
    db = HistoryDB(path)
    original = db.add({"song": "Synthetic old record"})
    before_disk = path.read_bytes()
    before_memory = json.loads(json.dumps(db.all()))

    from pathlib import Path
    original_replace = Path.replace

    def fail_replace(source, target):
        if Path(target) == path:
            raise PermissionError("synthetic sharing violation at final replace")
        return original_replace(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", fail_replace)
        with pytest.raises(PermissionError):
            if operation == "add":
                db.add({"song": "Synthetic new record"})
            elif operation == "update":
                db.update(original["id"], {"status": "submitted"})
            elif operation == "delete":
                db.delete(original["id"])
            else:
                db.clear()
    assert path.read_bytes() == before_disk
    assert db.all() == before_memory


def test_unreadable_history_does_not_destroy_original_on_next_write(tmp_path):
    path = tmp_path / "records.json"
    before = b'{"records":[{"song":"Recoverable synthetic record"},'
    path.write_bytes(before)
    db = HistoryDB(path)
    db.add({"song": "New synthetic record"})
    # Recovery may preserve the original in place or in a sibling quarantine.
    assert any(p.is_file() and p.read_bytes() == before for p in tmp_path.iterdir())


class _StreamingResponse:
    headers = {"Content-Type": "application/json"}
    url = "https://synthetic.invalid/chart.adofai"

    def __init__(self, status, event=None):
        self.status_code = status
        self.event = event
        self.closed = False

    def iter_content(self, chunk_size=65536):
        yield b'{"angleData":[0],"settings":{"song":"Synthetic"}}'
        if self.event is not None:
            self.event.set()
        yield b" "

    def close(self):
        self.closed = True


@pytest.mark.parametrize("mode", ["forbidden", "cancel"])
def test_streaming_download_closes_its_response(tmp_path, monkeypatch, mode):
    event = threading.Event()
    response = _StreamingResponse(403 if mode == "forbidden" else 200,
                                  event if mode == "cancel" else None)
    lookup = LevelLookup()
    monkeypatch.setattr(lookup.session, "get", lambda *a, **k: response)
    level = LevelInfo(tuf_id=901, song="Synthetic", dl_link=response.url)
    try:
        with pytest.raises(LookupError if mode == "forbidden" else DownloadCancelled,
                           match="下载被拒绝" if mode == "forbidden" else "取消"):
            lookup.download_level(901, tmp_path, level=level, organize=False,
                                  cancel_event=event)
    finally:
        lookup.close()
    assert response.closed


def test_cancel_during_real_local_read_is_observed_before_server_release(tmp_path, monkeypatch):
    """A controlled local stall, rather than an internet timeout measurement."""
    entered = threading.Event()
    reading = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    cancel = threading.Event()
    outcome = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "100000")
            self.end_headers()
            self.wfile.write(b"{")
            self.wfile.flush()
            entered.set()
            release.wait(4)
            self.close_connection = True

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    serving = threading.Thread(target=server.serve_forever, daemon=True)
    serving.start()
    lookup = LevelLookup(timeout=3)
    lookup.session.trust_env = False
    real_get = lookup.session.get

    def instrumented_get(*args, **kwargs):
        response = real_get(*args, **kwargs)
        original_iter = response.iter_content

        def instrumented_iter(*args, **kwargs):
            # Caller has passed its cancellation check before entering here.
            reading.set()
            yield from original_iter(*args, **kwargs)

        response.iter_content = instrumented_iter
        return response

    monkeypatch.setattr(lookup.session, "get", instrumented_get)
    level = LevelInfo(tuf_id=902, song="Synthetic", dl_link=f"http://127.0.0.1:{server.server_port}/chart")

    def download():
        try:
            lookup.download_level(902, tmp_path, level=level, organize=False,
                                  cancel_event=cancel)
            outcome.append("completed")
        except Exception as exc:
            outcome.append(type(exc).__name__)
        finally:
            lookup.close()
            finished.set()

    worker = threading.Thread(target=download, daemon=True)
    try:
        worker.start()
        assert entered.wait(2), "local server was not reached"
        assert reading.wait(2), "client did not enter its real streaming iterator"
        cancel.set()
        stopped_before_release = finished.wait(0.5)
    finally:
        release.set()
        worker.join(5)
        server.shutdown()
        server.server_close()
        serving.join(2)
    assert not worker.is_alive()
    assert stopped_before_release, f"cancellation waited for server; final outcome={outcome}"
    assert outcome == ["DownloadCancelled"]


def test_valid_draft_and_template_still_round_trip(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    draft = Draft(title="Synthetic normal", speed=1.25)
    (tmp_path / "draft.json").write_text(json.dumps(draft.to_dict()), encoding="utf-8")
    assert load_draft().speed == 1.25
    assert render_text("{song} / {unknown}", {"song": "Normal"}) == "Normal / "


def test_failed_settings_replace_preserves_original(tmp_path, monkeypatch):
    settings = Settings(tmp_path / "settings.json")
    settings.set("theme", "light")
    settings.save()
    before = settings.path.read_bytes()
    from pathlib import Path
    original_replace = Path.replace
    attempts = []

    def fail_target(path, target):
        if target == settings.path:
            attempts.append(path)
            assert path.parent == settings.path.parent
            assert path.is_file() and path.suffix == ".tmp"
            raise PermissionError("synthetic read-only target")
        return original_replace(path, target)

    monkeypatch.setattr(Path, "replace", fail_target)
    settings.set("theme", "dark")
    with pytest.raises(PermissionError):
        settings.save()
    assert settings.path.read_bytes() == before
    assert len(attempts) == 1
    assert not attempts[0].exists()
