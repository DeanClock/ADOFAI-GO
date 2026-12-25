import json
import threading
import zipfile

import pytest

from adofai_publisher import level_library as library
from adofai_publisher.level_library import LevelLibraryDB
from adofai_publisher.models import LevelInfo


def _write_chart(folder, name="level.adofai", song="Synthetic"):
    folder.mkdir(parents=True, exist_ok=True)
    chart = folder / name
    chart.write_text(
        json.dumps(
            {
                "angleData": [0, 90, 180],
                "settings": {"song": song, "artist": "Artist", "author": "Charter"},
            }
        ),
        encoding="utf-8",
    )
    return chart


def test_real_batch_scan_avoids_quadratic_location_normalization(tmp_path, monkeypatch):
    root = tmp_path / "levels"
    count = 80
    for index in range(count):
        _write_chart(root / "Unranked" / f"Song {index:03d}", song=f"Song {index:03d}")

    original = library._normalize_location
    calls = 0

    def counted(value):
        nonlocal calls
        calls += 1
        return original(value)

    monkeypatch.setattr(library, "_normalize_location", counted)
    db = LevelLibraryDB(tmp_path / "library.json")

    first = db.scan(root)
    assert (first.created_count, first.updated_count, first.failed_count) == (count, 0, 0)
    assert len(db.all()) == count
    assert calls < 30 * count

    calls = 0
    second = db.scan(root)
    assert (second.created_count, second.updated_count, second.failed_count) == (0, count, 0)
    assert len(db.all()) == count
    assert calls < 30 * count


def test_many_archives_in_one_directory_skip_folder_indexes(tmp_path, monkeypatch):
    root = tmp_path / "archives"
    root.mkdir()
    count = 48
    for index in range(count):
        archive = root / f"Song {index:03d}.zip"
        with zipfile.ZipFile(archive, "w") as package:
            package.writestr(
                "level.adofai",
                json.dumps(
                    {
                        "angleData": [0, 90],
                        "settings": {"song": f"Archive {index:03d}"},
                    }
                ),
            )

    original = library._normalize_location
    calls = 0

    def counted(value):
        nonlocal calls
        calls += 1
        return original(value)

    monkeypatch.setattr(library, "_normalize_location", counted)
    db = LevelLibraryDB(tmp_path / "library.json")

    first = db.scan(root)
    assert (first.created_count, first.failed_count) == (count, 0)
    assert len(db.all()) == count
    assert calls < 30 * count
    archive_keys = {row["key"] for row in db.all()}
    assert archive_keys
    assert all(not (set(bucket) & archive_keys) for bucket in db._folder_index.values())
    assert all(not (set(bucket) & archive_keys) for bucket in db._parent_index.values())

    calls = 0
    second = db.scan(root)
    assert (second.created_count, second.updated_count, second.failed_count) == (0, count, 0)
    assert calls < 30 * count


def test_scan_directory_fallback_and_duplicate_path_order(tmp_path):
    root = tmp_path / "levels"
    folder = root / "Unranked" / "Song"
    old = _write_chart(folder, name="old.adofai")
    db = LevelLibraryDB(tmp_path / "library.json")
    original = db.upsert(
        LevelInfo(song="Local"),
        old,
        {"folder": str(folder), "source": "scan"},
    )
    key = original["key"]

    new = folder / "new.adofai"
    old.rename(new)
    result = db.scan(root)

    assert (result.created_count, result.updated_count) == (0, 1)
    updated = db.get(key)
    assert updated is not None
    assert updated["path"] == str(new)
    assert db._entry_at_path(old) is None
    assert db._entry_at_path(new) is updated
    assert db._entry_at_folder(folder) is updated

    chart = tmp_path / "shared.adofai"
    chart.write_bytes(b"shared")
    first = db.upsert(LevelInfo(tuf_id=101, song="First"), chart)
    second = db.upsert(LevelInfo(tuf_id=202, song="Second"), chart)
    third = db.upsert(LevelInfo(tuf_id=303, song="Third"), chart)
    assert db._entry_at_path(chart)["key"] == first["key"]

    assert db.delete(first["key"]) is True
    assert db._entry_at_path(chart)["key"] == second["key"]
    db.upsert(LevelInfo(tuf_id=202, song="Second updated"), chart)
    assert db._entry_at_path(chart)["key"] == second["key"]

    other_folder = tmp_path / "Moved"
    other_chart = other_folder / "shared.adofai"
    moved = db.move_entry(second["key"], other_folder, other_chart)
    assert db._entry_at_path(chart)["key"] == third["key"]
    assert db._entry_at_path(other_chart)["key"] == moved["key"]
    assert db._entry_at_folder(other_folder)["key"] == moved["key"]


