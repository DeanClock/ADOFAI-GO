"""扫描取消沿主窗口回调及真实线程收尾，不发布部分扫描成功。"""

import json
import time

import pytest
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from adofai_publisher.config import Settings
from adofai_publisher.ui import main_window as ui
from adofai_publisher.workers import LevelScanWorker


@pytest.fixture
def window(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    app = QApplication.instance() or QApplication([])
    settings = Settings(tmp_path / "settings.json")
    settings.set("auto_check_updates", False)
    settings.set("restore_last_draft", False)
    result = ui.MainWindow(settings)
    yield result
    for thread, worker in list(result._jobs.items()):
        if hasattr(worker, "cancel"):
            worker.cancel()
        thread.quit()
        assert thread.wait(4000)
    app.processEvents()


def test_force_rescan_menu_and_normal_import(window, tmp_path, monkeypatch):
    captured = []
    monkeypatch.setattr(ui.QFileDialog, "getExistingDirectory", lambda *a: str(tmp_path))
    monkeypatch.setattr(window, "_adopt_import_root", lambda *a: None)
    monkeypatch.setattr(window, "_start_worker", lambda worker, **kw: captured.append(worker))
    menu = window.library.local_tools_menu
    action, = [action for action in menu.actions() if action.text() == "强制重新扫描…"]
    action.trigger()
    window.library.local_import_button.click()
    assert [worker.force_rescan for worker in captured] == [True, False]
    monkeypatch.setattr(ui.QFileDialog, "getExistingDirectory", lambda *a: "")
    action.trigger()
    assert len(captured) == 2


def test_import_routes_cancel_without_publishing_success(window, tmp_path, monkeypatch):
    directory = tmp_path / "synthetic-charts"
    directory.mkdir()
    captured = []
    messages = []
    monkeypatch.setattr(ui.QFileDialog, "getExistingDirectory", lambda *a: str(directory))
    monkeypatch.setattr(window, "_adopt_import_root", lambda *a: None)
    monkeypatch.setattr(window, "_start_worker", lambda worker, **kw: captured.append((worker, kw)))
    monkeypatch.setattr(window.status_line, "show_message", messages.append)
    window._import_level_dir()
    worker, callbacks = captured[0]
    assert isinstance(worker, LevelScanWorker)
    assert callable(worker.cancel)
    assert callbacks["on_cancelled"] == window._on_scan_cancelled
    before = window.library_db.all()
    callbacks["on_cancelled"]("扫描已取消，未保存本次扫描结果")
    assert messages[-1] == "扫描已取消，未保存本次扫描结果"
    assert not any("扫描完成" in message for message in messages)
    assert window.library_db.all() == before


def test_cancelled_scan_settles_real_main_window_thread(window, tmp_path):
    directory = tmp_path / "synthetic-charts"
    directory.mkdir()
    (directory / "main.adofai").write_text(json.dumps({
        "angleData": [0, 90, 180],
        "settings": {"song": "Synthetic cancelled scan", "bpm": 120},
        "actions": [],
    }), encoding="utf-8")
    window.library_db.save()
    before = window.library_db.path.read_bytes()
    outcomes = []
    worker = LevelScanWorker(str(window.library_db.path), str(directory))
    worker.cancel()
    thread = window._start_worker(
        worker,
        on_finished=lambda payload: outcomes.append("finished"),
        on_failed=lambda message: outcomes.append("failed"),
        on_cancelled=lambda message: (outcomes.append("cancelled"), window._on_scan_cancelled(message)),
    )
    deadline = time.monotonic() + 5
    while (thread.isRunning() or window._active_workers) and time.monotonic() < deadline:
        QTest.qWait(10)
    QApplication.instance().processEvents()
    assert not thread.isRunning()
    assert window._active_workers == 0
    assert outcomes == ["cancelled"]
    assert window.library_db.path.read_bytes() == before
