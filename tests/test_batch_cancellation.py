import threading
import time

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QPushButton, QWidget

from adofai_publisher import workers
from adofai_publisher.levellookup import LookupCancelled, LookupConfigurationError
from adofai_publisher.models import LevelInfo
from adofai_publisher.ui.batch_bind import BatchBindDialog
from adofai_publisher.ui.main_window import MainWindow


def _entry(key):
    return {
        "key": key, "song": "Synthetic", "path": f"C:/synthetic/{key}.adofai",
        "bpm": 100, "tilecount": 100, "midspin_count": 0,
        "auto_tile_count": 0, "playable_hits": 100, "parse_error": "",
    }


def _level():
    return LevelInfo.from_tuf({
        "id": 17, "song": "Synthetic", "bpm": 100, "tilecount": 100,
        "midspinCount": 0, "autoTileCount": 0,
    })


def _until(predicate, app):
    deadline = time.monotonic() + 5
    while not predicate() and time.monotonic() < deadline:
        app.processEvents()
        QTest.qWait(5)
    assert predicate()


class _Status:
    def set_busy(self, busy):
        self.busy = busy


class _Controller(QWidget):
    _start_batch_search = MainWindow._start_batch_search
    _stop_batch_search = MainWindow._stop_batch_search
    _deliver_batch_results = MainWindow._deliver_batch_results
    _settle_batch_search = MainWindow._settle_batch_search
    _start_worker = MainWindow._start_worker
    _prune_jobs = MainWindow._prune_jobs
    _on_worker_thread_finished = MainWindow._on_worker_thread_finished
    _dialog_alive = staticmethod(MainWindow._dialog_alive)

    def __init__(self):
        super().__init__()
        self._batch_worker = None
        self._batch_thread = None
        self._batch_token = None
        self._batch_dialog = None
        self._jobs = {}
        self._active_workers = 0
        self.status_line = _Status()


class _SlowLookup:
    def __init__(self):
        self.calls = 0
        self.started = threading.Event()
        self.cleaning = threading.Event()
        self.release_cleanup = threading.Event()
        self.closed = False

    def search(self, query, limit=100, *, cancel_event=None):
        self.calls += 1
        if self.calls == 1:
            return [_level()]
        self.started.set()
        assert cancel_event.wait(5)
        raise LookupCancelled("搜索已停止")

    def close(self):
        self.cleaning.set()
        assert self.release_cleanup.wait(5)
        self.closed = True


def _setup(monkeypatch):
    app = QApplication.instance() or QApplication([])
    lookup = _SlowLookup()
    monkeypatch.setattr(workers, "LevelLookup", lambda: lookup)
    controller = _Controller()
    dialog = BatchBindDialog([_entry("first"), _entry("second")], parent=controller)
    dialog.searchRequested.connect(lambda targets: controller._start_batch_search(dialog, targets))
    dialog.cancelSearchRequested.connect(controller._stop_batch_search)
    dialog.show()
    dialog.search_button.click()
    _until(lambda: lookup.started.is_set() and dialog._completed == 1, app)
    return app, lookup, controller, dialog


@pytest.mark.parametrize("ending", ["button", "close", "escape", "reject", "accept", "done"])
def test_all_dialog_endings_wait_for_worker_cleanup(ending, monkeypatch):
    app, lookup, controller, dialog = _setup(monkeypatch)
    cancellations = []
    dialog.cancelSearchRequested.connect(lambda: cancellations.append(True))
    token = controller._batch_token
    worker = controller._batch_worker
    started = time.monotonic()
    try:
        if ending == "button":
            next(button for button in dialog.findChildren(QPushButton) if button.text() == "关闭").click()
        elif ending == "close":
            dialog.close()
        elif ending == "escape":
            QTest.keyClick(dialog, Qt.Key.Key_Escape)
        elif ending == "done":
            dialog.done(QDialog.DialogCode.Rejected)
        else:
            getattr(dialog, ending)()
        dialog.reject()
        assert dialog.isVisible()
        assert dialog.progress_label.text() == "正在停止…"
        _until(lookup.cleaning.is_set, app)
        assert controller._batch_worker is worker
        assert controller._batch_token is token
        assert controller._batch_thread.isRunning()
        assert controller._batch_thread in controller._jobs
        assert cancellations == [True]
        lookup.release_cleanup.set()
        _until(lambda: controller._batch_worker is None and not dialog.isVisible(), app)
        assert time.monotonic() - started < 6
        assert lookup.closed
        assert controller._jobs == {}
        assert "搜索已停止" in dialog.summary.text()
        assert "搜索完成" not in dialog.summary.text()
        assert lookup.calls == 2
    finally:
        lookup.release_cleanup.set()
        controller._stop_batch_search()
        _until(lambda: controller._batch_worker is None, app)
        controller.deleteLater()
        app.processEvents()


