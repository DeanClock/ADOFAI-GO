import os
import subprocess
import sys
import threading
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("ADOFAI_NO_AUTOLOGIN", "1")

import pytest
from playwright._impl._errors import TargetClosedError
from PySide6.QtCore import QThread
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QApplication, QMessageBox

from adofai_publisher.config import Settings
from adofai_publisher.ui.main_window import MainWindow
from adofai_publisher.workers import BiliUploadWorker


class LoginPage:
    def __init__(self, context):
        self.context = context
        self.url = "https://passport.example.invalid/"
        self.polls = []
        self.on_poll = lambda: None

    def goto(self, *_args, **_kwargs):
        pass

    def is_closed(self):
        return self.context.closed

    def wait_for_timeout(self, milliseconds):
        if milliseconds <= 500:
            self.polls.append(milliseconds)
            self.on_poll()
            if self.context.closed:
                raise TargetClosedError()


class LoginContext:
    def __init__(self, events):
        self.closed = False
        self.events = events
        self.page = LoginPage(self)
        self.cookie_items = []
        self.cookie_error = None
        self.close_error = None
        self.owner = None

    @property
    def pages(self):
        return [] if self.closed else [self.page]

    def cookies(self, _url):
        if self.cookie_error:
            raise self.cookie_error
        return self.cookie_items

    def close(self):
        assert self.owner == threading.get_ident()
        self.events.append("context.close")
        self.closed = True
        if self.close_error:
            raise self.close_error


def make_worker(tmp_path):
    return BiliUploadWorker(
        Settings(tmp_path / "settings.json"), "synthetic.mp4", "", "合成标题",
        "合成简介", [], "单机游戏", "内容无需标注",
    )


def fake_browser(monkeypatch, context, exit_error=None):
    class Playwright:
        def __enter__(self):
            context.owner = threading.get_ident()
            return self

        def __exit__(self, *_args):
            assert context.owner == threading.get_ident()
            context.events.append("playwright.exit")
            if exit_error:
                raise exit_error

    monkeypatch.setattr("playwright.sync_api.sync_playwright", Playwright)
    monkeypatch.setattr("adofai_publisher.workers.launch_context", lambda *_args, **_kwargs: context)


@pytest.mark.parametrize("mode", ["closed", "cancelled", "cookies-closed"])
def test_login_cancellation_pumps_and_cleans_before_terminal(tmp_path, monkeypatch, mode):
    events = []
    context = LoginContext(events)
    worker = make_worker(tmp_path)
    fake_browser(monkeypatch, context)
    if mode == "closed":
        context.page.on_poll = lambda: setattr(context, "closed", True)
    elif mode == "cancelled":
        context.page.on_poll = worker.cancel
    else:
        context.cookie_error = TargetClosedError()
    worker.cancelled.connect(lambda _message: events.append("cancelled"))
    worker.failed.connect(lambda _message: events.append("failed"))
    worker.run()
    worker.run()
    assert events == ["context.close", "playwright.exit", "cancelled"]
    assert worker.outcome["kind"] == "cancelled"
    if mode != "cookies-closed":
        assert context.page.polls == [250]


def test_login_strict_cookie_failure_is_not_logged_out(tmp_path, monkeypatch):
    context = LoginContext([])
    context.cookie_error = RuntimeError("synthetic protocol failure")
    worker = make_worker(tmp_path)
    fake_browser(monkeypatch, context)
    worker.run()
    assert worker.outcome["kind"] == "failed"
    assert "synthetic protocol failure" in worker.outcome["message"]
    assert context.page.polls == []


def test_login_cancel_wins_cookie_success_and_closed(tmp_path):
    context = LoginContext([])
    worker = make_worker(tmp_path)
    context.closed = True
    context.cookie_items = [{"name": "SESSDATA"}]
    worker.cancel()
    assert worker._wait_for_bili_login(context, context.page) == "cancelled"


def test_login_monotonic_deadline(tmp_path, monkeypatch):
    worker = make_worker(tmp_path)
    context = LoginContext([])
    readings = iter([0, 0, 0.1, 600])
    monkeypatch.setattr("adofai_publisher.workers.time.monotonic", lambda: next(readings))
    assert worker._wait_for_bili_login(context, context.page) == "timeout"
    assert context.page.polls == [250]


