import json
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication

from adofai_publisher.config import Settings
from adofai_publisher.models import LevelInfo
from adofai_publisher.ui import main_window as ui
from adofai_publisher.ui.chart_library import ChartItem
from adofai_publisher.ui.chart_library import ChartDetailDialog
from adofai_publisher.workers import ChartArchiveWorker, GameOpenWorker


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


def archive_item(window, tmp_path, *, broken=False, source="scan"):
    archive = tmp_path / "levels" / "Song.zip"
    archive.parent.mkdir(exist_ok=True)
    if broken:
        archive.write_bytes(b"PK\x03\x04truncated")
    else:
        with zipfile.ZipFile(archive, "w") as package:
            package.writestr("main.adofai", json.dumps({
                "angleData": [0, 90, 180], "settings": {"song": "Synthetic"},
            }))
    entry = window.library_db.upsert(
        LevelInfo(song="Synthetic", tuf_id=12345), archive,
        {"folder": str(archive.parent), "source": source},
    )
    window.library_db.save()
    return ChartItem(LevelInfo.from_dict(entry), source="local", entry=entry)


def test_archive_open_is_background_then_refreshes_detail_before_bridge(window, tmp_path, monkeypatch):
    item = archive_item(window, tmp_path, source="download")
    captured = []
    errors = []
    monkeypatch.setattr(ui.QMessageBox, "critical", lambda *args: errors.append(args[-1]))
    monkeypatch.setattr(window, "_ensure_bridge_ready_for_open", lambda: True)
    start_worker = window._start_worker

    def start(worker, **callbacks):
        captured.append(worker)
        if isinstance(worker, GameOpenWorker):
            return None
        return start_worker(worker, **callbacks)

    monkeypatch.setattr(window, "_start_worker", start)
    refreshed = []
    dialog = SimpleNamespace(isVisible=lambda: True, refresh_entry=lambda entry, **kwargs: refreshed.append(entry))
    window._open_chart_in_game(item, dialog)
    window._open_chart_in_game(item, dialog)
    assert len(captured) == 1
    assert isinstance(captured[0], ChartArchiveWorker)
    deadline = time.monotonic() + 5
    while len(captured) < 2 and time.monotonic() < deadline:
        QApplication.instance().processEvents()
        time.sleep(0.01)
    assert errors == []
    assert len(captured) == 2
    assert isinstance(captured[1], GameOpenWorker)
    assert Path(captured[1].chart_path).suffix == ".adofai"
    assert refreshed[0] == item.entry
    assert item.entry["path"] == captured[1].chart_path
    assert len(window.library_db.all()) == 1


@pytest.mark.parametrize("save_failure", [False, True])
def test_bad_archive_or_save_failure_never_reaches_bridge(window, tmp_path, monkeypatch, save_failure):
    item = archive_item(window, tmp_path, broken=not save_failure)
    original_path = Path(item.entry["path"])
    before = window.library_db.path.read_bytes()
    errors = []
    captured = []
    monkeypatch.setattr(ui.QMessageBox, "critical", lambda *args: errors.append(args[-1]))
    monkeypatch.setattr(window, "_ensure_bridge_ready_for_open", lambda: pytest.fail("Bridge reached"))
    if save_failure:
        monkeypatch.setattr(ui.LevelLibraryDB, "save", lambda self: (_ for _ in ()).throw(OSError("save denied")))
    start_worker = window._start_worker

    def start(worker, **callbacks):
        captured.append(worker)
        return start_worker(worker, **callbacks)

    monkeypatch.setattr(window, "_start_worker", start)
    window._open_chart_in_game(item)
    deadline = time.monotonic() + 5
    while not errors and time.monotonic() < deadline:
        QApplication.instance().processEvents()
        time.sleep(0.01)
    assert errors and "失败" in errors[0]
    assert len(captured) == 1
    assert original_path.exists()
    assert not original_path.with_suffix("").exists()
    assert window.library_db.path.read_bytes() == before


