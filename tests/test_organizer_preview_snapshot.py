import json
import zipfile
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from adofai_publisher.level_library import LevelLibraryDB
from adofai_publisher.level_organizer import build_organize_plan
from adofai_publisher.models import LevelInfo
from adofai_publisher.workers import LevelOrganizeWorker
from adofai_publisher.ui.disk_organizer import DiskOrganizerDialog


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def setup_library(tmp_path, kind="archive", count=1):
    db = LevelLibraryDB(tmp_path / "library.json")
    root = tmp_path / "levels"
    sources = []
    for index in range(count):
        folder = root / "Incoming" / str(index)
        folder.mkdir(parents=True)
        source = folder / ("song.zip" if kind == "archive" else "level.adofai")
        content = json.dumps({"angleData": [0, 90], "settings": {"song": f"Song {index}"}})
        if kind == "archive":
            with zipfile.ZipFile(source, "w") as package:
                package.writestr("level.adofai", content)
        else:
            source.write_text(content, encoding="utf-8")
        db.upsert(LevelInfo(song=f"Song {index}", tuf_id=index + 100, difficulty="P10"),
                  source, {"folder": str(folder), "category": "P", "band": "P10"})
        sources.append(source)
    db.save()
    plan = build_organize_plan(db, root)
    assert len(plan.move_items) == count
    return db, root, sources, plan


def run_worker(db, root, history, plan, selected=None):
    worker = LevelOrganizeWorker(str(db.path), str(root), str(history),
                                selected_keys=selected, preview_plan=plan)
    results, failures = [], []
    worker.finished.connect(results.append)
    worker.failed.connect(failures.append)
    worker.run()
    return results, failures


@pytest.mark.parametrize("field,value", [("song", "Changed"), ("band", "P11"),
                                          ("collection", "Changed Collection")])
def test_worker_rejects_metadata_changed_after_preview(tmp_path, field, value):
    db, root, sources, plan = setup_library(tmp_path)
    entry = db.get(plan.items[0].key)
    entry[field] = value
    if field == "collection":
        entry["category"] = "Collection"
    db.save()
    results, failures = run_worker(db, root, tmp_path / "history", plan)
    assert not failures
    assert results[0]["moved"] == 0
    assert results[0]["failed"] == 1
    assert sources[0].is_file()
    assert not Path(plan.items[0].target_folder).exists()


@pytest.mark.parametrize("kind", ["archive", "directory"])
def test_worker_rejects_source_changed_after_preview(tmp_path, kind):
    db, root, sources, plan = setup_library(tmp_path, kind)
    sources[0].write_bytes(sources[0].read_bytes() + b" ")
    results, failures = run_worker(db, root, tmp_path / "history", plan)
    assert not failures
    assert results[0]["moved"] == 0
    assert results[0]["failed"] == 1
    assert sources[0].is_file()


def test_worker_moves_only_selected_snapshot_items(tmp_path):
    db, root, sources, plan = setup_library(tmp_path, count=2)
    results, failures = run_worker(db, root, tmp_path / "history", plan, [plan.items[0].key])
    assert not failures
    assert results[0]["moved"] == 1
    assert results[0]["failed"] == 0
    assert not Path(plan.items[0].source_path).exists()
    assert Path(plan.items[0].target_path).is_file()
    assert Path(plan.items[1].source_path).is_file()
    assert not Path(plan.items[1].target_folder).exists()


def test_apply_worker_requires_preview(tmp_path):
    db, root, sources, _plan = setup_library(tmp_path)
    results, failures = run_worker(db, root, tmp_path / "history", None)
    assert not results
    assert failures and "预览" in failures[0]
    assert sources[0].is_file()


def test_dialog_preview_snapshot_is_independent(tmp_path, app):
    _db, _root, _sources, plan = setup_library(tmp_path)
    dialog = DiskOrganizerDialog(plan)
    snapshot = dialog.preview_plan()
    snapshot.items[0].source_identity["sha256"] = "changed"
    snapshot.items[0].song = "Changed"
    snapshot.items.clear()
    fresh = dialog.preview_plan()
    assert len(fresh.items) == 1
    assert fresh.items[0].song == plan.items[0].song
    assert fresh.items[0].source_identity == plan.items[0].source_identity


def test_worker_owns_plan_and_selection_at_construction(tmp_path):
    db, root, _sources, plan = setup_library(tmp_path, count=2)
    selected = [plan.items[0].key]
    source = Path(plan.items[0].source_path)
    target = Path(plan.items[0].target_path)
    unselected = Path(plan.items[1].source_path)
    worker = LevelOrganizeWorker(str(db.path), str(root), str(tmp_path / "history"),
                                selected_keys=selected, preview_plan=plan)
    selected.clear()
    plan.items[0].source_identity.clear()
    plan.items[0].target_folder = str(root / "unconfirmed")
    plan.items.clear()
    results, failures = [], []
    worker.finished.connect(results.append)
    worker.failed.connect(failures.append)
    worker.run()
    assert not failures
    assert (results[0]["moved"], results[0]["failed"]) == (1, 0)
    assert target.is_file() and not source.exists()
    assert unselected.is_file()
    assert not (root / "unconfirmed").exists()


def test_main_window_dispatch_preserves_displayed_preview(tmp_path, monkeypatch, app):
    from adofai_publisher.config import Settings
    from adofai_publisher.ui import main_window

    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path / "profile"))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    db, root, sources, plan = setup_library(tmp_path)
    window = main_window.MainWindow(Settings(tmp_path / "settings.json"))
    window.library_db = db
    monkeypatch.setattr(window, "_organize_root", lambda: root)
    monkeypatch.setattr(main_window, "organize_history_dir", lambda: tmp_path / "history")
    dialog = DiskOrganizerDialog(plan, parent=window)
    captured = []
    monkeypatch.setattr(window, "_start_worker", lambda worker, **callbacks: captured.append(worker))

    # 另一份库实例改变同一 TUF key；界面仍显示先前确认过的目标。
    external = LevelLibraryDB(db.path)
    external.get(plan.items[0].key)["song"] = "Unconfirmed New Song"
    external.save()
    window._start_organize_worker(dialog, "apply", [plan.items[0].key])
    assert len(captured) == 1
    worker = captured[0]
    results, failures = [], []
    worker.finished.connect(results.append)
    worker.failed.connect(failures.append)
    worker.run()
    assert not failures
    assert (results[0]["moved"], results[0]["failed"]) == (0, 1)
    assert "预览已过期" in results[0]["errors"][0]
    assert sources[0].is_file()
    assert not Path(plan.items[0].target_folder).exists()
    assert not (root / "P" / "P10" / "Unconfirmed New Song").exists()
