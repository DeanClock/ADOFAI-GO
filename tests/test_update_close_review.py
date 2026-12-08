"""离线返修回归：关闭模态竞态、取消后结算、保留包替换、后台校验。"""
import hashlib
import os
import threading
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("ADOFAI_NO_AUTOLOGIN", "1")

import pytest
from PySide6.QtCore import QThread
from PySide6.QtGui import QCloseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from adofai_publisher.config import Settings
from adofai_publisher.download_tasks import ACTIVE_STATUSES, STATUS_PENDING
from adofai_publisher.models import LevelInfo
from adofai_publisher.ui.main_window import MainWindow
import adofai_publisher.ui.main_window as ui
import adofai_publisher.self_update as updates


@pytest.fixture
def window(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    settings = Settings(tmp_path / "settings.json")
    settings.set("auto_check_updates", False)
    settings.set("restore_last_draft", False)
    result = MainWindow(settings)
    monkeypatch.setattr(ui, "install_target", lambda: tmp_path / "target.exe")
    monkeypatch.setattr(ui, "launch_install_helper", lambda *a: pytest.fail("must not install"))
    yield result
    for thread, worker in list(result._jobs.items()):
        if hasattr(worker, "cancel"):
            worker.cancel()
        thread.quit()
        thread.wait(4000)
    app.processEvents()


def payload(tmp_path):
    path = tmp_path / "offline.bin"
    path.write_bytes(b"OFFLINE NOT EXECUTABLE")
    return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "checksum_verified": True}


class Thread:
    def __init__(self, on_wait=lambda: None):
        self.running = True
        self.on_wait = on_wait
    def isRunning(self): return self.running
    def quit(self): pass
    def wait(self, _timeout):
        self.on_wait()
        self.running = False
        return True


class Worker:
    def __init__(self): self.cancelled = False
    def cancel(self): self.cancelled = True


def test_close_prompt_freezes_chart_dispatch(window, monkeypatch):
    queue = window._download_queue
    queue.max_active = 1
    first = queue.add(LevelInfo(tuf_id=11, song="first"))
    queue.take_next()
    second = queue.add(LevelInfo(tuf_id=12, song="second"))
    started = []
    monkeypatch.setattr(window, "_start_download_task", lambda task: started.append(task.task_id))
    monkeypatch.setattr(window, "_on_chart_downloaded", lambda _: None)
    thread = Thread()
    window._jobs[thread] = Worker()
    def prompt(*a, **k):
        window._on_download_task_completed(first.task_id, {"path": "offline"})
        assert second.status == STATUS_PENDING, "modal close prompt dispatched B"
        return QMessageBox.StandardButton.No
    monkeypatch.setattr(QMessageBox, "question", prompt)
    event = QCloseEvent()
    window.closeEvent(event)
    assert not event.isAccepted()
    assert started == []
    # Dispatch may resume on the next event-loop turn after declining close.


def test_close_rechecks_threads_created_during_modal_prompt(window, monkeypatch):
    first, late = Thread(), Thread()
    old_worker, late_worker = Worker(), Worker()
    window._jobs[first] = old_worker
    def prompt(*a, **k):
        window._jobs[late] = late_worker
        return QMessageBox.StandardButton.Yes
    monkeypatch.setattr(QMessageBox, "question", prompt)
    event = QCloseEvent()
    window.closeEvent(event)
    assert late_worker.cancelled
    assert not late.isRunning()


@pytest.mark.parametrize("wait_seconds, expected_waits", [
    (2.0, [6000, 4000, 2000]),
    (6.0, [6000]),
])
def test_close_wait_uses_one_shared_monotonic_budget(window, monkeypatch, wait_seconds, expected_waits):
    now = [100.0]
    waits = []
    warning_calls = []

    class SlowThread:
        def __init__(self):
            self.running = True
            self.quit_called = False

        def isRunning(self):
            return self.running

        def quit(self):
            self.quit_called = True

        def wait(self, timeout):
            waits.append(timeout)
            now[0] += min(wait_seconds, timeout / 1000.0)
            return False

    threads = [SlowThread() for _ in range(3)]
    workers = [Worker() for _ in threads]
    for thread, worker in zip(threads, workers):
        window._jobs[thread] = worker
    monkeypatch.setattr(ui, "time", type("Clock", (), {"monotonic": staticmethod(lambda: now[0])}))
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warning_calls.append(True))

    event = QCloseEvent()
    window.closeEvent(event)

    assert waits == expected_waits
    assert now[0] <= 106.0
    assert all(thread.quit_called for thread in threads)
    assert all(worker.cancelled for worker in workers)
    assert all(thread.isRunning() for thread in threads)
    assert warning_calls
    assert not event.isAccepted()


