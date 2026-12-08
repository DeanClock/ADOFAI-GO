import json
import zipfile
from copy import deepcopy
from pathlib import Path

import pytest

from adofai_publisher.level_library import LibraryConflictError, LevelLibraryDB
from adofai_publisher.level_organizer import apply_organize_plan, build_organize_plan, undo_last_organize
from adofai_publisher.models import LevelInfo


def _chart(folder, song="Local Song"):
    folder.mkdir(parents=True)
    chart = folder / "level.adofai"
    chart.write_text(json.dumps({"angleData": [0, 90, 180], "settings": {
        "song": song, "artist": "Artist", "author": "Charter", "bpm": 180,
    }}), encoding="utf-8")
    return chart


def _local(db, folder, song="Local Song"):
    chart = _chart(folder, song)
    return db.upsert(LevelInfo(song=song), chart, {"folder": str(folder), "source": "scan"})


def _level(tuf_id=4521, song="Bound Song"):
    return LevelInfo(tuf_id=tuf_id, song=song, difficulty="P10", tags=[{"id": 1, "name": "remote"}])


@pytest.mark.parametrize("kind", ["archive", "directory"])
def test_scan_keeps_existing_bound_tuf_at_another_live_location(tmp_path, kind):
    db = LevelLibraryDB(tmp_path / "library.json")
    original = _local(db, tmp_path / "Existing")
    bound = db.bind_tuf(original["key"], LevelInfo(
        tuf_id=12345, song="TUF Song", artist="TUF Artist", charter="TUF Charter",
        difficulty="P10", base_score=12.5, dl_link="https://example.test/chart.zip",
        tags=[{"id": 1, "name": "remote"}], raw={"id": 12345},
    ))
    db.assign_collection(bound["key"], "原有合集")
    bound["review_note"] = "Keep original note"
    before = deepcopy(bound)
    root = tmp_path / "Import"
    if kind == "archive":
        root.mkdir()
        imported = root / "#12345.zip"
        with zipfile.ZipFile(imported, "w") as archive:
            archive.writestr("level.adofai", json.dumps({
                "angleData": [0, 90], "settings": {"song": "Imported Song"},
            }))
    else:
        imported = _chart(root / "Imported (12345)", "Imported Song")

    result = db.scan(root)

    duplicate_key = f"tuf:12345:{db._local_key({}, imported.parent, imported)}"
    assert len(db.all()) == 2
    assert (result.created_count, result.updated_count) == (1, 0)
    assert db.get("tuf:12345") == before
    assert Path(before["path"]).is_file()
    duplicate = db.get(duplicate_key)
    assert duplicate["path"] == str(imported)
    assert Path(duplicate["path"]).is_file()
    assert duplicate["tuf_id"] == 12345
    assert duplicate["tuf_bound"] is False
    assert duplicate["song"] == "Imported Song"
    assert duplicate["tags"] == []
    assert duplicate["raw"] == {}
    db.save()

    reloaded = LevelLibraryDB(db.path)
    again = reloaded.scan(root)

    assert len(reloaded.all()) == 2
    assert (again.created_count, again.updated_count) == (0, 1)
    assert reloaded.get("tuf:12345") == before
    assert reloaded.get(duplicate_key)["path"] == str(imported)
    assert reloaded.get(duplicate_key)["tuf_bound"] is False


def test_scan_reuses_bound_tuf_when_original_path_is_missing(tmp_path):
    db = LevelLibraryDB(tmp_path / "library.json")
    original = _local(db, tmp_path / "Existing")
    bound = db.bind_tuf(original["key"], _level())
    root = tmp_path / "Import"
    root.mkdir()
    moved = root / "Song (4521).adofai"
    Path(bound["path"]).rename(moved)

    result = db.scan(root)

    assert len(db.all()) == 1
    assert (result.created_count, result.updated_count) == (0, 1)
    assert db.get("tuf:4521")["path"] == str(moved)
    assert db.get("tuf:4521")["song"] == "Bound Song"
    assert db.get("tuf:4521")["tuf_bound"] is True


