import json
import time
import zipfile
from pathlib import Path

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QApplication

from adofai_publisher.config import Settings
from adofai_publisher.level_library import LevelLibraryDB
from adofai_publisher.ui.main_window import MainWindow
from adofai_publisher.ui import main_window as ui
from adofai_publisher.workers import LevelScanWorker


def test_repaired_archive_retries_its_real_main_member(tmp_path):
    root = tmp_path / "charts"
    root.mkdir()
    archive = root / "Repaired.zip"
    archive.write_bytes(b"PK\x03\x04broken")
    db = LevelLibraryDB(tmp_path / "library.json")
    first = db.scan(root)
    assert len(first.issues) == 1 and first.issues[0]["retryable"]
    entry, = db.all()
    assert not entry["variant"]
    entry["variant"] = archive.name  # 旧库占位值
    db.save()
    db = LevelLibraryDB(db.path)
    with zipfile.ZipFile(archive, "w") as package:
        package.writestr("level.adofai", json.dumps({
            "angleData": [0, 90], "settings": {"song": "Fixed", "bpm": 120},
        }))
    retried = db.scan(root, retry_paths=[str(archive)])
    assert retried.issues == []
    row, = db.all()
    assert row["song"] == "Fixed" and row["variant"] == "level.adofai"


def test_report_retry_one_file_keeps_unselected_problem_and_ignores_stale_report(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    app = QApplication.instance() or QApplication([])
    settings = Settings(tmp_path / "settings.json")
    settings.set("auto_check_updates", False)
    settings.set("restore_last_draft", False)
    root = tmp_path / "levels"
    paths = [root / name / "level.adofai" for name in ("Alpha", "Beta")]
    for path in paths:
        path.parent.mkdir(parents=True)
        path.write_text("{", encoding="utf-8")
    w = MainWindow(settings)
    errors = []

    def wait_for_report(old):
        until = time.monotonic() + 6
        while time.monotonic() < until and (w._scan_report is old or w._active_workers):
            app.processEvents()
            time.sleep(0.01)
            assert not errors
        assert w._scan_report is not old and not w._active_workers
        return w._scan_report

    try:
        assert not w.library.report_action.isEnabled()
        w._start_worker(LevelScanWorker(str(w.library_db.path), str(root)),
                        on_finished=w._on_scan_finished, on_failed=errors.append)
        old = wait_for_report(None)
        assert {i["path"] for i in old["issues"] if i["retryable"]} == set(map(str, paths))
        assert w.library.report_action.isEnabled()
        for path in paths:
            path.write_text(json.dumps({"settings": {"song": path.parent.name, "bpm": 120},
                                        "angleData": [0, 90]}), encoding="utf-8")

        def select_one():
            dialog = app.activeModalWidget()
            for row in range(dialog.table.rowCount()):
                if dialog.table.item(row, 1).text() == str(paths[0]):
                    dialog.table.item(row, 0).setCheckState(Qt.Checked)
                    dialog.retry_button.click()
                    return
            dialog.reject()

        QTimer.singleShot(0, select_one)
        w.library.report_action.trigger()
        latest = wait_for_report(old)
        assert latest["retained_count"] == latest["retry_count"] == 1
        assert [i["path"] for i in latest["issues"]] == [str(paths[1])]
        error = {row["path"]: bool(row["parse_error"]) for row in w.library_db.all()}
        assert error == {str(paths[0]): False, str(paths[1]): True}
        w._retry_scan(old, [str(paths[1])])
        w._retry_scan(latest, [str(paths[0])])
        assert not w._active_workers
        w._retry_scan(latest, [str(paths[1])])
        assert wait_for_report(latest)["issues"] == []
        assert all(not row["parse_error"] for row in w.library_db.all())
        opened = []
        monkeypatch.setattr(ui.QDesktopServices, "openUrl", lambda url: opened.append(url.toLocalFile()) or True)
        w.library.locateRequested.emit(str(paths[0]))
        assert Path(opened[0]) == paths[0].parent
        messages = []
        monkeypatch.setattr(w.status_line, "show_message", messages.append)
        w._on_scan_finished(dict(
            count=0, failed=0, skipped=0, extract_errors=["bad", "empty"],
            issues=[
                dict(path="bad.zip", kind="压缩包解压失败"),
                dict(path="empty.zip", kind="无谱面跳过"),
            ],
        ))
        assert w._scan_report["failed"] == w._scan_report["skipped"] == 1
        assert "共失败 1，跳过 1" in messages[-1]
    finally:
        for thread, worker in list(w._jobs.items()):
            if thread.isRunning():
                worker.cancel()
                thread.quit()
                assert thread.wait(4000)
        w.close()
        w.deleteLater()
        app.processEvents()
