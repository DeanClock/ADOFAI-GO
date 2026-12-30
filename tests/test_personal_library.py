import json

import pytest

from adofai_publisher.level_library import LevelLibraryDB, LibraryConflictError
from adofai_publisher.models import LevelInfo


def library(root):
    db = LevelLibraryDB(root / "index.json")
    for i in range(2):
        db.upsert(LevelInfo(song=f"Song {i}"), root / str(i) / "level.adofai")
    db.save()
    return db, [e["key"] for e in db.all()]


def test_keep_personal_on_variant_scan_bind_and_move(tmp_path):
    folder = tmp_path / "Unranked" / "Song"
    folder.mkdir(parents=True)
    for name in ("level", "level nerf"):
        (folder / (name + ".adofai")).write_text(json.dumps(
            {"settings": {"song": name, "bpm": 120}, "angleData": [0, 90]}), encoding="utf-8")
    db = LevelLibraryDB(tmp_path / "library.json")
    db.scan(tmp_path)
    key = db.all()[0]["key"]
    db.edit_personal([key], "star")
    db.edit_personal([key], "note", "练习")
    db.edit_personal([key], "add", "录制")
    db.edit_personal([key], "opened")
    db.set_variant(key, "level nerf.adofai")
    db.scan(tmp_path)
    assert db.get(key)["song"] == "level nerf"
    key = db.bind_tuf(key, LevelInfo(song="Online", tuf_id=546))["key"]
    db.save()
    db.scan(tmp_path)
    key = db.unbind_tuf(key)["key"]
    target = tmp_path / "new"
    key = db.move_entry(key, target, target / "level nerf.adofai")["key"]
    db.save()
    saved = LevelLibraryDB(db.path).get(key)
    assert saved["starred"] and saved["last_opened_ns"] > 0
    assert saved["personal_note"] == "练习"
    assert saved["favorite_folders"] == ["录制"]


def test_merge_and_folder_lifecycle(tmp_path):
    db, keys = library(tmp_path)
    db.edit_personal([], "create", "空夹")
    for key, name in zip(keys, ["练习", "录制"]):
        db.edit_personal([key], "note", name)
        db.edit_personal([key], "add", name)
        db.edit_personal([key], "opened")
    last = db.get(keys[1])["last_opened_ns"]
    db.edit_personal(keys[1:], "star")
    entry = db.merge_entries(*keys)
    db.save()
    assert entry["starred"] and entry["last_opened_ns"] == last
    assert "练习" in entry["personal_note"] and "录制" in entry["personal_note"]
    assert sorted(entry["favorite_folders"]) == ["录制", "练习"]
    db.edit_personal(["练习"], "rename", "突破")
    db.edit_personal([], "delete", "录制")
    db = LevelLibraryDB(db.path)
    assert set(db.personal_folders()) == {"空夹", "突破"}
    assert db.all()[0]["favorite_folders"] == ["突破"]
    assert db.all()[0]["starred"] and not db.collections()


def test_stale_batch_and_invalid_actions_are_atomic(tmp_path):
    db, keys = library(tmp_path)
    db.edit_personal(keys, "add", "A")
    stale = LevelLibraryDB(db.path)
    db.edit_personal(keys[1:], "note", "保留")
    before = db.path.read_bytes()
    with pytest.raises(LibraryConflictError):
        stale.edit_personal(keys, "star")
    assert not any(e.get("starred") for e in stale.all())
    for action, targets, value in [("note", keys, "x"), ("add", keys, " "),
                                    ("rename", ["A"], ""), ("remove", [*keys, "missing"], "A")]:
        with pytest.raises((ValueError, KeyError)):
            db.edit_personal(targets, action, value)
    assert db.path.read_bytes() == before
    assert db.get(keys[1])["personal_note"] == "保留"
    db.edit_personal([], "delete", "A")
    with pytest.raises(LibraryConflictError):
        stale.edit_personal(keys, "add", "A")
    assert not LevelLibraryDB(db.path).personal_folders()


def test_organize_then_undo_keeps_new_note(tmp_path):
    from adofai_publisher.level_organizer import apply_organize_plan, build_organize_plan, undo_last_organize
    root = tmp_path / "levels"
    folder = root / "Incoming" / "Song"
    folder.mkdir(parents=True)
    chart = folder / "level.adofai"
    chart.write_text("{}", encoding="utf-8")
    db = LevelLibraryDB(tmp_path / "index.json")
    key = db.upsert(LevelInfo(song="Song", difficulty="P10"), chart,
                    dict(folder=str(folder), category="P", band="P10"))["key"]
    db.edit_personal([key], "add", "练习")
    history = tmp_path / "history"
    assert apply_organize_plan(db, build_organize_plan(db, root), history).moved == 1
    db.save()
    moved = db.all()[0]
    assert moved["key"] != key
    db.edit_personal([moved["key"]], "note", "整理后新增")
    assert undo_last_organize(db, history).moved == 1
    db.save()
    saved = LevelLibraryDB(db.path).get(key)
    assert saved["personal_note"] == "整理后新增"
    assert saved["favorite_folders"] == ["练习"]