@pytest.mark.parametrize("outcome", ["cancelled", "failed"])
@pytest.mark.parametrize("abort", ["pending-cancel", "save-error", "thread-timeout"])
def test_aborted_close_settles_deferred_chart_outcomes(window, tmp_path, monkeypatch, outcome, abort):
    task = window._download_queue.add(LevelInfo(tuf_id=21, song="interrupted"))
    window._download_queue.take_next()
    thread = Thread()
    worker = Worker()
    window._jobs[thread] = worker
    window._download_threads[task.task_id] = thread
    window._download_workers[task.task_id] = worker
    window._pending_update = payload(tmp_path)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    def deliver():
        getattr(window, "_on_download_task_" + outcome)(task.task_id, "offline terminal")
        window._on_download_thread_finished(task.task_id)
    def pending_choice():
        deliver()  # nested event loop delivered terminal while _closing=True
        return "cancel" if abort == "pending-cancel" else "keep"
    monkeypatch.setattr(window, "_confirm_pending_update_close", pending_choice)
    if abort == "save-error":
        def fail(): raise OSError("offline read-only settings")
        monkeypatch.setattr(window, "_save_window_state", fail)
    elif abort == "thread-timeout":
        blocker = Thread()
        blocker.wait = lambda _: False
        window._jobs[blocker] = Worker()
        monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: deliver())
    event = QCloseEvent()
    window.closeEvent(event)
    assert not event.isAccepted()
    assert task.status not in ACTIVE_STATUSES
    assert window._download_queue.active_count == 0
    assert not window._closing


def test_kept_update_does_not_prevent_check_for_new_release(window, tmp_path, monkeypatch):
    window._pending_update = payload(tmp_path)
    captured = []
    monkeypatch.setattr(window, "_start_worker", lambda worker, **kw: captured.append(worker))
    window._check_update("example/software")
    assert len(captured) == 1


def test_missing_pending_cache_does_not_prevent_download(window, tmp_path, monkeypatch):
    window._pending_update = payload(tmp_path)
    Path(window._pending_update["path"]).unlink()
    window._update_result = {"assets": [{"name": "ADOFAI_new.exe", "url": "https://example.com/fake"}]}
    captured = []
    monkeypatch.setattr(window, "_start_worker", lambda worker, **kw: captured.append(worker))
    window._start_update_download()
    assert len(captured) == 1
    assert window._pending_update is None


def test_replace_pending_requires_explicit_confirmation(window, tmp_path, monkeypatch):
    saved = payload(tmp_path)
    window._pending_update = saved
    window._update_result = {"assets": [{"name": "ADOFAI_new.exe", "url": "https://example.com/fake"}]}
    captured = []
    monkeypatch.setattr(window, "_start_worker", lambda worker, **kw: captured.append(worker))
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.No)
    window._start_update_download()
    assert not captured and window._pending_update == saved
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    window._start_update_download()
    assert len(captured) == 1
    assert window._pending_update is None
    assert Path(saved["path"]).is_file(), "forget metadata, do not delete original package"


def test_restore_and_install_never_hash_on_gui_thread(window, tmp_path, monkeypatch):
    saved = payload(tmp_path)
    window.settings.set("pending_update", {"payload": saved, "target": str(tmp_path / "target.exe")})
    calls = []
    original = updates.sha256_file
    def checked(path, *a, **kw):
        assert QThread.currentThread() is not QApplication.instance().thread(), "full package hash ran on GUI thread"
        calls.append(threading.get_ident())
        return original(path, *a, **kw)
    monkeypatch.setattr(updates, "sha256_file", checked)
    monkeypatch.setattr(ui, "sha256_file", checked, raising=False)
    window._restore_pending_update()
    deadline = time.monotonic() + 4
    while not calls and time.monotonic() < deadline:
        QTest.qWait(10)
    assert calls
    # Drain real validation worker before test widget destruction.
    while any(t.isRunning() for t in window._jobs) and time.monotonic() < deadline:
        QTest.qWait(10)
    QTest.qWait(30)
    monkeypatch.setattr(window, "_confirm_pending_update_close", lambda: "install")
    launched = []
    monkeypatch.setattr(ui, "launch_install_helper", lambda *a: launched.append(a))
    event = QCloseEvent()
    window.closeEvent(event)
    assert event.isAccepted()
    assert len(calls) == 2
    assert len(launched) == 1
    while any(t.isRunning() for t in window._jobs) and time.monotonic() < deadline:
        QTest.qWait(10)
    QTest.qWait(30)


