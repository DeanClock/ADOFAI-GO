import json
import threading
import time

import pytest
from PySide6.QtCore import QThread, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from adofai_publisher import workers
from adofai_publisher.config import Settings
from adofai_publisher.level_organizer import OrganizeCancelled, OrganizeItem, OrganizePlan
from adofai_publisher.models import LevelInfo
from adofai_publisher.ui.disk_organizer import DiskOrganizerDialog
from adofai_publisher.ui.main_window import MainWindow


def _wait_until(predicate, timeout=5000):
    deadline = time.monotonic() + timeout / 1000
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(10)
    assert predicate()


def _plan(root, song="Preview Song"):
    return OrganizePlan(str(root), [OrganizeItem(
        key="folder:preview", song=song, source_folder=str(root / "Incoming"),
        target_folder=str(root / "P" / "P10" / song),
        source_path=str(root / "Incoming" / "level.adofai"),
        target_path=str(root / "P" / "P10" / song / "level.adofai"),
        old_category="", old_band="", old_collection="", status="move",
    )])


@pytest.fixture
def preview_window(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path / "profile"))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    app = QApplication.instance() or QApplication([])
    window = MainWindow(Settings(tmp_path / "settings.json"))
    root = tmp_path / "levels"
    root.mkdir()
    chart = root / "level.adofai"
    chart.write_text(json.dumps({"angleData": [0, 90], "settings": {"song": "Local"}}), encoding="utf-8")
    window.library_db.upsert(LevelInfo(song="Local"), chart, {"folder": str(root), "source": "scan"})
    window.library_db.save()
    monkeypatch.setattr(window, "_organize_root", lambda: root)
    monkeypatch.setattr(QMessageBox, "question", lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes)
    yield window, root
    for worker in tuple(window._jobs.values()):
        if callable(getattr(worker, "cancel", None)):
            worker.cancel()
    _wait_until(lambda: not any(thread.isRunning() for thread in window._jobs))
    for dialog in window.findChildren(DiskOrganizerDialog):
        dialog.close()
    window.close()
    window.deleteLater()
    app.processEvents()


@pytest.mark.parametrize("outcome", ["finished", "failed", "cancelled"])
def test_preview_worker_emits_exactly_one_terminal_signal(tmp_path, monkeypatch, outcome):
    seen = []
    event = threading.Event()
    plan = _plan(tmp_path)

    def build(_db, _root, *, cancel_event):
        assert cancel_event is event
        if outcome == "failed":
            raise OSError("Synthetic read error")
        if outcome == "cancelled":
            cancel_event.set()
            raise OrganizeCancelled("Synthetic cancel")
        return plan

    monkeypatch.setattr(workers, "build_organize_plan", build)
    worker = workers.LevelOrganizePreviewWorker(str(tmp_path / "library.json"), str(tmp_path), cancel_event=event)
    worker.finished.connect(lambda result: seen.append(("finished", result)))
    worker.failed.connect(lambda message: seen.append(("failed", message)))
    worker.cancelled.connect(lambda message: seen.append(("cancelled", message)))
    worker.run()
    assert len(seen) == 1
    assert seen[0][0] == outcome
    if outcome == "finished":
        assert seen[0][1] is plan
    assert not (tmp_path / "library.json").exists()


def test_cancelled_preview_worker_does_not_load_or_build(tmp_path, monkeypatch):
    monkeypatch.setattr(workers, "LevelLibraryDB", lambda *_args, **_kwargs: pytest.fail("Cancelled job loaded library"))
    worker = workers.LevelOrganizePreviewWorker(str(tmp_path / "library.json"), str(tmp_path))
    cancelled = []
    worker.cancelled.connect(cancelled.append)
    worker.cancel()
    worker.run()
    assert len(cancelled) == 1


def test_preview_worker_never_migrates_or_saves_old_schema(tmp_path, monkeypatch):
    library = tmp_path / "library.json"
    raw = {"version": 1, "schema_version": 3, "entries": {
        "folder:legacy": {"key": "folder:legacy", "source": "scan", "path": "missing.adofai"},
    }}
    library.write_text(json.dumps(raw), encoding="utf-8")
    original = library.read_bytes()
    monkeypatch.setattr(workers, "build_organize_plan", lambda *_args, **_kwargs: OrganizePlan(str(tmp_path)))
    worker = workers.LevelOrganizePreviewWorker(str(library), str(tmp_path))
    finished = []
    worker.finished.connect(finished.append)
    worker.run()
    assert len(finished) == 1
    assert library.read_bytes() == original


def test_open_preview_remains_responsive_and_close_cancels_job(preview_window, monkeypatch):
    window, root = preview_window
    started = threading.Event()
    events = []
    threads = []

    def slow_build(_db, _root, *, cancel_event):
        threads.append(QThread.currentThread())
        started.set()
        if cancel_event.wait(4):
            raise OrganizeCancelled("Closed preview")
        pytest.fail("Preview close did not cancel hashing")

    def close_when_started(dialog):
        if not started.is_set():
            QTimer.singleShot(10, lambda: close_when_started(dialog))
            return
        assert dialog.isVisible()
        assert dialog._busy
        assert dialog.table.rowCount() == 0
        assert not dialog.apply_button.isEnabled()
        assert "正在生成整理预览" in dialog.status.text()
        events.append("responsive")
        dialog.close()

    original_exec = DiskOrganizerDialog.exec

    def observed_exec(dialog):
        QTimer.singleShot(10, lambda: close_when_started(dialog))
        return original_exec(dialog)

    monkeypatch.setattr(workers, "build_organize_plan", slow_build)
    monkeypatch.setattr(DiskOrganizerDialog, "exec", observed_exec)
    window._open_disk_organizer()
    assert events == ["responsive"]
    assert threads and threads[0] is not QApplication.instance().thread()
    assert not window._organize_previews
    _wait_until(lambda: not any(thread.isRunning() for thread in window._jobs))


