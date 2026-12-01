"""更新关闭交接：离线假 worker / 假 helper，不下载或替换程序。"""
import os
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("ADOFAI_NO_AUTOLOGIN", "1")

import pytest
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication, QMessageBox

from adofai_publisher.config import Settings
from adofai_publisher.ui.main_window import MainWindow
from adofai_publisher.workers import UpdateDownloadWorker


@pytest.fixture
def update_window(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    settings = Settings(tmp_path / "settings.json")
    settings.set("auto_check_updates", False)
    window = MainWindow(settings)
    monkeypatch.setattr("adofai_publisher.ui.main_window.install_target", lambda: tmp_path / "target.exe")
    launched = []
    monkeypatch.setattr("adofai_publisher.ui.main_window.launch_install_helper", lambda *args: launched.append(args))
    return app, window, launched


def _payload(tmp_path):
    import hashlib
    path = tmp_path / "verified.exe"
    path.write_bytes(b"offline dummy update -- never executable")
    return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "checksum_verified": True}


def test_worker_publishes_result_before_finished_signal(tmp_path, monkeypatch):
    payload = _payload(tmp_path)
    monkeypatch.setattr("adofai_publisher.workers.download_release_update", lambda *a, **k: payload)
    worker = UpdateDownloadWorker({})
    seen = []
    worker.finished.connect(lambda _: seen.append(getattr(worker, "result", None)))
    worker.run()
    assert seen == [payload]


def test_close_after_thread_stopped_before_ui_delivery_keeps_update(update_window, tmp_path, monkeypatch):
    _, window, launched = update_window
    worker = UpdateDownloadWorker({})
    worker.result = _payload(tmp_path)  # 工作线程已返回，finished 回调尚未由界面处理。
    window._update_download_worker = worker
    monkeypatch.setattr(window, "_confirm_pending_update_close", lambda: "cancel", raising=False)
    event = QCloseEvent()
    window.closeEvent(event)
    assert not event.isAccepted()
    assert window._pending_update == worker.result
    assert not window._closing
    assert launched == []


@pytest.mark.parametrize("stage", ["download", "checksum", "cancelling", "queued-terminal"])
def test_close_waits_for_update_even_without_running_qthread(update_window, stage, monkeypatch):
    _, window, launched = update_window
    window._update_download_worker = UpdateDownloadWorker({})
    prompts = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: prompts.append(a[1]) or QMessageBox.StandardButton.No)
    event = QCloseEvent()
    window.closeEvent(event)
    assert not event.isAccepted(), stage
    assert prompts == ["任务进行中"]
    assert not window._closing
    assert launched == []


def test_cancel_close_does_not_stop_window_services(update_window, monkeypatch):
    _, window, _ = update_window
    window._busy = True
    stopped = []
    monkeypatch.setattr(window._hotkey, "stop", lambda: stopped.append("hotkey"))
    monkeypatch.setattr(window._obs, "close", lambda: stopped.append("obs"))
    event = QCloseEvent()
    window.closeEvent(event)
    assert not event.isAccepted()
    assert stopped == []


@pytest.mark.parametrize("choice", ["cancel", "keep", "install"])
def test_pending_update_needs_explicit_install_choice(update_window, tmp_path, monkeypatch, choice):
    _, window, launched = update_window
    window._on_update_download_finished(_payload(tmp_path))
    monkeypatch.setattr(window, "_confirm_pending_update_close", lambda: choice, raising=False)
    event = QCloseEvent()
    window.closeEvent(event)
    assert event.isAccepted() is (choice != "cancel")
    assert len(launched) == (1 if choice == "install" else 0)
    if choice == "keep":
        restored = MainWindow(Settings(tmp_path / "settings.json"))
        from PySide6.QtTest import QTest
        deadline = time.monotonic() + 4
        while restored._update_verify_worker is not None and time.monotonic() < deadline:
            QTest.qWait(10)
        assert restored._update_verify_worker is None
        assert restored._pending_update == window._pending_update
        assert "已下载" in restored.settings_page.update_status.text()


def test_install_handoff_failure_keeps_window_and_package(update_window, tmp_path, monkeypatch):
    _, window, _ = update_window
    window._on_update_download_finished(_payload(tmp_path))
    monkeypatch.setattr(window, "_confirm_pending_update_close", lambda: "install", raising=False)
    def fail(*args):
        raise OSError("offline helper failure")
    monkeypatch.setattr("adofai_publisher.ui.main_window.launch_install_helper", fail)
    event = QCloseEvent()
    window.closeEvent(event)
    assert not event.isAccepted()
    assert not window._closing
    assert window._pending_update