@pytest.mark.parametrize("failure", ["close", "exit", "lookup"])
def test_submitted_survives_later_cancel_and_cleanup_failure(tmp_path, monkeypatch, failure):
    events = []
    context = LoginContext(events)
    worker = make_worker(tmp_path)
    fake_browser(monkeypatch, context, RuntimeError("exit failure") if failure == "exit" else None)
    if failure == "close":
        context.close_error = RuntimeError("close failure")

    def submit():
        try:
            with worker._browser_context():
                worker._record_submitted({"bvid": "", "submitted": True})
                worker.cancel()
                if failure == "lookup":
                    raise RuntimeError("lookup failure")
        except RuntimeError as error:
            worker._record_failed(str(error))

    monkeypatch.setattr(worker, "_run_upload", submit)
    worker.finished.connect(lambda _data: events.append("finished"))
    worker.failed.connect(lambda _message: events.append("failed"))
    worker.cancelled.connect(lambda _message: events.append("cancelled"))
    worker.run()
    assert events == ["context.close", "playwright.exit", "finished"]
    assert worker.outcome["data"] == {"bvid": "", "submitted": True}


@pytest.fixture
def window(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    settings = Settings(tmp_path / "ui-settings.json")
    settings.set("auto_check_updates", False)
    result = MainWindow(settings)
    yield result
    for thread, worker in result._jobs.items():
        if hasattr(worker, "cancel"):
            worker.cancel()
        thread.quit()
        thread.wait(3000)
    app.processEvents()


def test_login_ui_exposes_only_cancel(window):
    window._on_upload_needs_login("合成登录等待")
    panel = window.publish_panel
    assert not panel.manual_box.isHidden()
    assert panel.manual_done_button.isHidden()
    assert panel.manual_cancel_button.isEnabled()
    panel.set_manual_pending("手动确认")
    assert not panel.manual_done_button.isHidden()


def test_collect_settles_once_and_stale_callback_preserves_new_job(window, tmp_path):
    worker = make_worker(tmp_path)
    worker.outcome = {"kind": "finished", "data": {"bvid": "", "submitted": True}}
    thread = QThread(window)
    window._active_upload_worker = worker
    window._active_upload_thread = thread
    window._active_browser_worker = worker
    window._busy = True
    window.draft.title = "合成稿件"
    window._collect_completed_upload()
    assert len(window.db.all()) == 1
    assert window.db.all()[0]["status"] == "bili_uploaded"
    assert not window._busy
    replacement = make_worker(tmp_path)
    window._active_upload_worker = replacement
    window._active_browser_worker = replacement
    window._busy = True
    window._settle_upload_job(worker)
    assert window._active_browser_worker is replacement
    assert window._busy
    assert len(window.db.all()) == 1
    window._active_upload_worker = None
    window._busy = False


def test_real_qthread_keeps_busy_until_cleanup_finishes(window, tmp_path, monkeypatch):
    context = LoginContext([])
    worker = make_worker(tmp_path)
    fake_browser(monkeypatch, context)
    entered = threading.Event()
    release = threading.Event()
    original_close = context.close

    def close():
        entered.set()
        assert release.wait(3)
        original_close()

    context.close = close
    context.page.on_poll = worker.cancel
    window._active_upload_worker = worker
    window._active_browser_worker = worker
    window._busy = True
    window.publish_panel.set_busy(True, "上传 B 站")
    thread = window._start_worker(worker, on_thread_finished=lambda: window._settle_upload_job(worker))
    window._active_upload_thread = thread
    spy = QSignalSpy(thread.finished)
    try:
        assert entered.wait(2)
        window._collect_completed_upload()
        assert window._busy
        assert not window.publish_panel.upload_button.isEnabled()
        assert worker.outcome is None
    finally:
        release.set()
    # 与线程回归保持一致，处理排队的 quit 并让 Python worker 完成清理。
    # finished 可能已发出，不能只等下一次信号。
    deadline = time.monotonic() + 3
    while not spy.count() and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.001)
    assert spy.count() == 1
    assert thread.wait(max(0, int((deadline - time.monotonic()) * 1000)))
    assert context.closed
    window._collect_completed_upload()
    assert not thread.isRunning()
    assert not window._busy
    assert window.publish_panel.upload_button.isEnabled()


