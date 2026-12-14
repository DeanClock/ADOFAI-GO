from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
import time
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from adofai_publisher.config import Settings
from adofai_publisher.ui.main_window import MainWindow


@pytest.fixture
def window(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    app = QApplication.instance() or QApplication([])
    settings = Settings(tmp_path / "settings.json")
    settings.set("auto_check_updates", False)
    win = MainWindow(settings)
    yield win
    win._update_download_worker = None
    win._busy = False
    win.close()
    win.deleteLater()
    app.processEvents()


def test_update_survives_navigation_and_cancel(window):
    page = window.settings_page
    window.open_page("settings", "about")
    page.show_update_result(dict(has_update=True, latest="v99", body="合成更新说明",
                                 assets=[dict(name="ADOFAI-GO-v99.exe", url="https://example.org/test.exe")]))
    calls = []
    window._update_download_worker = SimpleNamespace(cancel=lambda: calls.append(1))
    page.set_update_download_started()
    window._on_update_download_progress(42, 100)
    for stage in ("download", "checksum", "cancel"):
        if stage == "checksum":
            window._on_update_download_stage(stage)
        if stage == "cancel":
            page.update_cancel_button.click()
            assert calls == [1]
        status = page.update_status.text()
        window.open_page("home")
        window.open_page("settings", "about")
        assert not page.update_progress_panel.isHidden()
        assert page.update_progress.value() == 42
        assert not page.update_notes_scroll.isHidden()
        assert page.update_notes.text() == "合成更新说明"
        assert page.update_status.text() == status
        assert page.update_cancel_button.isEnabled() == (stage != "cancel")
        assert not page.update_check_button.isEnabled()
    window._on_update_download_cancelled("")
    assert page.update_progress_panel.isHidden() and page.update_check_button.isEnabled()


@pytest.mark.parametrize("how", ["button", "escape", "window"])
def test_close_requests_cancel_and_keeps_profile_until_exit(window, monkeypatch, how):
    jobs = []
    def start(worker, **options):
        jobs.append((worker, options))
    monkeypatch.setattr(window, "_start_worker", start)
    window._open_tuf_submission_list()
    dialog = window._tuf_list_dialog
    worker, options = jobs[0]
    cancelled = []
    monkeypatch.setattr(worker, "cancel", lambda: cancelled.append(1), raising=False)
    if how == "button":
        next(b for b in dialog.findChildren(QPushButton) if b.text() == "关闭").click()
    elif how == "escape":
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
    else:
        dialog.close()
    assert cancelled == [1] and not dialog.isVisible()
    assert window._busy
    options["on_thread_finished"]()
    assert not window._busy and window.history.tuf_list_button.isEnabled()
    window._open_tuf_submission_list()
    assert len(jobs) == 2
    options["on_failed"]("迟到的旧结果")
    assert "迟到" not in dialog.status_label.text()
    jobs[1][1]["on_thread_finished"]()
    dialog.close()


def test_real_list_cancel_during_stalled_get_releases_browser(window, tmp_path, monkeypatch):
    from adofai_publisher import tuf_submitter

    entered, release = threading.Event(), threading.Event()
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            calls.append(self.path)
            if self.path == "/v2/auth/session":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"user":{"id":"synthetic"}}')
            else:
                entered.set()
                release.wait(30)

    def wait_until(condition, timeout):
        end = time.monotonic() + timeout
        while not condition() and time.monotonic() < end:
            QApplication.processEvents()
            time.sleep(0.01)
        return condition()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(tuf_submitter, "BASE_URL", f"http://127.0.0.1:{server.server_port}")
    window.settings.set("browser_profile_dir", str(tmp_path / "browser"))
    try:
        window._open_tuf_submission_list()
        assert wait_until(entered.is_set, 30)
        window._tuf_list_dialog.reject()
        assert wait_until(lambda: not window._busy, 15)
        assert window._profile_thread is None and window.history.tuf_list_button.isEnabled()
        assert len(calls) == 2 and "submissions" in calls[1]
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        wait_until(lambda: not window._busy, 10)
