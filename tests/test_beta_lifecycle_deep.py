"""Beta lifecycle probes: synthetic browser/session only, no live authentication.

Known-defect tests keep the correct expected behavior and intentionally fail
until production code is fixed. Run separately from the existing baseline.
"""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, QThread, Signal
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from adofai_publisher import workers
from adofai_publisher.config import Settings
from adofai_publisher.ui.main_window import MainWindow
from adofai_publisher.ui import main_window as main_window_module


class SyntheticContext:
    def __init__(self):
        self.closed = False
        self.owner = None
        self.visits = []
        self.events = []
        self.request = object()
        self.on_goto = lambda _index: None
        self.page = SimpleNamespace(goto=self.goto, on=lambda *_args: None)

    @property
    def pages(self):
        return [] if self.closed else [self.page]

    def goto(self, *_args, **_kwargs):
        self.visits.append(threading.get_ident())
        self.on_goto(len(self.visits))

    def new_page(self):
        return self.page

    def on(self, *_args):
        pass

    def close(self):
        assert threading.get_ident() == self.owner, "cross-thread browser close"
        self.events.append("context.close")
        self.closed = True


@pytest.fixture
def synthetic_browser(monkeypatch, tmp_path):
    context = SyntheticContext()
    launches = []

    class SyntheticPlaywright:
        def __enter__(self):
            context.owner = threading.get_ident()
            context.events.append("playwright.enter")
            return self

        def __exit__(self, *_args):
            assert threading.get_ident() == context.owner
            context.events.append("playwright.exit")

    def launch(*_args, **_kwargs):
        launches.append(threading.get_ident())
        return context

    monkeypatch.setattr("playwright.sync_api.sync_playwright", SyntheticPlaywright)
    monkeypatch.setattr(workers, "launch_context", launch)
    monkeypatch.setattr(workers, "has_bili_login", lambda _ctx: True)
    monkeypatch.setattr(workers, "TufClient", lambda **_kwargs: SimpleNamespace(
        refresh_session=lambda: {"user": {"username": "Synthetic"}}
    ))
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path / "isolated-home"))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    # Fail closed if a future implementation accidentally escapes the doubles.
    monkeypatch.setattr("requests.sessions.Session.request", lambda *_a, **_k: pytest.fail("live network forbidden"))
    return context, launches


def collect(worker):
    finished, failed = [], []
    worker.finished.connect(finished.append)
    worker.failed.connect(failed.append)
    return finished, failed


def wait_until(predicate, timeout=6):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(10)
    assert predicate(), "cooperative worker did not finish in time"


@pytest.mark.parametrize("worker_type", [workers.LoginWorker, workers.SessionCheckWorker])
def test_login_and_session_success_single_terminal_same_thread_cleanup(synthetic_browser, tmp_path, worker_type):
    context, launches = synthetic_browser
    worker = worker_type(Settings(tmp_path / "settings.json"))
    finished, failed = collect(worker)
    worker.run()
    assert len(finished) == 1 and not failed
    assert launches == [threading.get_ident()]
    assert context.closed
    assert context.events.count("context.close") == 1


@pytest.mark.parametrize("worker_type", [workers.LoginWorker, workers.SessionCheckWorker])
def test_login_and_session_failure_single_terminal_and_cleanup(synthetic_browser, tmp_path, monkeypatch, worker_type):
    context, _ = synthetic_browser
    worker = worker_type(Settings(tmp_path / "settings.json"))
    finished, failed = collect(worker)

    def fail(_context):
        raise RuntimeError("synthetic cookie transport failure")

    monkeypatch.setattr(workers, "has_bili_login", fail)
    worker.run()
    assert not finished and len(failed) == 1
    assert context.closed


@pytest.mark.parametrize("worker_type", [workers.LoginWorker, workers.SessionCheckWorker, workers.AdofaiToolsLoginWorker])
def test_precancelled_browser_job_does_not_launch(synthetic_browser, tmp_path, worker_type):
    _context, launches = synthetic_browser
    worker = worker_type(Settings(tmp_path / "settings.json"))
    finished, failed = collect(worker)
    worker.cancel()
    worker.run()
    assert not launches, "cancelled before start still creates browser/profile and navigates"
    assert not finished and failed == ["登录已取消"]


def test_login_cancel_during_first_navigation_does_not_start_second(synthetic_browser, tmp_path):
    context, _ = synthetic_browser
    worker = workers.LoginWorker(Settings(tmp_path / "settings.json"))
    finished, failed = collect(worker)
    context.on_goto = lambda index: worker.cancel() if index == 1 else None
    worker.run()
    assert len(context.visits) == 1, "cancelled first navigation still starts second 60s navigation"
    assert not finished and failed == ["登录已取消"]


def test_login_cancel_during_successful_session_poll_cannot_report_success(synthetic_browser, tmp_path, monkeypatch):
    worker = workers.LoginWorker(Settings(tmp_path / "settings.json"))
    finished, failed = collect(worker)

    def refresh():
        worker.cancel()
        return {"user": {"username": "Synthetic"}}

    monkeypatch.setattr(workers, "TufClient", lambda **_kwargs: SimpleNamespace(refresh_session=refresh))
    worker.run()
    assert not finished, "cancel delivered before success still publishes successful login"
    assert failed == ["登录已取消"]