def test_close_wait_collects_success_without_queued_ui_callback(window, tmp_path, monkeypatch):
    worker = make_worker(tmp_path)
    window.draft.title = "合成关闭竞争"

    class FinishingThread:
        running = True

        def isRunning(self):
            return self.running

        def quit(self):
            pass

        def wait(self, _timeout):
            worker.outcome = {"kind": "finished", "data": {"bvid": "", "submitted": True}}
            self.running = False

    thread = FinishingThread()
    window._jobs[thread] = worker
    window._active_upload_worker = worker
    window._active_upload_thread = thread
    window._active_browser_worker = worker
    window._busy = True
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Yes)
    assert window._prepare_close()
    assert window.db.all()[0]["status"] == "bili_uploaded"
    assert not window._busy
    window._closing = False


def test_synthetic_worker_process_exits(tmp_path):
    script = """
import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
os.environ['ADOFAI_NO_AUTOLOGIN'] = '1'
from PySide6.QtCore import QThread, QTimer
from PySide6.QtWidgets import QApplication
from adofai_publisher.config import Settings
from adofai_publisher.workers import BiliUploadWorker
app = QApplication([])
worker = BiliUploadWorker(Settings(), '', '', 'synthetic', '', [], '', '')
worker._run_upload = lambda: worker._fail_cancelled()
thread = QThread()
worker.moveToThread(thread)
thread.started.connect(worker.run)
worker.cancelled.connect(thread.quit)
thread.finished.connect(app.quit)
QTimer.singleShot(5000, app.quit)
thread.start()
app.exec()
assert thread.wait(1000)
assert worker.outcome['kind'] == 'cancelled'
print('synthetic worker exited')
"""
    environment = dict(os.environ, ADOFAI_TUF_HOME=str(tmp_path), ADOFAI_NO_AUTOLOGIN="1")
    result = subprocess.run(
        [sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[1],
        env=environment, capture_output=True, text=True, timeout=12,
    )
    assert result.returncode == 0, result.stderr
    assert "synthetic worker exited" in result.stdout


def test_local_playwright_worker_process_exits(tmp_path):
    script = """
import os
from pathlib import Path
from playwright.sync_api import Error, sync_playwright
from adofai_publisher.config import Settings
from adofai_publisher import workers
profile = Path(os.environ['ADOFAI_TUF_HOME']) / 'isolated-browser'
selected = None
with sync_playwright() as playwright:
    for candidate in [None, 'chrome', 'msedge']:
        try:
            context = playwright.chromium.launch_persistent_context(
                str(profile), headless=True, chromium_sandbox=True,
                channel=candidate, timeout=10000,
            )
        except Error:
            continue
        context.close()
        selected = candidate or 'bundled'
        break
if selected is None:
    print('no optional browser runtime available')
    raise SystemExit(77)
def launch(playwright, settings, headless=False):
    context = playwright.chromium.launch_persistent_context(
        str(profile), headless=True, chromium_sandbox=True,
        channel=None if selected == 'bundled' else selected, timeout=10000,
    )
    context.route('**/*', lambda route: route.abort())
    return context
workers.launch_context = launch
workers.BILI_UPLOAD_URL = 'data:text/html,<title>Offline login test</title>'
worker = workers.BiliUploadWorker(Settings(), '', '', 'synthetic', '', [], '', '')
worker.needs_login.connect(worker.cancel)
worker.run()
assert worker.outcome['kind'] == 'cancelled', worker.outcome
with sync_playwright() as playwright:
    context = launch(playwright, None)
    context.close()
print('local Playwright worker exited and profile reopened')
"""
    environment = dict(os.environ, ADOFAI_TUF_HOME=str(tmp_path), ADOFAI_NO_AUTOLOGIN="1")
    result = subprocess.run(
        [sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[1],
        env=environment, capture_output=True, text=True, timeout=50,
    )
    if result.returncode == 77:
        pytest.skip("没有可选浏览器运行时；未安装或复用真实浏览器资料")
    assert result.returncode == 0, result.stderr
    assert "local Playwright worker exited and profile reopened" in result.stdout