def test_download_reuses_bound_tuf_at_another_live_location(tmp_path):
    db = LevelLibraryDB(tmp_path / "library.json")
    original = _local(db, tmp_path / "Existing")
    bound = db.bind_tuf(original["key"], _level())
    downloaded = _chart(tmp_path / "Downloaded")

    updated = db.upsert(_level(), downloaded, {
        "folder": str(downloaded.parent), "source": "download",
    })

    assert len(db.all()) == 1
    assert updated["key"] == bound["key"]
    assert updated["path"] == str(downloaded)
    assert updated["tuf_bound"] is True
    assert Path(bound["path"]).is_file()


def test_scan_bind_save_reload_organize_and_undo(tmp_path):
    root = tmp_path / "levels"
    chart = _chart(root / "Incoming" / "Local")
    original = chart.read_bytes()
    db = LevelLibraryDB(tmp_path / "library.json")
    db.scan(root)
    entry = db.all()[0]
    old_key = entry["key"]
    entry["review_note"] = "Keep note"
    entry["variant"] = chart.name
    bound = db.bind_tuf(old_key, _level())
    assert bound["key"] == "tuf:4521"
    assert db.get(old_key) is None
    assert bound["review_note"] == "Keep note"
    assert bound["variant"] == chart.name
    db.save()
    db = LevelLibraryDB(db.path)
    assert db.get(bound["key"]) == bound
    result = apply_organize_plan(db, build_organize_plan(db, root), tmp_path / "history")
    assert (result.moved, result.failed) == (1, 0)
    db = LevelLibraryDB(db.path)
    assert Path(db.get(bound["key"])["path"]).read_bytes() == original
    undone = undo_last_organize(db, tmp_path / "history")
    assert (undone.moved, undone.failed) == (1, 0)
    assert chart.read_bytes() == original
    assert LevelLibraryDB(db.path).get(bound["key"])["path"] == str(chart)


def test_bind_unbind_rebind_and_reload_uses_current_keys(tmp_path):
    db = LevelLibraryDB(tmp_path / "library.json")
    entry = _local(db, tmp_path / "levels" / "Local")
    local_key = entry["key"]
    bound = db.bind_tuf(local_key, _level())
    unbound = db.unbind_tuf(bound["key"])
    assert unbound["key"] == local_key
    assert db.get("tuf:4521") is None
    assert unbound["tuf_id"] is None
    rebound = db.bind_tuf(unbound["key"], _level(4522))
    assert rebound["key"] == "tuf:4522"
    db.save()
    assert LevelLibraryDB(db.path).get("tuf:4522") == rebound


@pytest.mark.parametrize("mode", ["error", "keep", "merge"])
def test_binding_collision_modes_are_explicit_and_preserve_files(tmp_path, mode):
    db = LevelLibraryDB(tmp_path / "library.json")
    existing = _local(db, tmp_path / "levels" / "Existing", "Other")
    existing = db.bind_tuf(existing["key"], _level())
    existing["tags"] = [{"id": 2, "name": "other"}]
    existing["review_note"] = "Other note"
    local = _local(db, tmp_path / "levels" / "Local")
    local["variant"] = "level.adofai"
    local["review_status"] = "pending"
    before = deepcopy(db.all())
    paths = [Path(row["path"]) for row in before]
    if mode == "error":
        with pytest.raises(ValueError, match="明确选择"):
            db.bind_tuf(local["key"], _level())
        assert db.all() == before
        return
    bound = db.bind_tuf(local["key"], _level(), duplicate_mode=mode)
    assert bound["path"] == local["path"]
    assert bound["variant"] == "level.adofai"
    assert bound["review_status"] == "pending"
    assert all(path.is_file() for path in paths)
    if mode == "keep":
        assert bound["key"] == f"tuf:4521:{local['key']}"
        assert db.get(existing["key"]) == existing
        assert len(db.all()) == 2
    else:
        assert bound["key"] == "tuf:4521"
        assert bound["review_note"] == "Other note"
        assert {tag["name"] for tag in bound["tags"]} == {"remote", "other"}
        assert len(db.all()) == 1
    db.save()
    reloaded = LevelLibraryDB(db.path)
    assert reloaded.get(bound["key"]) == bound
    reloaded.scan(tmp_path / "levels")
    by_path = {row["path"]: row for row in reloaded.all()}
    assert by_path[local["path"]]["review_status"] == "pending"
    if mode == "keep":
        assert by_path[existing["path"]]["review_note"] == "Other note"
        assert len(by_path) == 2