def test_index_tracks_bind_duplicate_merge_unbind_move_conflict_and_reload(tmp_path):
    root = tmp_path / "levels"
    chart_a = _write_chart(root / "A", song="A")
    chart_b = _write_chart(root / "B", song="B")
    db = LevelLibraryDB(tmp_path / "library.json")
    local_a = db.upsert(
        LevelInfo(song="A"),
        chart_a,
        {"folder": str(chart_a.parent), "source": "scan"},
    )
    local_b = db.upsert(
        LevelInfo(song="B"),
        chart_b,
        {"folder": str(chart_b.parent), "source": "scan"},
    )

    bound_a = db.bind_tuf(
        local_a["key"],
        LevelInfo(tuf_id=500, song="Bound A", difficulty="P10"),
    )
    assert bound_a["key"] == "tuf:500"
    assert db._entry_at_path(chart_a)["key"] == "tuf:500"
    assert db._entry_at_folder(chart_a.parent)["key"] == "tuf:500"

    duplicate = db.bind_tuf(
        local_b["key"],
        LevelInfo(tuf_id=500, song="Bound B", difficulty="P10"),
        duplicate_mode="keep",
    )
    assert duplicate["key"] == f"tuf:500:{local_b['key']}"
    assert db._entry_at_path(chart_b)["key"] == duplicate["key"]
    assert db._entry_at_path(chart_a)["key"] == "tuf:500"

    with pytest.raises(ValueError, match="明确选择"):
        db.bind_tuf(duplicate["key"], LevelInfo(tuf_id=500, song="Again"))
    assert db._entry_at_path(chart_b)["key"] == duplicate["key"]
    assert db._entry_at_path(chart_a)["key"] == "tuf:500"

    merged = db.merge_entries("tuf:500", duplicate["key"])
    assert merged["key"] == "tuf:500"
    assert db._entry_at_path(chart_a)["key"] == "tuf:500"
    assert db._entry_at_path(chart_b) is None
    assert db._entry_at_folder(chart_b.parent) is None

    unbound = db.unbind_tuf("tuf:500")
    assert unbound["key"] == local_a["key"]
    assert db._entry_at_path(chart_a)["key"] == local_a["key"]
    assert db._entry_at_folder(chart_a.parent)["key"] == local_a["key"]

    target = root / "Moved"
    target_chart = target / "level.adofai"
    moved = db.move_entry(local_a["key"], target, target_chart)
    assert moved["key"] == f"folder:{str(target).lower()}"
    assert db._entry_at_path(chart_a) is None
    assert db._entry_at_path(target_chart)["key"] == moved["key"]
    assert db._entry_at_folder(chart_a.parent) is None
    assert db._entry_at_folder(target)["key"] == moved["key"]

    occupied_folder = root / "Occupied"
    occupied_chart = _write_chart(occupied_folder, song="Occupied")
    occupied = db.upsert(
        LevelInfo(song="Occupied"),
        occupied_chart,
        {"folder": str(occupied_folder), "source": "scan"},
    )
    with pytest.raises(ValueError, match="占用"):
        db.move_entry(moved["key"], occupied_folder, occupied_chart)
    assert db._entry_at_path(target_chart)["key"] == moved["key"]
    assert db._entry_at_path(occupied_chart)["key"] == occupied["key"]
    assert db._entry_at_folder(target)["key"] == moved["key"]
    assert db._entry_at_folder(occupied_folder)["key"] == occupied["key"]

    assert db.delete(moved["key"]) is True
    assert db._entry_at_path(target_chart) is None
    assert db._entry_at_folder(target) is None

    missing = tmp_path / "missing.ard"
    db.upsert(LevelInfo(tuf_id=700, song="Missing"), missing)
    assert db._entry_at_path(missing)["key"] == "tuf:700"
    assert "tuf:700" in db.prune_missing()
    assert db._entry_at_path(missing) is None

    db.save()
    reloaded = LevelLibraryDB(db.path)
    assert reloaded._entry_at_path(occupied_chart)["key"] == occupied["key"]
    assert reloaded._entry_at_folder(occupied_folder)["key"] == occupied["key"]


def test_scan_cancel_rolls_back_location_index(tmp_path, monkeypatch):
    root = tmp_path / "root"
    chart_a = _write_chart(root / "A", song="A")
    chart_b = _write_chart(root / "B", song="B")
    existing = tmp_path / "existing.ard"
    existing.write_bytes(b"existing")
    db = LevelLibraryDB(tmp_path / "library.json")
    db.upsert(LevelInfo(tuf_id=900, song="Existing"), existing)

    event = threading.Event()
    original_upsert = db.upsert
    calls = 0

    def upsert(*args, **kwargs):
        nonlocal calls
        value = original_upsert(*args, **kwargs)
        calls += 1
        if calls == 1:
            event.set()
        return value

    monkeypatch.setattr(db, "upsert", upsert)
    with pytest.raises(library.ScanCancelled):
        db.scan(root, cancel_event=event)

    assert calls == 1
    assert db._entry_at_path(existing)["key"] == "tuf:900"
    assert db._entry_at_path(chart_a) is None
    assert db._entry_at_path(chart_b) is None
    assert db._entry_at_folder(chart_a.parent) is None
    assert [row["key"] for row in db.all()] == ["tuf:900"]


def test_location_index_rebuild_honors_cancel_event(tmp_path, monkeypatch):
    root = tmp_path / "levels"
    paths = [
        _write_chart(root / f"Song {index}", song=f"Song {index}")
        for index in range(3)
    ]
    db = LevelLibraryDB(tmp_path / "library.json")
    for path in paths:
        db.upsert(
            LevelInfo(song=path.stem),
            path,
            {"folder": str(path.parent), "source": "scan"},
        )
    db._ensure_location_index()

    event = threading.Event()
    original = library._normalize_location
    calls = 0

    def counted(value):
        nonlocal calls
        calls += 1
        if calls == 1:
            event.set()
        return original(value)

    monkeypatch.setattr(library, "_normalize_location", counted)
    with pytest.raises(library.ScanCancelled):
        db._rebuild_location_index(cancel_event=event)

    assert calls >= 1
    assert db._location_index_ready is True
    assert db._entry_at_path(paths[0])["path"] == str(paths[0])