def test_analyzer_archive_add_uses_same_background_worker(window, tmp_path, monkeypatch):
    item = archive_item(window, tmp_path)
    messages = []
    dialog = SimpleNamespace(
        analysis=SimpleNamespace(ok=True, path=item.entry["path"], source="local", game_difficulty=""),
        isVisible=lambda: True, set_status=messages.append,
    )
    captured = []
    monkeypatch.setattr(window, "_start_worker", lambda worker, **callbacks: captured.append((worker, callbacks)))
    window._add_analyzed_level(dialog, item.level)
    worker, callbacks = captured[0]
    assert isinstance(worker, ChartArchiveWorker)
    worker.finished.connect(callbacks["on_finished"])
    worker.failed.connect(callbacks["on_failed"])
    worker.run()
    assert "已安全解压并加入本地谱面库" in messages[-1]
    assert len(window.library_db.all()) == 1
    assert Path(window.library_db.all()[0]["path"]).suffix == ".adofai"


def test_import_passes_extract_setting_and_reports_counts(window, tmp_path, monkeypatch):
    captured = []
    messages = []
    monkeypatch.setattr(ui.QFileDialog, "getExistingDirectory", lambda *args: str(tmp_path))
    monkeypatch.setattr(window, "_adopt_import_root", lambda *args: None)
    monkeypatch.setattr(window, "_start_worker", lambda worker, **kwargs: captured.append(worker))
    monkeypatch.setattr(window.status_line, "show_message", messages.append)
    window._import_level_dir()
    assert captured[-1].extract_archives is True
    window.settings.set("auto_extract_levels", False)
    window._import_level_dir()
    assert captured[-1].extract_archives is False
    window._on_scan_finished({"count": 2, "created": 2, "extracted": 1,
                              "extract_errors": ["Bad"], "scan_errors": ["Bad"]})
    assert "自动解压 1，解压失败 1" in messages[-1]


@pytest.mark.parametrize("with_variants", [False, True])
def test_detail_rebuilds_flattened_archive_variants_without_old_callbacks(
    window, tmp_path, monkeypatch, with_variants,
):
    item = archive_item(window, tmp_path)
    archive = Path(item.entry["path"])
    with zipfile.ZipFile(archive, "w") as package:
        for name in (["main", "foo"] if with_variants else ["main"]):
            package.writestr(f"Package/{name}.adofai", json.dumps({
                "angleData": [0, 90, 180] if name == "main" else [0, 90],
                "settings": {"song": f"Synthetic {name}"},
            }))
    dialog = ChartDetailDialog(item, parent=window)
    old_button = dialog._variant_buttons.get("Package/foo.adofai")
    captured = []
    emitted = []
    dialog.variantRequested.connect(
        lambda member: (emitted.append(member), window._apply_library_variant(dialog, item, member))
    )
    monkeypatch.setattr(window, "_ensure_bridge_ready_for_open", lambda: True)
    monkeypatch.setattr(window, "_start_worker", lambda worker, **callbacks: captured.append((worker, callbacks)))
    window._open_chart_in_game(item, dialog)
    worker, callbacks = captured[0]
    worker.finished.connect(callbacks["on_finished"])
    worker.run()
    assert Path(item.entry["path"]).suffix == ".adofai"
    if with_variants:
        assert set(dialog._variant_buttons) == {"main.adofai", "foo.adofai"}
        assert old_button is not dialog._variant_buttons["foo.adofai"]
        old_button.click()
        assert emitted == []
        frame = dialog._variant_frame
        dialog._variant_buttons["foo.adofai"].click()
        assert emitted == ["foo.adofai"]
        assert item.entry["variant"] == "foo.adofai"
        assert item.entry["tilecount"] == 2
        assert dialog._variant_frame is frame
    else:
        assert dialog._variant_frame is None
        assert dialog._variant_buttons == {}
    dialog.close()
    dialog.deleteLater()