def drain_verification(window):
    deadline = time.monotonic() + 4
    while window._update_verify_worker is not None and time.monotonic() < deadline:
        QTest.qWait(10)
    assert window._update_verify_worker is None
    assert not any(t.isRunning() for t in window._jobs)


@pytest.mark.parametrize("restoring", [True, False])
def test_slow_verification_is_visible_responsive_and_cancellable(window, tmp_path, monkeypatch, restoring):
    from PySide6.QtCore import QTimer
    from adofai_publisher.self_update import SelfUpdateCancelled
    saved = payload(tmp_path)
    window._pending_update = saved if not restoring else None
    window.settings.set("pending_update", {"payload": saved, "target": str(tmp_path / "target.exe")})
    if not restoring:
        window.settings_page.set_update_download_finished(saved, auto_install=True)
    started = threading.Event()
    def slow_hash(path, *, cancel_event):
        started.set()
        if cancel_event.wait(3):
            raise SelfUpdateCancelled("offline cancellation")
        pytest.fail("GUI cancel did not reach background hash")
    monkeypatch.setattr(updates, "sha256_file", slow_hash)
    observed = []
    def cancel_from_gui():
        dialog = window._update_verify_dialog
        observed.append(dialog is not None and dialog.isVisible())
        observed.append("校验" in window.settings_page.update_status.text())
        dialog.cancel()
        dialog.canceled.emit()  # programmatic cancel does not emit the user gesture
    QTimer.singleShot(50, cancel_from_gui)
    if restoring:
        window._restore_pending_update()
    else:
        monkeypatch.setattr(window, "_confirm_pending_update_close", lambda: "install")
        event = QCloseEvent()
        window.closeEvent(event)
        assert not event.isAccepted()
        assert not window._closing
    drain_verification(window)
    assert started.is_set()
    assert observed == [True, True]
    assert window._pending_update == saved
    assert window.settings.get("pending_update")["payload"] == saved
    assert Path(saved["path"]).is_file()
    assert "取消校验" in window.settings_page.update_status.text()


def test_corrupt_restored_cache_is_cleared_asynchronously(window, tmp_path):
    saved = payload(tmp_path)
    Path(saved["path"]).write_bytes(b"corrupt")
    window.settings.set("pending_update", {"payload": saved, "target": str(tmp_path / "target.exe")})
    window._restore_pending_update()
    drain_verification(window)
    assert window._pending_update is None
    assert window.settings.get("pending_update") == {}
    assert "损坏" in window.settings_page.update_status.text()


def test_final_close_rechecks_threads_started_in_pending_dialog(window, tmp_path, monkeypatch):
    window._pending_update = payload(tmp_path)
    late = Thread()
    def choice():
        window._jobs[late] = Worker()
        return "keep"
    monkeypatch.setattr(window, "_confirm_pending_update_close", choice)
    event = QCloseEvent()
    window.closeEvent(event)
    assert not event.isAccepted()
    assert not window._closing
    assert late in window._jobs


def test_declined_close_resumes_remaining_queue_after_terminal_settles(window, tmp_path, monkeypatch):
    queue = window._download_queue
    queue.max_active = 1
    first = queue.add(LevelInfo(tuf_id=31, song="first"))
    queue.take_next()
    second = queue.add(LevelInfo(tuf_id=32, song="second"))
    thread = Thread()
    window._jobs[thread] = Worker()
    window._pending_update = payload(tmp_path)
    started = []
    monkeypatch.setattr(window, "_start_download_task", lambda task: started.append(task.task_id))
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    def decline():
        window._on_download_task_cancelled(first.task_id, "offline cancelled")
        return "cancel"
    monkeypatch.setattr(window, "_confirm_pending_update_close", decline)
    event = QCloseEvent()
    window.closeEvent(event)
    assert not event.isAccepted()
    assert queue.active_count == 0
    QTest.qWait(20)
    assert started == [second.task_id]
    assert queue.active_count == 1


def test_cancelled_update_download_ui_is_settled_after_save_failure(window, monkeypatch):
    from adofai_publisher.workers import UpdateDownloadWorker
    worker = UpdateDownloadWorker({})
    window._update_download_worker = worker
    window.settings_page.set_update_download_started()
    thread = Thread()
    window._jobs[thread] = worker
    def failure():
        window._on_update_download_cancelled("offline cancelled")
        window._on_update_download_worker_finished()
        raise OSError("offline save failure")
    monkeypatch.setattr(window, "_save_window_state", failure)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    event = QCloseEvent()
    window.closeEvent(event)
    assert not event.isAccepted()
    assert "已取消" in window.settings_page.update_status.text()
    assert window.settings_page.update_check_button.isEnabled()