@pytest.mark.parametrize("mode", ["keep", "merge"])
def test_duplicate_resolution_organize_and_undo_preserves_keys(tmp_path, mode):
    root = tmp_path / "levels"
    db = LevelLibraryDB(tmp_path / "library.json")
    first = _local(db, root / "Incoming" / "First", "First")
    first = db.bind_tuf(first["key"], _level(song="First Bound"))
    second = _local(db, root / "Incoming" / "Second", "Second")
    bound = db.bind_tuf(second["key"], _level(song="Second Bound"), duplicate_mode=mode)
    db.save()
    before = {row["key"]: row["path"] for row in db.all()}
    count = 2 if mode == "keep" else 1
    result = apply_organize_plan(db, build_organize_plan(db, root), tmp_path / "history")
    assert (result.moved, result.failed) == (count, 0)
    db = LevelLibraryDB(db.path)
    undone = undo_last_organize(db, tmp_path / "history")
    assert (undone.moved, undone.failed) == (count, 0)
    assert {row["key"]: row["path"] for row in LevelLibraryDB(db.path).all()} == before
    assert Path(first["path"]).is_file()
    assert Path(bound["path"]).is_file()


def test_explicit_keep_collision_and_unbind_collision_are_atomic(tmp_path):
    db = LevelLibraryDB(tmp_path / "library.json")
    first = _local(db, tmp_path / "First")
    bound = db.bind_tuf(first["key"], _level())
    second = _local(db, tmp_path / "Second")
    blocked_key = f"tuf:4521:{second['key']}"
    db._entries[blocked_key] = dict(second, key=blocked_key, review_note="Blocker")
    before = deepcopy(db.all())
    with pytest.raises(ValueError, match="占用"):
        db.bind_tuf(second["key"], _level(), duplicate_mode="keep")
    assert db.all() == before
    db._entries[first["key"]] = dict(first, review_note="Local blocker")
    before = deepcopy(db.all())
    with pytest.raises(ValueError, match="占用"):
        db.unbind_tuf(bound["key"])
    assert db.all() == before


def test_merge_does_not_borrow_variant_or_location_fields_from_other_copy(tmp_path):
    db = LevelLibraryDB(tmp_path / "library.json")
    first = _local(db, tmp_path / "First")
    first = db.bind_tuf(first["key"], _level())
    first["variant"] = "other-member.adofai"
    first["collection"] = "Other collection"
    first["category"] = "Collection"
    second = _local(db, tmp_path / "Second")
    bound = db.bind_tuf(second["key"], _level(), duplicate_mode="merge")
    assert bound["path"] == second["path"]
    assert bound["folder"] == second["folder"]
    assert bound["variant"] == ""
    assert bound["collection"] == ""
    assert bound["category"] == ""