def test_session_cancel_during_cookie_check_does_not_start_network(synthetic_browser, tmp_path, monkeypatch):
    worker = workers.SessionCheckWorker(Settings(tmp_path / "settings.json"))
    calls = []
    finished, failed = collect(worker)

    def cookies(_context):
        worker.cancel()
        return True

    def refresh():
        calls.append("refresh")
        return {"user": {"username": "Synthetic"}}

    monkeypatch.setattr(workers, "has_bili_login", cookies)
    monkeypatch.setattr(workers, "TufClient", lambda **_kwargs: SimpleNamespace(refresh_session=refresh))
    worker.run()
    assert not calls, "cancelled session worker starts another remote operation"
    assert not finished and failed == ["登录已取消"]


def test_session_cancel_during_successful_refresh_cannot_report_success(synthetic_browser, tmp_path, monkeypatch):
    worker = workers.SessionCheckWorker(Settings(tmp_path / "settings.json"))
    finished, failed = collect(worker)

    def refresh():
        worker.cancel()
        return {"user": {"username": "Synthetic"}}

    monkeypatch.setattr(workers, "TufClient", lambda **_kwargs: SimpleNamespace(refresh_session=refresh))
    worker.run()
    assert not finished, "cancelled session check still publishes account state"
    assert failed == ["登录已取消"]


def test_session_cancel_stops_retryable_refresh_before_next_attempt(synthetic_browser, tmp_path, monkeypatch):
    from adofai_publisher.tuf_submitter import TufClient

    context, _ = synthetic_browser
    worker = workers.SessionCheckWorker(Settings(tmp_path / "settings.json"))
    client = TufClient(timeout=12, request_context=context.request)
    attempts = []

    def get(_url):
        attempts.append(worker._cancelled.is_set())
        worker.cancel()
        return SimpleNamespace(status_code=503)

    monkeypatch.setattr(client, "_get", get)
    monkeypatch.setattr(workers, "TufClient", lambda **_kwargs: client)
    worker.run()
    assert attempts == [False], "503 retry loop dispatches more requests after cancellation"


def test_real_qthread_cancel_preserves_owner_and_recovers_login_button(synthetic_browser, tmp_path, monkeypatch):
    context, _ = synthetic_browser
    app = QApplication.instance() or QApplication([])
    settings = Settings(tmp_path / "settings.json")
    settings.set("auto_check_updates", False)
    window = MainWindow(settings)
    entered = threading.Event()
    released = threading.Event()
    calls = []

    def goto(index):
        if index == 1:
            entered.set()
            assert released.wait(5), "synthetic navigation not released"

    context.on_goto = goto
    original = window._on_login_failed

    def failed(message):
        calls.append((message, QThread.currentThread() is app.thread()))
        original(message)

    monkeypatch.setattr(window, "_on_login_failed", failed)
    window._login()
    thread = next(iter(window._jobs))
    try:
        wait_until(entered.is_set)
        assert thread.isRunning() and window._busy
        window._cancel_login()
        assert window.check_button.text() == "正在取消…"
        assert not window.check_button.isEnabled()
    finally:
        released.set()
        wait_until(lambda: not thread.isRunning())
        wait_until(lambda: not window._busy)
    assert calls == [("登录已取消", True)]
    assert context.owner != threading.get_ident()
    assert context.closed
    assert window.check_button.isEnabled()
    assert window.check_button.text() == "检查登录"
    window.close()
    app.processEvents()


@pytest.mark.parametrize("operation", ["dual_login", "clear_profile"])
def test_tools_login_holds_shared_profile_exclusive_lease(synthetic_browser, tmp_path, monkeypatch, operation):
    """A running Tools login must block concurrent use/removal of its profile."""
    app = QApplication.instance() or QApplication([])
    settings = Settings(tmp_path / "settings.json")
    settings.set("auto_check_updates", False)
    profile = tmp_path / "isolated-home" / "browser_profile"
    profile.mkdir(parents=True)
    (profile / "synthetic-marker.txt").write_text("synthetic", encoding="utf-8")
    settings.set("browser_profile_dir", str(profile))
    entered, release = threading.Event(), threading.Event()

    class WaitingToolsWorker(QObject):
        log = Signal(str)
        finished = Signal(str)
        failed = Signal(str)

        def __init__(self, _settings):
            super().__init__()

        def cancel(self):
            release.set()

        def run(self):
            entered.set()
            released = release.wait(5)
            # Always emit a terminal signal, even on a slow test host, so the
            # test double cannot leave the real QThread event loop running.
            self.failed.emit("登录已取消" if released else "synthetic Tools worker timed out")

    monkeypatch.setattr(main_window_module, "AdofaiToolsLoginWorker", WaitingToolsWorker)
    window = MainWindow(settings)
    dispatches, deletions = [], []
    original_start = window._start_worker

    def start(worker, *args, **kwargs):
        dispatches.append(type(worker).__name__)
        return original_start(worker, *args, **kwargs)

    monkeypatch.setattr(window, "_start_worker", start)
    window._login_adofaitools()
    wait_until(entered.is_set)
    # Only intercept deletion after construction: no real profile is removed.
    monkeypatch.setattr("shutil.rmtree", lambda path, **_kwargs: deletions.append(path))
    monkeypatch.setattr(QMessageBox, "question", lambda *_a, **_k: QMessageBox.StandardButton.Yes)
    try:
        if operation == "dual_login":
            window._login()
            assert dispatches == ["WaitingToolsWorker"], "same profile dispatched to two active browser jobs"
        else:
            window._clear_login_data()
            assert not deletions, "profile deletion attempted while Tools worker still owns it"
    finally:
        release.set()
        wait_until(lambda: not any(thread.isRunning() for thread in window._jobs))
        app.processEvents()
        window.close()
        app.processEvents()
