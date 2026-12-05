import json
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton

from adofai_publisher.config import Settings
from adofai_publisher.level_library import LevelLibraryDB
from adofai_publisher.models import LevelInfo
from adofai_publisher.ui.batch_bind import BatchBindDialog
from adofai_publisher.ui.chart_library import ChartDetailDialog, ChartItem
from adofai_publisher.ui.main_window import MainWindow


@pytest.fixture
def binding_window(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    app = QApplication.instance() or QApplication([])
    window = MainWindow(Settings(tmp_path / "settings.json"))
    yield window
    window.close()
    window.deleteLater()
    app.processEvents()


def _entry(window, folder, song="Local"):
    folder.mkdir(parents=True)
    chart = folder / "level.adofai"
    chart.write_text(json.dumps({"angleData": [0, 90], "settings": {"song": song}}), encoding="utf-8")
    return window.library_db.upsert(LevelInfo(song=song), chart,
                                    {"source": "scan", "folder": str(folder)})


def _detail(window, entry):
    item = ChartItem(LevelInfo.from_dict(entry), source="local", entry=dict(entry), downloaded=True)
    return item, ChartDetailDialog(item, {}, [], window)


def test_single_binding_returns_new_key_to_detail(binding_window, tmp_path):
    window = binding_window
    entry = _entry(window, tmp_path / "levels" / "Local")
    old_key = entry["key"]
    window.library_db.save()
    item, dialog = _detail(window, entry)
    level = LevelInfo(tuf_id=4521, song="Bound", difficulty="P10")
    window._apply_bind(dialog, item, level)
    assert dialog.result() == dialog.DialogCode.Accepted
    assert item.entry["key"] == "tuf:4521"
    assert item.entry["path"] == entry["path"]
    latest = LevelLibraryDB(window.library_db.path)
    assert latest.get(old_key) is None
    assert latest.get("tuf:4521") == item.entry


@pytest.mark.parametrize("choice", ["keep", "merge", "cancel"])
def test_duplicate_choice_preserves_expected_detail_key(binding_window, tmp_path, monkeypatch, choice):
    window = binding_window
    other = _entry(window, tmp_path / "levels" / "Other", "Other")
    other = window.library_db.bind_tuf(other["key"], LevelInfo(tuf_id=4521, song="Other"))
    other["review_note"] = "Other note"
    local = _entry(window, tmp_path / "levels" / "Local")
    window.library_db.save()
    item, dialog = _detail(window, local)
    calls = []
    monkeypatch.setattr(window, "_ask_duplicate", lambda *args: calls.append(args) or choice)
    window._apply_bind(dialog, item, LevelInfo(tuf_id=4521, song="Bound", difficulty="P10"))
    assert len(calls) == 1
    latest = LevelLibraryDB(window.library_db.path)
    if choice == "cancel":
        assert latest.get(local["key"])["tuf_id"] is None
        assert item.entry["key"] == local["key"]
    elif choice == "keep":
        assert item.entry["key"] == f"tuf:4521:{local['key']}"
        assert latest.get("tuf:4521")["review_note"] == "Other note"
        assert len(latest.all()) == 2
    else:
        assert item.entry["key"] == "tuf:4521"
        assert latest.get("tuf:4521")["path"] == local["path"]
        assert latest.get("tuf:4521")["review_note"] == "Other note"
        assert len(latest.all()) == 1
    assert Path(other["path"]).is_file()


def test_metadata_fill_refreshes_legacy_detail_with_new_key(binding_window, tmp_path):
    window = binding_window
    entry = _entry(window, tmp_path / "levels" / "Local")
    entry["tuf_id"] = 4521
    entry["tuf_bound"] = False
    window.library_db.save()
    item, dialog = _detail(window, entry)
    window._finish_tuf_fill(dialog, item, entry["key"], LevelInfo(tuf_id=4521, song="Bound", difficulty="P10"))
    assert item.entry["key"] == "tuf:4521"
    assert window.library_db.get(entry["key"]) is None
    assert item.level.song == "Bound"
    assert dialog.item.entry["key"] == "tuf:4521"


@pytest.mark.parametrize("action", ["fill", "unbind", "collection", "remove"])
def test_detail_actions_after_rekey_use_current_entry_key(binding_window, tmp_path, monkeypatch, action):
    window = binding_window
    entry = _entry(window, tmp_path / "levels" / "Local")
    entry["tuf_id"] = 4521
    entry["tuf_bound"] = False
    window.library_db.save()
    item, dialog = _detail(window, entry)
    level = LevelInfo(tuf_id=4521, song="Bound", difficulty="P10")
    window._finish_tuf_fill(dialog, item, entry["key"], level)
    assert item.entry["key"] == "tuf:4521"
    captured = []
    monkeypatch.setattr(QMessageBox, "question", lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes)
    if action == "fill":
        dialog.tufFillRequested.connect(
            lambda key: captured.append(key) or window._finish_tuf_fill(dialog, item, key, level)
        )
        dialog._tuf_fill_button.click()
        assert item.entry["key"] == "tuf:4521"
    elif action == "unbind":
        dialog.unbindRequested.connect(
            lambda key: captured.append(key) or window._unbind_library_entry(dialog, key)
        )
        dialog._tuf_unbind_button.click()
        assert window.library_db.get("tuf:4521") is None
        assert window.library_db.get(entry["key"])["tuf_id"] is None
    elif action == "collection":
        dialog.collectionAssignRequested.connect(
            lambda key, name: captured.append(key) or window._assign_library_collection(dialog, key, name)
        )
        dialog.collection_combo.setCurrentText("Synthetic collection")
        dialog.collection_apply_button.click()
        assert window.library_db.get("tuf:4521")["collection"] == "Synthetic collection"
    else:
        dialog.removeRequested.connect(
            lambda key: captured.append(key) or window._delete_library_entry(key)
        )
        remove = next(button for button in dialog.findChildren(QPushButton)
                      if button.text() == "从谱面库移除")
        remove.click()
        assert not window.library_db.all()
    assert captured == ["tuf:4521"]
    assert Path(entry["path"]).is_file()


def test_detail_with_removed_entry_emits_no_key_actions(binding_window, tmp_path):
    window = binding_window
    entry = _entry(window, tmp_path / "levels" / "Local")
    entry["tuf_id"] = 4521
    item, dialog = _detail(window, entry)
    emitted = []
    dialog.tufFillRequested.connect(lambda key: emitted.append(key))
    dialog.unbindRequested.connect(lambda key: emitted.append(key))
    dialog.removeRequested.connect(lambda key: emitted.append(key))
    dialog.collectionAssignRequested.connect(lambda key, name: emitted.append(key))
    item.entry = None
    dialog._tuf_fill_button.click()
    dialog._tuf_unbind_button.click()
    dialog.collection_apply_button.click()
    remove = next(button for button in dialog.findChildren(QPushButton)
                  if button.text() == "从谱面库移除")
    remove.click()
    assert not emitted


def test_batch_receipt_removes_original_row_keys_after_rekey(binding_window, tmp_path):
    window = binding_window
    entries = [_entry(window, tmp_path / "levels" / name, name) for name in ("First", "Second")]
    window.library_db.save()
    dialog = BatchBindDialog(entries, "light", window)
    old_keys = {entry["key"] for entry in entries}
    window._bind_batch_entries(dialog, [
        (entry["key"], LevelInfo(tuf_id=4521 + index, song=entry["song"]))
        for index, entry in enumerate(entries)
    ])
    assert dialog.table.rowCount() == 0
    assert dialog.result() == dialog.DialogCode.Accepted
    assert all(window.library_db.get(key) is None for key in old_keys)
    assert {entry["key"] for entry in window.library_db.all()} == {"tuf:4521", "tuf:4522"}


def test_batch_save_conflict_does_not_report_rows_as_bound(binding_window, tmp_path, monkeypatch):
    window = binding_window
    entry = _entry(window, tmp_path / "levels" / "Local")
    window.library_db.save()
    dialog = BatchBindDialog([entry], "light", window)
    original_save = window._save_library
    concurrent = LevelLibraryDB(window.library_db.path)

    def conflicting_save():
        concurrent.get(entry["key"])["review_note"] = "Concurrent note"
        concurrent.save()
        return original_save()

    monkeypatch.setattr(window, "_save_library", conflicting_save)
    window._bind_batch_entries(dialog, [(entry["key"], LevelInfo(tuf_id=4521, song="Bound"))])
    assert dialog.table.rowCount() == 1
    assert window.library_db.get(entry["key"])["review_note"] == "Concurrent note"
    assert window.library_db.get("tuf:4521") is None
