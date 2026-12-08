"""Pre-beta storage fault injection; all files are synthetic pytest temp files."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import errno
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading

import pytest

from adofai_publisher.level_library import LevelLibraryDB, LibraryConflictError
from adofai_publisher import level_organizer as organizer
from adofai_publisher.models import LevelInfo


def _chart(folder, song="Synthetic 曲目"):
    folder.mkdir(parents=True, exist_ok=True)
    chart = folder / "level.adofai"
    chart.write_text(json.dumps({"angleData": [0, 90, 180], "settings": {
        "song": song, "artist": "Synthetic", "author": "Tester", "bpm": 120,
    }}, ensure_ascii=False), encoding="utf-8")
    (folder / "audio.ogg").write_bytes(b"synthetic audio\x00\x01")
    return chart


def _content(root):
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("fault", ["disk_full", "sharing_violation"])
def test_db_atomic_write_failure_preserves_disk_and_retryable_local_delta(tmp_path, monkeypatch, fault):
    db = LevelLibraryDB(tmp_path / "library.json")
    chart = _chart(tmp_path / "图谱 ＆ Unicode")
    db.upsert(LevelInfo(tuf_id=71001, song="Synthetic"), chart)
    db.save()
    disk_before = db.path.read_bytes()
    files_before = _content(chart.parent)
    baseline_before = deepcopy(db._baseline_entries)
    db.get("tuf:71001")["review_note"] = "retry me"
    real_write = Path.write_text
    real_replace = Path.replace

    def fail_write(path, *args, **kwargs):
        if path.parent == db.path.parent and path.name.endswith(".tmp"):
            path.write_bytes(b"partial write")
            raise OSError(errno.ENOSPC, "synthetic full disk")
        return real_write(path, *args, **kwargs)

    def fail_replace(path, target):
        if Path(target) == db.path:
            raise PermissionError(13, "synthetic sharing violation")
        return real_replace(path, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "write_text" if fault == "disk_full" else "replace",
                      fail_write if fault == "disk_full" else fail_replace)
        with pytest.raises(OSError):
            db.save()
    assert db.path.read_bytes() == disk_before
    assert db._baseline_entries == baseline_before
    assert db.get("tuf:71001")["review_note"] == "retry me"
    assert _content(chart.parent) == files_before
    assert not list(tmp_path.glob("library.json.*.tmp"))
    db.save()
    assert LevelLibraryDB(db.path).get("tuf:71001")["review_note"] == "retry me"


def test_eight_thread_snapshots_merge_disjoint_commits_without_byte_changes(tmp_path):
    db_path = tmp_path / "library.json"
    LevelLibraryDB(db_path).save()
    charts = [_chart(tmp_path / f"合成谱面 {n}") for n in range(8)]
    content_before = [_content(chart.parent) for chart in charts]
    barrier = threading.Barrier(8)

    def commit(n):
        db = LevelLibraryDB(db_path)
        db.upsert(LevelInfo(tuf_id=72000 + n, song=f"Synthetic {n}"), charts[n])
        barrier.wait(timeout=10)
        db.save()

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(commit, range(8)))
    assert {r["tuf_id"] for r in LevelLibraryDB(db_path).all()} == set(range(72000, 72008))
    assert [_content(chart.parent) for chart in charts] == content_before


def test_stale_same_entry_batch_conflict_is_atomic_including_unrelated_addition(tmp_path):
    path = tmp_path / "library.json"
    first = LevelLibraryDB(path)
    chart = _chart(tmp_path / "chart")
    first.upsert(LevelInfo(tuf_id=73001, song="Synthetic"), chart)
    first.save()
    stale = LevelLibraryDB(path)
    first.get("tuf:73001")["review_note"] = "new owner"
    first.save()
    before = path.read_bytes()
    stale.get("tuf:73001")["review_note"] = "stale edit"
    stale.upsert(LevelInfo(tuf_id=73002, song="Unrelated"), tmp_path / "absent.adofai")
    with pytest.raises(LibraryConflictError):
        stale.save()
    assert path.read_bytes() == before
    assert LevelLibraryDB(path).get("tuf:73002") is None
    assert chart.read_bytes()


@pytest.mark.skipif(os.name != "nt", reason="Windows directory junction")
def test_scan_does_not_follow_junction_outside_selected_root(tmp_path):
    root = tmp_path / "selected"
    root.mkdir()
    outside = tmp_path / "outside-selected-root"
    _chart(outside, "Outside synthetic only")
    before = _content(outside)
    junction = root / "junction"
    created = subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(junction), str(outside)],
                             capture_output=True, timeout=10)
    if created.returncode:
        pytest.skip("This host cannot create a synthetic junction")
    assert junction.lstat().st_file_attributes & 0x400
    db = LevelLibraryDB(tmp_path / "library.json")
    result = db.scan(root)
    assert _content(outside) == before
    assert not result, "Scanning selected root followed a junction and indexed outside content"
    assert not db.all()


@pytest.mark.skipif(os.name != "nt", reason="Windows directory junction")
def test_cyclic_junction_does_not_abort_scan_of_valid_synthetic_chart(tmp_path):
    root = tmp_path / "selected"
    chart = _chart(root, "Valid synthetic before cycle")
    original = chart.read_bytes()
    link = root / "cycle"
    created = subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(link), str(root)],
                             capture_output=True, timeout=10)
    if created.returncode:
        pytest.skip("This host cannot create a synthetic junction")
    code = (
        "import json,sys;from adofai_publisher.level_library import LevelLibraryDB;"
        "db=LevelLibraryDB(sys.argv[2]);r=db.scan(sys.argv[1]);"
        "print(json.dumps({'count':len(r)}))"
    )
    try:
        completed = subprocess.run([sys.executable, "-c", code, str(root),
                                    str(tmp_path / "library.json")],
                                   capture_output=True, text=True, encoding="utf-8", timeout=10)
    finally:
        # Remove this test's junction itself, never recursively touch its target.
        link.rmdir()
    assert chart.read_bytes() == original
    assert completed.returncode == 0, completed.stderr[-500:]
    assert json.loads(completed.stdout)["count"] == 1


@pytest.mark.parametrize("payload", [b'{"entries":', b'[]', b'{"schema_version":4,"entries":[]}'])
def test_bad_library_json_is_not_clobbered_by_next_save(tmp_path, payload):
    path = tmp_path / "library.json"
    path.write_bytes(payload)
    db = LevelLibraryDB(path)
    chart = _chart(tmp_path / "synthetic")
    before_chart = chart.read_bytes()
    db.upsert(LevelInfo(tuf_id=74001, song="Synthetic"), chart)
    with pytest.raises(ValueError):
        db.save()
    assert path.read_bytes() == payload
    assert chart.read_bytes() == before_chart


@pytest.mark.parametrize("payload", [b'{}', b'{"entries":[]}', b'{"entries":null}'])
def test_invalid_legacy_library_does_not_abort_loading_or_mutate_original(tmp_path, payload):
    path = tmp_path / "library.json"
    path.write_bytes(payload)
    try:
        db = LevelLibraryDB(path)
    finally:
        assert path.read_bytes() == payload
    assert not db.all()


@pytest.mark.parametrize("reader", ["list", "latest"])
@pytest.mark.parametrize("bad_payload", [[], None, "broken object"])
def test_malformed_history_root_cannot_hide_other_recoverable_history(tmp_path, reader, bad_payload):
    history = tmp_path / "history"
    root = tmp_path / "levels"
    chart = _chart(root / "Incoming" / "Valid", "Valid synthetic history")
    db = LevelLibraryDB(tmp_path / "library.json")
    db.upsert(LevelInfo(tuf_id=75001, song="Valid synthetic history", difficulty="P10"),
              chart, {"folder": str(chart.parent), "category": "P", "band": "P10"})
    db.save()
    result = organizer.apply_organize_plan(db, organizer.build_organize_plan(db, root), history)
    assert (result.moved, result.failed) == (1, 0)
    valid = Path(result.manifest_path)
    content_before = _content(root)
    library_before = db.path.read_bytes()
    bad = history / "organize-99999999-000000.json"
    bad.write_text(json.dumps(bad_payload), encoding="utf-8")
    before = {p.name: p.read_bytes() for p in history.iterdir()}
    try:
        if reader == "list":
            records = organizer.list_organize_manifests(history)
            assert [row["path"] for row in records] == [str(valid)]
        else:
            assert organizer.latest_manifest(history) == valid
    finally:
        assert {p.name: p.read_bytes() for p in history.iterdir()} == before
        assert _content(root) == content_before
        assert db.path.read_bytes() == library_before