def test_stop_keeps_completed_results_without_binding(monkeypatch):
    app, lookup, controller, dialog = _setup(monkeypatch)
    bindings = []
    dialog.bindRequested.connect(bindings.append)
    try:
        dialog.stop_button.click()
        lookup.release_cleanup.set()
        _until(lambda: controller._batch_worker is None, app)
        assert dialog.isVisible()
        assert dialog._completed == 1
        assert dialog.selected_bindings()[0][1].tuf_id == 17
        assert dialog.bind_button.isEnabled()
        assert dialog.search_button.isEnabled()
        assert "未搜索" in dialog.table.item(1, 4).text()
        assert bindings == []
    finally:
        lookup.release_cleanup.set()
        controller._stop_batch_search()
        _until(lambda: controller._batch_worker is None, app)
        controller.deleteLater()
        app.processEvents()


def test_old_generation_cannot_update_or_clear_new_session(monkeypatch):
    app, lookup, controller, dialog = _setup(monkeypatch)
    old_token = controller._batch_token
    old_worker = controller._batch_worker
    try:
        dialog.stop_button.click()
        lookup.release_cleanup.set()
        _until(lambda: controller._batch_worker is None, app)

        class ImmediateLookup:
            def search(self, query, limit=100, *, cancel_event=None):
                return [_level()]

            def close(self):
                pass

        monkeypatch.setattr(workers, "LevelLookup", ImmediateLookup)
        dialog.search_button.click()
        current_worker = controller._batch_worker
        current_token = controller._batch_token
        controller._deliver_batch_results(old_token, dialog, "second", [_level().to_dict()])
        controller._settle_batch_search(old_token, dialog, old_worker)
        assert dialog._completed == 0
        assert controller._batch_worker is current_worker
        assert controller._batch_token is current_token
        _until(lambda: controller._batch_worker is None, app)
        assert dialog._completed == 2
        assert "搜索完成：2 / 2" in dialog.summary.text()
        assert dialog.isVisible()
        assert controller._jobs == {}
    finally:
        lookup.release_cleanup.set()
        controller._stop_batch_search()
        _until(lambda: controller._batch_worker is None, app)
        controller.deleteLater()
        app.processEvents()


@pytest.mark.parametrize("failure", [LookupCancelled("stop"), LookupConfigurationError("config")])
def test_worker_cleans_before_single_terminal_and_discards_late_result(monkeypatch, failure):
    app = QApplication.instance() or QApplication([])
    closed = []
    signals = []
    progress = []

    class Lookup:
        def search(self, query, limit=100, *, cancel_event=None):
            if isinstance(failure, LookupCancelled):
                cancel_event.set()
                return [_level()]
            raise failure

        def close(self):
            closed.append(True)

    monkeypatch.setattr(workers, "LevelLookup", Lookup)
    dialog = BatchBindDialog([_entry("first")])
    worker = workers.BatchLevelLookupWorker(dialog.targets())
    worker.finished.connect(lambda count: signals.append(("finished", count, bool(closed))))
    worker.cancelled.connect(lambda count: signals.append(("cancelled", count, bool(closed))))
    worker.failed.connect(lambda message: signals.append(("failed", message, bool(closed))))
    worker.progress.connect(lambda *payload: progress.append(payload))
    worker.run()
    assert len(signals) == 1
    assert signals[0][0] == ("cancelled" if isinstance(failure, LookupCancelled) else "failed")
    assert signals[0][2] is True
    assert progress == []
    dialog.deleteLater()
    app.processEvents()
