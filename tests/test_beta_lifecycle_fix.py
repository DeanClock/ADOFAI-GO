"""Lifecycle fixes: synthetic profiles, real Qt threads and loopback HTTP only."""
from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, QThread, Signal
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from adofai_publisher import browser, workers
from adofai_publisher import tuf_submitter
from adofai_publisher.config import Settings
from adofai_publisher.ui import main_window as ui


def wait_until(predicate, timeout=6):
    end = time.monotonic() + timeout
    while not predicate() and time.monotonic() < end:
        QTest.qWait(10)
    assert predicate(), "worker did not cooperatively finish"


@pytest.fixture
def window(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    monkeypatch.setattr("requests.sessions.Session.request",
                        lambda *_a, **_k: pytest.fail("external request forbidden"))
    settings = Settings(tmp_path / "settings.json")
    settings.set("auto_check_updates", False)
    result = ui.MainWindow(settings)
    yield result
    for thread, worker in list(result._jobs.items()):
        if thread.isRunning() and hasattr(worker, "cancel"):
            worker.cancel()
    wait_until(lambda: not any(t.isRunning() for t in result._jobs))
    result.close()
    app.processEvents()


def holding_worker(entered, release, *, early_terminal=False):
    class HoldingWorker(QObject):
        finished = Signal(str)
        failed = Signal(str)
        log = Signal(str)

        def __init__(self, *_args, **_kwargs):
            super().__init__()

        def cancel(self):
            release.set()

        def run(self):
            entered.set()
            if early_terminal:
                self.failed.emit("登录已取消")
            stopped = release.wait(6)
            if not early_terminal:
                self.failed.emit("登录已取消" if stopped else "synthetic timeout")

    return HoldingWorker


@pytest.mark.parametrize("entry", [
    "_login", "_check_login", "_start_upload", "_start_tuf", "_sync_review",
    "_open_tuf_submission_list", "_reload_tuf_submission_list", "_start_tuf_submission_list",
    "_clear_login_data", "_login_adofaitools",
])
def test_tools_profile_lease_blocks_every_browser_and_clear_entry(window, monkeypatch, entry):
    entered, release = threading.Event(), threading.Event()
    monkeypatch.setattr(ui, "AdofaiToolsLoginWorker", holding_worker(entered, release))
    window._login_adofaitools()
    wait_until(entered.is_set)
    thread = window._profile_thread
    calls = []
    monkeypatch.setattr(window, "_start_worker", lambda *_a, **_k: calls.append("dispatch"))
    monkeypatch.setattr("shutil.rmtree", lambda *_a, **_k: calls.append("delete"))
    monkeypatch.setattr(QMessageBox, "question", lambda *_a, **_k: QMessageBox.StandardButton.Yes)
    try:
        getattr(window, entry)()
        assert calls == []
        assert window._profile_thread is thread and window._busy
    finally:
        release.set()
        wait_until(lambda: not window._busy)


@pytest.mark.parametrize("first", ["_login", "_check_login"])
def test_other_browser_lease_blocks_tools_in_reverse_direction(window, monkeypatch, first):
    entered, release = threading.Event(), threading.Event()
    monkeypatch.setattr(ui, "LoginWorker", holding_worker(entered, release))
    monkeypatch.setattr(ui, "SessionCheckWorker", holding_worker(entered, release))
    monkeypatch.setattr(window, "_on_login_failed", lambda *_a: None)
    monkeypatch.setattr(window, "_on_session_failed", lambda *_a: None)
    getattr(window, first)()
    wait_until(entered.is_set)
    started = []
    monkeypatch.setattr(window, "_start_worker", lambda *_a, **_k: started.append(True))
    try:
        window._login_adofaitools()
        assert not started
    finally:
        release.set()
        wait_until(lambda: not window._busy)


def test_terminal_signal_and_duplicate_cleanup_cannot_release_running_owner(window, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    monkeypatch.setattr(ui, "AdofaiToolsLoginWorker", holding_worker(entered, release, early_terminal=True))
    window._login_adofaitools()
    wait_until(entered.is_set)
    thread, owner = window._profile_thread, window._tools_login_worker
    try:
        QTest.qWait(40)
        window._on_browser_job_finished()
        window._on_tools_login_finished()
        assert thread.isRunning() and window._busy
        assert window._profile_thread is thread and window._tools_login_worker is owner
    finally:
        release.set()
        wait_until(lambda: not window._busy)
    assert window._profile_thread is None and window._tools_login_worker is None
    window._on_tools_login_finished()
    window._on_browser_job_finished()
    assert not window._busy and window.check_button.isEnabled()


def test_profile_start_failure_releases_lease_and_allows_next_attempt(window, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    release.set()
    monkeypatch.setattr(ui, "AdofaiToolsLoginWorker", holding_worker(entered, release))
    with monkeypatch.context() as patch:
        patch.setattr(QThread, "start", lambda *_a: (_ for _ in ()).throw(RuntimeError("synthetic start failure")))
        window._login_adofaitools()
    assert not window._busy and window._profile_thread is None
    assert window._tools_login_worker is None
    window._login_adofaitools()
    wait_until(entered.is_set)
    wait_until(lambda: not window._busy)


def test_upload_manual_settlement_releases_stopped_profile_owner_once(window, monkeypatch):
    thread = SimpleNamespace(isRunning=lambda: False)
    worker = SimpleNamespace(outcome={"kind": "finished", "data": {"bvid": "synthetic"}})
    calls = []
    window._busy = True
    window._profile_thread = thread
    window._active_browser_worker = worker
    window._active_upload_worker = worker
    window._active_upload_thread = thread
    monkeypatch.setattr(window, "_on_upload_finished", calls.append)
    try:
        window._collect_completed_upload()
        window._settle_upload_job(worker)
        assert calls == [{"bvid": "synthetic"}]
        assert window._profile_thread is None and not window._busy
        assert window._active_upload_worker is None and window._active_browser_worker is None
    finally:
        window._profile_thread = None
        window._busy = False
        window._active_upload_thread = None
        window._active_upload_worker = None
        window._active_browser_worker = None


@pytest.mark.parametrize("kind", [workers.LoginWorker, workers.SessionCheckWorker, workers.AdofaiToolsLoginWorker])
def test_cancel_during_launch_closes_context_before_playwright_exit(tmp_path, monkeypatch, kind):
    events = []
    worker = kind(Settings(tmp_path / "settings.json"))

    class Playwright:
        def __enter__(self):
            events.append("enter")
            return self

        def __exit__(self, *_args):
            events.append("exit")

    def launch(*_a, **_k):
        worker.cancel()
        return SimpleNamespace(close=lambda: events.append("close"))

    monkeypatch.setattr("playwright.sync_api.sync_playwright", Playwright)
    monkeypatch.setattr(workers, "launch_context", launch)
    finished, failed = [], []
    worker.finished.connect(finished.append)
    worker.failed.connect(failed.append)
    worker.run()
    assert events == ["enter", "close", "exit"]
    assert not finished and failed == ["登录已取消"]


@pytest.mark.parametrize("kind", [workers.LoginWorker, workers.SessionCheckWorker, workers.AdofaiToolsLoginWorker])
def test_success_terminal_commit_is_once_and_late_cancel_cannot_rewrite(tmp_path, kind):
    worker = kind(Settings(tmp_path / "settings.json"))
    finished, failed = [], []
    worker.finished.connect(finished.append)
    worker.failed.connect(failed.append)
    payload = "synthetic token" if kind is workers.AdofaiToolsLoginWorker else {"bili": True, "tuf": True}
    worker._finish_login(payload)
    worker.cancel()
    worker._finish_login(error="duplicate failure")
    worker._finish_login(payload)
    assert finished == [payload] and not failed
    assert not worker._cancelled.is_set()


def test_browser_fallback_does_not_launch_another_candidate_after_cancel(tmp_path):
    event = threading.Event()
    launches = []

    def launch(**kwargs):
        launches.append(kwargs)
        event.set()
        raise RuntimeError("synthetic failed browser candidate")

    pw = SimpleNamespace(chromium=SimpleNamespace(launch_persistent_context=launch))
    settings = Settings(tmp_path / "settings.json")
    settings.set("browser_profile_dir", str(tmp_path / "browser"))
    with pytest.raises(RuntimeError, match="登录已取消"):
        browser.launch_context(pw, settings, cancel_event=event)
    assert len(launches) == 1


def test_session_retry_wait_is_interruptible_without_another_request(monkeypatch):
    class WaitEvent(threading.Event):
        def __init__(self):
            super().__init__()
            self.waiting = threading.Event()

        def wait(self, timeout=None):
            self.waiting.set()
            return super().wait(timeout)

    event = WaitEvent()
    client = tuf_submitter.TufClient(cancel_event=event)
    attempts, errors = [], []
    monkeypatch.setattr(client, "_get", lambda _url: (
        attempts.append(True) or SimpleNamespace(status_code=503)))

    def run():
        try:
            client.refresh_session(retry_delay=10)
        except Exception as exc:
            errors.append(str(exc))
        finally:
            client.session.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        assert event.waiting.wait(2)
        event.set()
        thread.join(0.5)
        assert not thread.is_alive()
        assert attempts == [True] and errors == ["登录已取消"]
    finally:
        event.set()
        thread.join(3)


def test_tools_cancel_while_pumping_events_does_not_start_followup_fetch(tmp_path, monkeypatch):
    worker = workers.AdofaiToolsLoginWorker(Settings(tmp_path / "settings.json"))
    fetches, failures = [], []
    page = SimpleNamespace(
        on=lambda *_a: None, goto=lambda *_a, **_k: None,
        wait_for_timeout=lambda _ms: worker.cancel(),
        evaluate=lambda script: fetches.append(script),
    )
    context = SimpleNamespace(pages=[page], on=lambda *_a: None, close=lambda: None)

    class Playwright:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

    monkeypatch.setattr("playwright.sync_api.sync_playwright", Playwright)
    monkeypatch.setattr(workers, "launch_context", lambda *_a, **_k: context)
    worker.failed.connect(failures.append)
    worker.run()
    assert failures == ["登录已取消"] and not fetches


@pytest.mark.parametrize("outcome", ["success", "failure", "cancel"])
def test_chart_download_always_closes_lookup(tmp_path, monkeypatch, outcome):
    closed = []
    worker = workers.ChartDownloadWorker(
        workers.LevelInfo(tuf_id=12, song="Synthetic", dl_link="https://synthetic.invalid/chart"),
        str(tmp_path), "{song}",
    )

    def download(*_a, **_k):
        if outcome == "failure":
            raise RuntimeError("synthetic transport failure")
        if outcome == "cancel":
            worker.cancel()
            raise RuntimeError("transport failed after cancellation")
        return tmp_path / "synthetic.adofai"

    monkeypatch.setattr(workers, "LevelLookup", lambda **_k: SimpleNamespace(
        download_level=download, close=lambda: closed.append(threading.get_ident())))
    finished, failed, cancelled = [], [], []
    worker.finished.connect(finished.append)
    worker.failed.connect(failed.append)
    worker.cancelled.connect(cancelled.append)
    worker.run()
    assert closed == [threading.get_ident()]
    assert (len(finished), len(failed), len(cancelled)) == {
        "success": (1, 0, 0), "failure": (0, 1, 0), "cancel": (0, 0, 1),
    }[outcome]


@pytest.mark.parametrize("cancel", [False, True])
def test_chart_metadata_refresh_shares_cancel_event_and_closes_lookup(tmp_path, monkeypatch, cancel):
    calls, closed, completed, cancelled = [], [], [], []
    worker = workers.ChartDownloadWorker(workers.LevelInfo(tuf_id=13, song="Old"), str(tmp_path), "{song}")

    def get(level_id, *, cancel_event):
        assert level_id == 13 and cancel_event is worker._cancel_event
        calls.append("metadata")
        if cancel:
            cancel_event.set()
            raise workers.LookupCancelled("搜索已停止")
        return workers.LevelInfo(tuf_id=13, song="Refreshed", dl_link="https://synthetic.invalid/chart")

    def download(*_a, **kwargs):
        calls.append("download")
        assert kwargs["level"].song == "Refreshed"
        return tmp_path / "synthetic.adofai"

    monkeypatch.setattr(workers, "LevelLookup", lambda **_k: SimpleNamespace(
        get=get, download_level=download, close=lambda: closed.append(True)))
    worker.finished.connect(completed.append)
    worker.cancelled.connect(cancelled.append)
    worker.run()
    assert closed == [True]
    assert calls == (["metadata"] if cancel else ["metadata", "download"])
    assert bool(cancelled) is cancel and bool(completed) is not cancel


def test_scan_worker_preserves_per_directory_diagnostics(tmp_path, monkeypatch):
    class ScanResult(list):
        scan_errors = ["Synthetic unreadable directory"]

    result = ScanResult()
    saved, payloads = [], []
    constructor_calls, scan_calls = [], []

    def scan(_directory, **kwargs):
        scan_calls.append(kwargs)
        return result

    def database(_path, **kwargs):
        constructor_calls.append(kwargs)
        return SimpleNamespace(scan=scan, save=lambda: saved.append(True))

    monkeypatch.setattr(workers, "LevelLibraryDB", database)
    worker = workers.LevelScanWorker(str(tmp_path / "library.json"), str(tmp_path))
    worker.finished.connect(payloads.append)
    worker.run()
    assert saved == [True]
    assert payloads[0]["scan_errors"] == result.scan_errors
    assert payloads[0]["scan_errors"] is not result.scan_errors
    assert len(constructor_calls) == len(scan_calls) == 1
    assert constructor_calls[0]["save_migration"] is False
    assert constructor_calls[0]["cancel_event"] is worker._cancel_event
    assert scan_calls[0]["cancel_event"] is worker._cancel_event


@pytest.mark.parametrize("kind", [workers.LoginWorker, workers.AdofaiToolsLoginWorker])
@pytest.mark.parametrize("stall", ["headers", "body"])
def test_real_local_navigation_cancels_before_server_release(tmp_path, monkeypatch, request, kind, stall):
    """No stub goto: real Chrome/profile, stalled loopback response, owner-thread close."""
    entered, release = threading.Event(), threading.Event()
    requests, cancelled_at, closes, terminals, errors, times = [], [], [], [], [], []
    playwright_managers = []
    owner = threading.get_ident()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_a):
            pass

        def do_GET(self):
            requests.append(self.path)
            if self.path == "/first":
                if stall == "body":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.end_headers()
                    self.wfile.write(b"<html><body>Synthetic stalled page")
                    self.wfile.flush()
                entered.set()
                release.wait(10)
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"<html>synthetic second page</html>")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    serving = threading.Thread(target=server.serve_forever, daemon=True)
    serving.start()
    base = f"http://127.0.0.1:{server.server_port}"
    settings = Settings(tmp_path / "settings.json")
    settings.set("browser_profile_dir", str(tmp_path / "browser"))
    worker = kind(settings)
    worker.finished.connect(lambda _data: terminals.append("success"))
    worker.failed.connect(lambda message: (terminals.append(message), times.append(("terminal", time.monotonic()))))
    original_launch = browser.launch_context

    def launch(pw, settings, **_kwargs):
        context = original_launch(pw, settings, headless=True)
        context.route("**/*", lambda route: route.continue_()
                      if route.request.url.startswith(base + "/") else route.abort())
        close = context.close

        def owner_close():
            closes.append(threading.get_ident())
            times.append(("close-start", time.monotonic()))
            try:
                return close()
            finally:
                times.append(("close-end", time.monotonic()))

        context.close = owner_close
        return context

    monkeypatch.setattr(workers, "launch_context", launch)
    monkeypatch.setattr(workers, "BILI_HOME_URL", base + "/first")
    monkeypatch.setattr(workers, "TUF_LOGIN_URL", base + "/second")
    monkeypatch.setattr(workers, "ADOFAI_TOOLS_MODS_URL", base + "/first")
    from playwright.sync_api import sync_playwright
    original_playwright = sync_playwright

    def recorded_playwright():
        manager = original_playwright()
        playwright_managers.append(manager)
        return manager

    monkeypatch.setattr("playwright.sync_api.sync_playwright", recorded_playwright)
    original_navigate = workers._login_navigate

    def navigate(*args, **kwargs):
        try:
            return original_navigate(*args, **kwargs)
        finally:
            times.append(("navigation-end", time.monotonic()))

    monkeypatch.setattr(workers, "_login_navigate", navigate)

    def cancel():
        # Windows CI 冷启动 Chrome 可能超过八秒；进入回环导航后仍严格验证取消。
        if not entered.wait(30):
            errors.append("browser never reached loopback server")
            worker.cancel()
            release.set()
            return
        cancelled_at.append(time.monotonic())
        worker.cancel()

    controller = threading.Thread(target=cancel, daemon=True)
    controller.start()
    try:
        worker.run()
        stopped = time.monotonic()
        assert not errors
        assert not release.is_set(), "navigation cancellation waited for server EOF"
        assert terminals == ["登录已取消"]
        assert requests.count("/first") == 1 and "/second" not in requests
        navigation_seconds = next(at for stage, at in times if stage == "navigation-end") - cancelled_at[0]
        total_seconds = stopped - cancelled_at[0]
        request.node.user_properties.extend([
            ("navigation_cancel_seconds", navigation_seconds),
            ("cancel_through_cleanup_seconds", total_seconds),
        ])
        assert navigation_seconds < 1.5, times
        # Chrome shutdown and Playwright driver exit are measured separately:
        # a cold Windows shutdown can take longer than the initial 3s probe.
        assert total_seconds < 15.0, times
        assert closes == [owner]
        assert playwright_managers and all(
            manager._client._transport._proc.returncode is not None
            for manager in playwright_managers
        )
        # The same new temporary profile can be reopened after cancellation.
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            check = original_launch(pw, settings, headless=True)
            check.close()
    finally:
        release.set()
        controller.join(10)
        server.shutdown()
        server.server_close()
        serving.join(2)


@pytest.mark.parametrize("kind,status", [(workers.SessionCheckWorker, 503), (workers.LoginWorker, 200)])
def test_real_local_session_response_cancel_stops_retries_and_success(tmp_path, monkeypatch, kind, status):
    requests = []
    terminals = []
    worker = kind(Settings(tmp_path / "settings.json"))
    worker.settings.set("browser_profile_dir", str(tmp_path / "browser"))

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_a):
            pass

        def do_GET(self):
            requests.append(self.path)
            if self.path == "/v2/auth/session":
                worker.cancel()
                body = b'{"user":{"username":"Synthetic"}}'
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
            else:
                body = b"<html><body>Synthetic local page</body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    serving = threading.Thread(target=server.serve_forever, daemon=True)
    serving.start()
    base = f"http://127.0.0.1:{server.server_port}"
    original_launch = browser.launch_context

    def launch(pw, settings, **_kwargs):
        context = original_launch(pw, settings, headless=True)
        context.route("**/*", lambda route: route.continue_()
                      if route.request.url.startswith(base + "/") else route.abort())
        return context

    monkeypatch.setattr(workers, "launch_context", launch)
    monkeypatch.setattr(workers, "has_bili_login", lambda _context: True)
    monkeypatch.setattr(workers, "BILI_HOME_URL", base + "/first")
    monkeypatch.setattr(workers, "TUF_LOGIN_URL", base + "/second")
    monkeypatch.setattr(tuf_submitter, "BASE_URL", base)
    worker.finished.connect(lambda _payload: terminals.append("success"))
    worker.failed.connect(terminals.append)
    try:
        worker.run()
        assert requests.count("/v2/auth/session") == 1
        assert terminals == ["登录已取消"]
    finally:
        server.shutdown()
        server.server_close()
        serving.join(2)
