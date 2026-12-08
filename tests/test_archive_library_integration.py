import json
import zipfile
from copy import deepcopy
from pathlib import Path

import pytest

from adofai_publisher import level_library as library
from adofai_publisher import workers
from adofai_publisher.archive_extract import extract_chart_archive
from adofai_publisher.models import LevelInfo


def make_archive(path, *, unsafe=False, keep_wrapper=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as package:
        package.writestr("Package/main.adofai", json.dumps({
            "angleData": [0, 90, 180],
            "settings": {"song": "Local song", "artist": "Local artist", "author": "Local author"},
        }))
        package.writestr("Package/audio.ogg", b"synthetic audio")
        if unsafe:
            package.writestr("../escaped.txt", b"bad")
        if keep_wrapper:
            package.writestr("credits.txt", b"synthetic credits")
    return path


def outcomes(worker):
    result = []
    for kind in ("finished", "failed", "cancelled"):
        getattr(worker, kind).connect(lambda payload, name=kind: result.append((name, payload)))
    return result


@pytest.mark.parametrize("suffix", [".zip", ".adozip", ".ard"])
def test_scan_extracts_archive_and_rescan_preserves_one_entry(tmp_path, suffix):
    root = tmp_path / "levels"
    archive = make_archive(root / f"Song{suffix}")
    path = tmp_path / "library.json"
    for attempt in range(2):
        worker = workers.LevelScanWorker(str(path), str(root), extract_archives=True)
        result = outcomes(worker)
        worker.run()
        assert result[0][0] == "finished"
        assert result[0][1]["count"] == 1
        assert result[0][1]["extract_errors"] == []
        assert result[0][1]["extracted"] == (1 if attempt == 0 else 0)
        entries = library.LevelLibraryDB(path).all()
        assert len(entries) == 1
        assert Path(entries[0]["path"]).suffix == ".adofai"
        assert entries[0]["variant"] == "main.adofai"
    assert archive.is_file()


def test_nested_main_variant_keeps_extraction_root_on_rescan(tmp_path):
    archive = make_archive(tmp_path / "levels" / "Song.zip", keep_wrapper=True)
    path = tmp_path / "library.json"
    for _attempt in range(2):
        worker = workers.LevelScanWorker(str(path), str(archive.parent), extract_archives=True)
        result = outcomes(worker)
        worker.run()
        assert result[0][0] == "finished"
        assert result[0][1]["extract_errors"] == []
        entries = library.LevelLibraryDB(path).all()
        assert len(entries) == 1
        assert entries[0]["variant"] == "Package/main.adofai"
        assert entries[0]["folder"] == str(archive.with_suffix(""))
        assert not entries[0]["parse_error"]


def test_plain_json_ard_stays_plain(tmp_path, monkeypatch):
    root = tmp_path / "levels"
    root.mkdir()
    chart = root / "plain.ard"
    chart.write_text(json.dumps({"angleData": [0, 90], "settings": {"song": "Plain"}}))
    monkeypatch.setattr(workers, "extract_chart_archive", lambda *a, **k: pytest.fail("plain .ard extracted"))
    worker = workers.LevelScanWorker(str(tmp_path / "library.json"), str(root), extract_archives=True)
    result = outcomes(worker)
    worker.run()
    assert result[0][0] == "finished"
    assert result[0][1]["extracted"] == 0
    assert library.LevelLibraryDB(worker.library_path).all()[0]["path"] == str(chart)


def test_download_template_archive_is_not_reimported_beside_song_folder(tmp_path):
    root = tmp_path / "P" / "P10"
    archive = make_archive(root / "Song - Charter (12345).zip")
    extracted = extract_chart_archive(archive, destination=root / "Song")
    path = tmp_path / "library.json"
    db = library.LevelLibraryDB(path)
    db.upsert(LevelInfo(song="Song", tuf_id=12345), extracted.main_path, {
        "source": "download", "folder": str(extracted.folder), "variant": extracted.member,
    })
    db.save()
    for auto_extract in (False, True):
        worker = workers.LevelScanWorker(str(path), str(tmp_path / "P"), extract_archives=auto_extract)
        result = outcomes(worker)
        worker.run()
        assert result[0][0] == "finished"
        assert result[0][1]["count"] == 1
        assert result[0][1]["extracted"] == 0
        entries = library.LevelLibraryDB(path).all()
        assert len(entries) == 1
        assert entries[0]["path"] == str(extracted.main_path)
    assert archive.exists()
    assert not archive.with_suffix("").exists()


@pytest.mark.parametrize("suffix", [".zip", ".ard"])
def test_bad_archive_does_not_reach_parser_and_good_archive_continues(tmp_path, monkeypatch, suffix):
    root = tmp_path / "levels"
    good = make_archive(root / "Good.zip")
    bad = root / f"Bad{suffix}"
    bad.write_bytes(b"PK\x03\x04truncated")
    original = library.parse_ard

    def parse(path):
        assert Path(path) not in (bad, good)
        return original(path)

    monkeypatch.setattr(library, "parse_ard", parse)
    worker = workers.LevelScanWorker(str(tmp_path / "library.json"), str(root), extract_archives=True)
    result = outcomes(worker)
    worker.run()
    assert result[0][0] == "finished"
    assert result[0][1]["count"] == result[0][1]["extracted"] == 1
    assert len(result[0][1]["extract_errors"]) == 1
    assert bad.read_bytes() == b"PK\x03\x04truncated"
    assert not bad.with_suffix("").exists()


def test_scan_migrates_bound_archive_and_preserves_metadata(tmp_path):
    root = tmp_path / "levels"
    archive = make_archive(root / "#12345.zip")
    path = tmp_path / "library.json"
    db = library.LevelLibraryDB(path)
    entry = db.upsert(LevelInfo(tuf_id=12345, song="TUF song", artist="TUF artist"), archive, {
        "source": "download", "folder": str(root), "tags": ["Keep"],
    })
    entry.update(tuf_bound=True, collection="Keep collection", review_status="approved")
    db.save()
    worker = workers.LevelScanWorker(str(path), str(root), extract_archives=True)
    result = outcomes(worker)
    worker.run()
    assert result[0][0] == "finished"
    entries = library.LevelLibraryDB(path).all()
    assert len(entries) == 1
    assert entries[0]["tuf_bound"] is True
    assert entries[0]["song"] == "TUF song"
    assert entries[0]["artist"] == "TUF artist"
    assert entries[0]["tags"] == ["Keep"]
    assert entries[0]["collection"] == "Keep collection"
    assert entries[0]["review_status"] == "approved"
    assert entries[0]["tilecount"] == 3


@pytest.mark.parametrize("point", ["cancel", "save_failure"])
def test_uncommitted_scan_discards_only_created_extraction(tmp_path, monkeypatch, point):
    root = tmp_path / "levels"
    archive = make_archive(root / "Song.zip")
    path = tmp_path / "library.json"
    db = library.LevelLibraryDB(path)
    db.save()
    before = path.read_bytes()
    worker = workers.LevelScanWorker(str(path), str(root), extract_archives=True)
    result = outcomes(worker)
    if point == "cancel":
        original = workers.extract_chart_archive

        def extract(*args, **kwargs):
            value = original(*args, **kwargs)
            worker.cancel()
            return value

        monkeypatch.setattr(workers, "extract_chart_archive", extract)
    else:
        monkeypatch.setattr(library.LevelLibraryDB, "save", lambda self: (_ for _ in ()).throw(OSError("save failed")))
    worker.run()
    assert [kind for kind, _ in result] == ["cancelled" if point == "cancel" else "failed"]
    assert path.read_bytes() == before
    assert archive.exists()
    assert not archive.with_suffix("").exists()


def test_cancelled_open_preserves_reused_directory(tmp_path, monkeypatch):
    archive = make_archive(tmp_path / "Song.zip")
    extracted = extract_chart_archive(archive)
    db = library.LevelLibraryDB(tmp_path / "library.json")
    entry = db.upsert(LevelInfo(song="Keep"), archive, {"folder": str(tmp_path)})
    db.save()
    before = db.path.read_bytes()
    worker = workers.ChartArchiveWorker(str(db.path), str(archive), expected_entry=entry)
    result = outcomes(worker)
    original = workers.extract_chart_archive

    def extract(*args, **kwargs):
        value = original(*args, **kwargs)
        assert value.reused
        worker.cancel()
        return value

    monkeypatch.setattr(workers, "extract_chart_archive", extract)
    worker.run()
    assert result[0][0] == "cancelled"
    assert extracted.main_path.exists()
    assert db.path.read_bytes() == before


@pytest.mark.parametrize("change", ["before", "during"])
def test_open_rejects_concurrent_entry_change(tmp_path, monkeypatch, change):
    archive = make_archive(tmp_path / "Song.zip")
    db = library.LevelLibraryDB(tmp_path / "library.json")
    entry = db.upsert(LevelInfo(song="Keep"), archive, {"folder": str(tmp_path)})
    db.save()
    worker = workers.ChartArchiveWorker(str(db.path), str(archive), expected_entry=deepcopy(entry))
    result = outcomes(worker)

    def modify():
        other = library.LevelLibraryDB(db.path)
        other.get(entry["key"])["song"] = "Concurrent"
        other.save()

    if change == "before":
        modify()
    else:
        original = workers.extract_chart_archive

        def extract(*args, **kwargs):
            value = original(*args, **kwargs)
            modify()
            return value

        monkeypatch.setattr(workers, "extract_chart_archive", extract)
    worker.run()
    assert result[0][0] == "failed"
    assert library.LevelLibraryDB(db.path).get(entry["key"])["song"] == "Concurrent"
    assert not archive.with_suffix("").exists()


@pytest.mark.parametrize("kind", ["zip", "json", "corrupt"])
def test_ard_organizer_uses_container_identity_and_preserves_bytes(tmp_path, kind):
    from adofai_publisher import level_organizer as organizer

    root = tmp_path / "levels"
    archive = root / "Incoming" / "Song.ard"
    if kind == "zip":
        make_archive(archive)
    else:
        archive.parent.mkdir(parents=True)
        archive.write_bytes(b"PK\x03\x04truncated" if kind == "corrupt" else json.dumps({
            "angleData": [0, 90], "settings": {"song": "Plain"},
        }).encode())
    sibling = archive.parent / "keep.txt"
    sibling.write_text("synthetic sibling")
    before = archive.read_bytes()
    db = library.LevelLibraryDB(tmp_path / "library.json")
    db.upsert(LevelInfo(song="Song", difficulty="P10"), archive, {
        "folder": str(archive.parent), "category": "P", "band": "P10",
    })
    db.save()
    plan = organizer.build_organize_plan(db, root)
    item = plan.items[0]
    if kind == "corrupt":
        assert item.unit_type == "archive"
        assert item.status == "conflict"
        assert "压缩包损坏" in item.message
        assert archive.read_bytes() == before
        return
    assert item.unit_type == ("archive" if kind == "zip" else "directory")
    result = organizer.apply_organize_plan(db, plan, tmp_path / "history")
    assert (result.moved, result.failed) == (1, 0), result.errors
    assert sibling.exists() is (kind == "zip")
    assert Path(item.target_path).read_bytes() == before
    undone = organizer.undo_last_organize(db, tmp_path / "history")
    assert (undone.moved, undone.failed) == (1, 0), undone.errors
    assert archive.read_bytes() == before
    assert sibling.read_text() == "synthetic sibling"
