"""下载重试期间延迟到达的旧信号不能接管新一轮下载。"""
import threading
import time

import pytest
from PySide6.QtCore import QObject, QThread, Signal
from PySide6.QtWidgets import QApplication

from adofai_publisher.config import Settings
from adofai_publisher.download_tasks import STATUS_CANCELLING
from adofai_publisher.models import LevelInfo
from adofai_publisher.ui import main_window as ui


class DownloadWorker(QObject):
    log = Signal(str)
    progress = Signal(object)
    stage = Signal(str)
    finished = Signal(dict)
    failed = Signal(str)
    cancelled = Signal(str)

    def __init__(self, *args, **kwargs):
        super().__init__()
        self.was_cancelled = False

    def cancel(self):
        self.was_cancelled = True


@pytest.fixture
def window(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    monkeypatch.setattr("requests.sessions.Session.request", lambda *a, **k: pytest.fail("real network"))
    app = QApplication.instance() or QApplication([])
    settings = Settings(tmp_path / "settings.json")
    settings.set("auto_check_updates", False)
    settings.set("restore_last_draft", False)
    result = ui.MainWindow(settings)
    monkeypatch.setattr(ui, "ChartDownloadWorker", DownloadWorker)
    try:
        yield result
    finally:
        for thread, worker in list(result._jobs.items()):
            if hasattr(worker, "cancel"):
                worker.cancel()
            thread.quit()
            assert thread.wait(4000)
        app.processEvents()


def controlled_attempts(window, monkeypatch):
    attempts = []

    def start(worker, **callbacks):
        thread = object()
        attempts.append((worker, thread, callbacks))
        return thread

    monkeypatch.setattr(window, "_start_worker", start)
    task = window._download_queue.add(LevelInfo(tuf_id=9001, song="Synthetic retry"))
    assert window._download_queue.take_next() is task
    window._start_download_task(task)
    attempts[0][2]["on_failed"]("synthetic failure")
    window._retry_download_task(task.task_id)
    assert len(attempts) == 2
    return task, attempts


def test_old_thread_finish_preserves_retry_and_cancel_reaches_new_worker(window, monkeypatch):
    task, attempts = controlled_attempts(window, monkeypatch)
    old_worker, _, old_callbacks = attempts[0]
    new_worker, new_thread, new_callbacks = attempts[1]
    old_callbacks["on_thread_finished"]()
    assert window._download_workers.get(task.task_id) is new_worker
    assert window._download_threads.get(task.task_id) is new_thread
    window._cancel_download_task(task.task_id)
    assert new_worker.was_cancelled
    assert not old_worker.was_cancelled
    assert task.status == STATUS_CANCELLING
    new_callbacks["on_thread_finished"]()
    assert task.task_id not in window._download_workers
    assert task.task_id not in window._download_threads


def test_all_delayed_old_callbacks_are_ignored(window, monkeypatch):
    task, attempts = controlled_attempts(window, monkeypatch)
    old_worker, _, callbacks = attempts[0]
    calls = []
    for name in ("progress", "stage", "completed", "failed", "cancelled"):
        monkeypatch.setattr(window, "_on_download_task_" + name, lambda *a, name=name: calls.append(name))
    monkeypatch.setattr(window, "_on_worker_log", lambda *a: calls.append("log"))
    old_worker.progress.emit({"received": 99, "total": 100})
    old_worker.stage.emit("extract")
    old_worker.log.emit("old log")
    callbacks["on_finished"]({"path": "old"})
    callbacks["on_failed"]("old failure")
    callbacks["on_cancelled"]("old cancel")
    QApplication.instance().processEvents()
    assert calls == []
    assert window._download_workers[task.task_id] is attempts[1][0]


def test_attempt_registration_is_cleaned_when_start_fails(window, monkeypatch):
    def fail(*args, **kwargs):
        raise RuntimeError("synthetic start failure")

    monkeypatch.setattr(window, "_start_worker", fail)
    task = window._download_queue.add(LevelInfo(tuf_id=9002, song="Synthetic start"))
    with pytest.raises(RuntimeError, match="synthetic start failure"):
        window._start_download_task(task)
    assert task.task_id not in window._download_attempts
    assert task.task_id not in window._download_workers
    assert task.task_id not in window._download_threads


def test_signal_gate_runs_on_ui_thread_and_handles_immediate_worker(window, monkeypatch):
    calls = []
    gate_threads = []
    original_gate = window._deliver_download_attempt

    def gate(*args):
        gate_threads.append(QThread.currentThread() is QApplication.instance().thread())
        original_gate(*args)

    monkeypatch.setattr(window, "_deliver_download_attempt", gate)
    for name in ("progress", "stage", "completed"):
        monkeypatch.setattr(window, "_on_download_task_" + name, lambda *a, name=name: calls.append(name))
    monkeypatch.setattr(window, "_on_worker_log", lambda *a: calls.append("log"))

    class ImmediateWorker(DownloadWorker):
        def run(self):
            self.emit_thread = QThread.currentThread()
            self.progress.emit({"received": 1, "total": 1})
            self.stage.emit("download")
            self.log.emit("new log")
            self.finished.emit({"path": ""})

    monkeypatch.setattr(ui, "ChartDownloadWorker", ImmediateWorker)
    task = window._download_queue.add(LevelInfo(tuf_id=9003, song="Synthetic immediate"))
    window._start_download_task(task)
    thread = window._download_threads[task.task_id]
    worker = window._download_workers[task.task_id]
    deadline = time.monotonic() + 5
    while (thread.isRunning() or task.task_id in window._download_threads) and time.monotonic() < deadline:
        QApplication.instance().processEvents()
        threading.Event().wait(0.001)
    assert not thread.isRunning()
    assert worker.emit_thread is not QApplication.instance().thread()
    assert task.task_id not in window._download_threads
    assert sorted(calls) == ["completed", "log", "progress", "stage"]
    assert gate_threads and all(gate_threads)