def test_declining_close_does_not_start_dormant_restored_queue(window, monkeypatch):
    task = window._download_queue.add(LevelInfo(tuf_id=41, song="dormant"))
    window._busy = True
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.No)
    monkeypatch.setattr(window, "_start_download_task", lambda task: pytest.fail("unrequested dispatch"))
    event = QCloseEvent()
    window.closeEvent(event)
    QTest.qWait(20)
    assert not event.isAccepted()
    assert task.status == STATUS_PENDING


def test_replacement_with_same_name_keeps_original_on_checksum_failure(window, tmp_path, monkeypatch):
    folder = tmp_path / "downloads"
    folder.mkdir()
    old = folder / "ADOFAI_GO.exe"
    old.write_bytes(b"retained A -- not executable")
    saved = {"path": str(old), "sha256": hashlib.sha256(old.read_bytes()).hexdigest()}
    source = tmp_path / "source"
    source.mkdir()
    new = source / old.name
    new.write_bytes(b"replacement B -- not executable")
    checksum = source / (old.name + ".sha256")
    checksum.write_text("0" * 64, encoding="utf-8")
    window._pending_update = saved
    window._update_result = {"assets": [
        {"name": new.name, "url": str(new), "local": True},
        {"name": checksum.name, "url": str(checksum), "local": True},
    ]}
    monkeypatch.setattr(updates, "download_dir", lambda: folder)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    workers = []
    monkeypatch.setattr(window, "_start_worker", lambda worker, **kw: workers.append(worker))
    window._start_update_download()
    failed = []
    workers[0].failed.connect(failed.append)
    workers[0].run()  # real local file copy and bad checksum; no network/helper
    assert failed and "SHA256" in failed[0]
    assert old.is_file(), "replacement removed retained package A"
    assert old.read_bytes() == b"retained A -- not executable"


def test_accepted_close_preserves_user_cancelled_task(window, monkeypatch):
    from adofai_publisher.download_tasks import DownloadTask, STATUS_CANCELLED
    task = window._download_queue.add(LevelInfo(tuf_id=51, song="user cancelled"))
    window._download_queue.take_next()
    window._download_queue.request_cancel(task.task_id)
    thread = Thread()
    window._jobs[thread] = Worker()
    def prompt(*a, **k):
        window._on_download_task_cancelled(task.task_id, "already cancelled by user")
        return QMessageBox.StandardButton.Yes
    monkeypatch.setattr(QMessageBox, "question", prompt)
    event = QCloseEvent()
    window.closeEvent(event)
    assert event.isAccepted()
    assert task.status == STATUS_CANCELLED
    assert DownloadTask.from_dict(task.to_dict()).status == STATUS_CANCELLED


def test_startup_update_check_resumes_after_slow_restore(window, tmp_path, monkeypatch):
    from adofai_publisher.workers import UpdateVerifyWorker, UpdateCheckWorker
    saved = payload(tmp_path)
    window.settings.set("auto_check_updates", True)
    window.settings.set("pending_update", {"payload": saved, "target": str(tmp_path / "target.exe")})
    captured = []
    monkeypatch.setattr(window, "_start_worker", lambda worker, **kw: captured.append((worker, kw)))
    window._restore_pending_update()
    assert isinstance(captured[0][0], UpdateVerifyWorker)
    window._check_updates_on_startup()  # single-shot timer fires while hash is busy
    assert len(captured) == 1
    verify, callbacks = captured[0]
    verify.outcome = "finished"
    callbacks["on_thread_finished"]()
    assert window._startup_update_timer.isActive(), "startup check was lost behind hash"
    window._startup_update_timer.stop()
    window._check_updates_on_startup()
    assert len(captured) == 2
    assert isinstance(captured[1][0], UpdateCheckWorker)


def test_hash_cancellation_checked_between_chunks(tmp_path, monkeypatch):
    from adofai_publisher.self_update import SelfUpdateCancelled
    path = tmp_path / "chunks.bin"
    path.write_bytes(b"x" * (3 * 1024 * 1024))
    event = threading.Event()
    original_open = Path.open
    reads = []
    class CancellingReader:
        def __enter__(self):
            self.handle = original_open(path, "rb")
            return self
        def __exit__(self, *args): self.handle.close()
        def read(self, size):
            reads.append(size)
            chunk = self.handle.read(size)
            event.set()
            return chunk
    monkeypatch.setattr(Path, "open", lambda *a, **k: CancellingReader())
    with pytest.raises(SelfUpdateCancelled):
        updates.sha256_file(path, cancel_event=event)
    assert reads == [1024 * 1024]