def test_concurrent_rekey_save_never_overwrites_occupied_tuf_key(tmp_path):
    db = LevelLibraryDB(tmp_path / "library.json")
    local = _local(db, tmp_path / "Local")
    db.save()
    concurrent = LevelLibraryDB(db.path)
    other = _local(concurrent, tmp_path / "Other")
    other = concurrent.bind_tuf(other["key"], _level())
    other["review_note"] = "Concurrent"
    concurrent.save()
    db.bind_tuf(local["key"], _level())
    with pytest.raises(LibraryConflictError):
        db.save()
    latest = LevelLibraryDB(db.path)
    assert latest.get(local["key"])["tuf_id"] is None
    assert latest.get(other["key"])["review_note"] == "Concurrent"


@pytest.mark.parametrize("operation", ["move", "delete"])
def test_binding_rekey_rejects_concurrent_source_removal(tmp_path, operation):
    db = LevelLibraryDB(tmp_path / "library.json")
    local = _local(db, tmp_path / "Local")
    db.save()
    concurrent = LevelLibraryDB(db.path)
    if operation == "move":
        target = tmp_path / "Moved"
        Path(local["folder"]).rename(target)
        moved = concurrent.move_entry(local["key"], target, target / "level.adofai")
    else:
        concurrent.delete(local["key"])
    concurrent.save()
    db.bind_tuf(local["key"], _level())
    with pytest.raises(LibraryConflictError):
        db.save()
    latest = LevelLibraryDB(db.path)
    assert latest.get("tuf:4521") is None
    if operation == "move":
        assert latest.get(moved["key"])["path"] == str(target / "level.adofai")
    else:
        assert not latest.all()


def test_legacy_binding_load_is_audited_without_rekey_and_rescan_normalizes(tmp_path, caplog):
    db = LevelLibraryDB(tmp_path / "library.json")
    local = _local(db, tmp_path / "levels" / "Local")
    local.update(_level().to_dict())
    local["tuf_bound"] = True
    local["review_note"] = "Legacy"
    db.save()
    original = db.path.read_bytes()
    loaded = LevelLibraryDB(db.path)
    assert loaded.get(local["key"])["review_note"] == "Legacy"
    assert loaded.path.read_bytes() == original
    assert "保留旧位置编号" in caplog.text
    loaded.scan(tmp_path / "levels")
    assert loaded.get(local["key"]) is None
    assert loaded.get("tuf:4521")["review_note"] == "Legacy"


def test_legacy_binding_rescan_collision_preserves_both_locations(tmp_path):
    root = tmp_path / "levels"
    db = LevelLibraryDB(tmp_path / "library.json")
    first = _local(db, root / "First")
    first = db.bind_tuf(first["key"], _level())
    first["review_note"] = "Canonical"
    legacy = _local(db, root / "Legacy")
    legacy.update(_level().to_dict())
    legacy["tuf_bound"] = True
    legacy["review_note"] = "Legacy"
    db.save()
    loaded = LevelLibraryDB(db.path)
    assert loaded.get(legacy["key"])["review_note"] == "Legacy"
    assert loaded.get(first["key"])["review_note"] == "Canonical"
    loaded.scan(root)
    assert loaded.get(legacy["key"]) is None
    assert loaded.get(f"tuf:4521:{legacy['key']}")["review_note"] == "Legacy"
    assert loaded.get(first["key"])["review_note"] == "Canonical"
    loaded.save()
    assert len(LevelLibraryDB(db.path).all()) == 2


def test_location_key_validation_rejects_unrelated_ids_and_aliases(tmp_path):
    db = LevelLibraryDB(tmp_path / "library.json")
    local = _local(db, tmp_path / "Local")
    bound = db.bind_tuf(local["key"], _level())
    for expected in (bound["key"], local["key"], f"tuf:4521:{local['key']}"):
        assert db.matches_location_key(bound["key"], expected, bound["folder"], bound["path"])
    for expected in ("tuf:9999", "folder:unrelated", "arbitrary", f"tuf:9999:{local['key']}"):
        assert not db.matches_location_key(bound["key"], expected, bound["folder"], bound["path"])
    assert not db.matches_location_key("missing", bound["key"], bound["folder"], bound["path"])