def test_refresh_cancels_old_generation_and_ignores_late_callbacks(preview_window, monkeypatch):
    window, root = preview_window
    first_started = threading.Event()
    release_first = threading.Event()
    calls = []
    old_plan = _plan(root, "Old result")
    new_plan = _plan(root, "New result")

    def build(_db, _root, *, cancel_event):
        calls.append(cancel_event)
        if len(calls) == 1:
            first_started.set()
            assert release_first.wait(4)
            return old_plan
        return new_plan

    monkeypatch.setattr(workers, "build_organize_plan", build)
    dialog = DiskOrganizerDialog(OrganizePlan(str(root)), parent=window)
    dialog.show()
    try:
        window._refresh_disk_organizer(dialog)
        old_token, old_worker = window._organize_previews[dialog]
        _wait_until(first_started.is_set)
        window._refresh_disk_organizer(dialog)
        assert old_worker._cancel_event.is_set()
        _wait_until(lambda: dialog not in window._organize_previews)
        assert dialog._plan is new_plan
        status = dialog.status.text()
        window._finish_organize_preview(dialog, old_token, old_plan, "Stale result")
        window._fail_organize_preview(dialog, old_token, "Stale failure", "")
        assert dialog._plan is new_plan
        assert dialog.status.text() == status
    finally:
        release_first.set()
        dialog.close()
    _wait_until(lambda: not any(thread.isRunning() for thread in window._jobs))
    assert dialog._plan is new_plan


def test_operation_finish_refreshes_in_background_and_preserves_result(preview_window, monkeypatch):
    window, root = preview_window
    plan = _plan(root)
    monkeypatch.setattr(workers, "build_organize_plan", lambda *_args, **_kwargs: plan)
    dialog = DiskOrganizerDialog(OrganizePlan(str(root)), parent=window)
    dialog.show()
    window._finish_organize_worker(dialog, {"mode": "organize", "moved": 1, "failed": 0})
    assert dialog._busy
    assert "整理完成" in dialog.status.text()
    _wait_until(lambda: dialog not in window._organize_previews)
    assert dialog._plan is plan
    assert not dialog._busy
    assert "移动 1 张谱面，失败 0 张" in dialog.status.text()
    assert not dialog.apply_button.isEnabled()
    dialog.select_all_button.click()
    assert dialog.apply_button.isEnabled()
    dialog.close()


def test_main_close_cancels_preview_and_waits_for_thread(preview_window, monkeypatch):
    window, root = preview_window
    started = threading.Event()
    cancelled = threading.Event()

    def build(_db, _root, *, cancel_event):
        started.set()
        assert cancel_event.wait(4)
        cancelled.set()
        raise OrganizeCancelled("Main window closed")

    monkeypatch.setattr(workers, "build_organize_plan", build)
    dialog = DiskOrganizerDialog(OrganizePlan(str(root)), parent=window)
    window.show()
    dialog.show()
    window._refresh_disk_organizer(dialog)
    _wait_until(started.is_set)
    assert window.close()
    assert cancelled.is_set()
    assert not any(thread.isRunning() for thread in window._jobs)


def test_declined_close_after_cancelled_preview_releases_dialog(preview_window, monkeypatch):
    window, root = preview_window
    started = threading.Event()
    calls = []

    def build(_db, _root, *, cancel_event):
        calls.append(cancel_event)
        if len(calls) == 1:
            started.set()
            assert cancel_event.wait(4)
            raise OrganizeCancelled("Main close cancelled preview")
        return _plan(root)

    def fail_save():
        raise OSError("Synthetic settings save failure")

    def warning(*_args, **_kwargs):
        QApplication.processEvents()
        return QMessageBox.StandardButton.Ok

    monkeypatch.setattr(workers, "build_organize_plan", build)
    original_save = window._save_window_state
    monkeypatch.setattr(window, "_save_window_state", fail_save)
    monkeypatch.setattr(QMessageBox, "warning", warning)
    dialog = DiskOrganizerDialog(OrganizePlan(str(root)), parent=window)
    window.show()
    dialog.show()
    window._refresh_disk_organizer(dialog)
    _wait_until(started.is_set)
    assert not window.close()
    _wait_until(lambda: dialog not in window._organize_previews)
    assert not window._closing
    assert dialog.isVisible()
    assert not dialog._busy
    assert dialog.refresh_button.isEnabled()
    window._refresh_disk_organizer(dialog)
    _wait_until(lambda: dialog not in window._organize_previews)
    assert dialog._plan.items[0].song == "Preview Song"
    monkeypatch.setattr(window, "_save_window_state", original_save)