def test_success_arriving_during_cancel_wait_is_not_discarded(update_window, tmp_path, monkeypatch):
    _, window, launched = update_window
    worker = UpdateDownloadWorker({})
    window._update_download_worker = worker
    class Thread:
        running = True
        def isRunning(self):
            return self.running
        def quit(self):
            pass
        def wait(self, _timeout):
            worker.result = _payload(tmp_path)
            self.running = False
            return True
    thread = Thread()
    window._jobs[thread] = worker
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(window, "_confirm_pending_update_close", lambda: "cancel", raising=False)
    event = QCloseEvent()
    window.closeEvent(event)
    assert not event.isAccepted()
    assert window._pending_update == worker.result
    assert launched == []


def test_update_thread_timeout_does_not_exit_or_clear_live_job(update_window, monkeypatch):
    _, window, _ = update_window
    worker = UpdateDownloadWorker({})
    window._update_download_worker = worker
    class Thread:
        def isRunning(self): return True
        def quit(self): pass
        def wait(self, _timeout): return False
    thread = Thread()
    window._jobs[thread] = worker
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    event = QCloseEvent()
    window.closeEvent(event)
    assert not event.isAccepted()
    assert window._jobs[thread] is worker
    assert not window._closing


def test_real_thread_result_survives_delayed_ui_callbacks(update_window, tmp_path, monkeypatch):
    app, window, launched = update_window
    from PySide6.QtTest import QTest
    import adofai_publisher.ui.main_window as module

    payload = _payload(tmp_path)
    monkeypatch.setattr("adofai_publisher.workers.download_release_update", lambda *a, **k: payload)
    # 延迟两跳 UI 投递，但使用真实 QThread 与 worker，不运行下载或 helper。
    queued = []
    monkeypatch.setattr(module, "_post_to_ui_thread", lambda _owner, callback, *args: queued.append((callback, args)))
    worker = UpdateDownloadWorker({})
    window._update_download_worker = worker
    thread = window._start_worker(
        worker,
        on_finished=window._on_update_download_finished,
        on_thread_finished=window._on_update_download_worker_finished,
    )
    try:
        deadline = time.monotonic() + 3
        while thread.isRunning() and time.monotonic() < deadline:
            QTest.qWait(5)
        assert not thread.isRunning()
        assert worker.result == payload
        assert window._pending_update is None
        monkeypatch.setattr(window, "_confirm_pending_update_close", lambda: "cancel")
        event = QCloseEvent()
        window.closeEvent(event)
        assert not event.isAccepted()
        assert window._pending_update == payload
        assert launched == []
        while len(queued) < 2:
            assert time.monotonic() < deadline, "worker/thread 终态未全部投递"
            QTest.qWait(5)
        for callback, args in queued:
            callback(*args)
        assert window._pending_update == payload
        assert window._update_download_worker is None
    finally:
        thread.quit()
        thread.wait(3000)
        window._jobs.pop(thread, None)
        app.processEvents()


def test_late_cancel_does_not_hide_completed_package(update_window, tmp_path):
    _, window, _ = update_window
    window._on_update_download_finished(_payload(tmp_path))
    window._on_update_download_cancelled("late cancel")
    assert "已下载" in window.settings_page.update_status.text()


def test_restore_corrupt_cache_with_readonly_settings_does_not_crash(update_window, tmp_path, monkeypatch):
    _, window, _ = update_window
    window.settings.set("pending_update", {"target": str(tmp_path / "target.exe"), "payload": {
        "path": str(tmp_path / "missing.exe"), "sha256": "a" * 64,
    }})
    def fail_save():
        raise OSError("read-only data directory")
    monkeypatch.setattr(window.settings, "save", fail_save)
    window._restore_pending_update()
    assert window._pending_update is None


def test_damaged_pending_package_can_be_downloaded_again(update_window, tmp_path, monkeypatch):
    _, window, launched = update_window
    payload = _payload(tmp_path)
    window._on_update_download_finished(payload)
    from pathlib import Path
    Path(payload["path"]).write_bytes(b"damaged")
    monkeypatch.setattr(window, "_confirm_pending_update_close", lambda: "install")
    event = QCloseEvent()
    window.closeEvent(event)
    assert not event.isAccepted()
    assert window._pending_update is None
    assert window.settings_page.update_install_button.isEnabled()
    window._on_update_download_finished(payload)
    assert window._pending_update is None
    assert launched == []


def test_install_helper_is_not_started_before_close_saves_succeed(update_window, tmp_path, monkeypatch):
    _, window, launched = update_window
    window._on_update_download_finished(_payload(tmp_path))
    monkeypatch.setattr(window, "_confirm_pending_update_close", lambda: "install")
    def fail_save():
        raise OSError("read-only data directory")
    monkeypatch.setattr(window, "_save_window_state", fail_save)
    event = QCloseEvent()
    window.closeEvent(event)
    assert not event.isAccepted()
    assert not window._closing
    assert launched == []


def test_late_progress_and_stage_do_not_hide_collected_update(update_window, tmp_path):
    _, window, _ = update_window
    window._on_update_download_finished(_payload(tmp_path))
    window._on_update_download_stage("checksum")
    window._on_update_download_progress(100, 100)
    assert "已下载" in window.settings_page.update_status.text()
