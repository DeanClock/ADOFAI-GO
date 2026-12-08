"""公测收敛的合成存储故障回归；不读取日用资料。"""
from copy import deepcopy
import errno
import json
import os
from pathlib import Path
import subprocess

import pytest

from adofai_publisher.histdb import HistoryDB
from adofai_publisher.level_library import LevelLibraryDB
from adofai_publisher.models import Draft
from adofai_publisher import wizard_state as state
from adofai_publisher import level_organizer as organizer


@pytest.mark.parametrize("operation", ["add", "update", "delete", "clear"])
@pytest.mark.parametrize("fault", ["replace", "disk_full"])
def test_history_failure_rolls_back_and_next_commit_does_not_include_failure(tmp_path, monkeypatch, operation, fault):
    db = HistoryDB(tmp_path / "records.json")
    record = db.add({"song": "healthy"})
    before = deepcopy(db.all())
    original = db.path.read_bytes()
    real_write, real_replace = Path.write_text, Path.replace

    def fail_write(path, *args, **kwargs):
        if path.name.endswith(".tmp"):
            path.write_bytes(b"partial")
            raise OSError(errno.ENOSPC, "synthetic disk full")
        return real_write(path, *args, **kwargs)

    def fail_replace(path, target):
        if Path(target) == db.path:
            raise PermissionError("synthetic sharing violation")
        return real_replace(path, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace" if fault == "replace" else "write_text",
                      fail_replace if fault == "replace" else fail_write)
        with pytest.raises(OSError):
            if operation == "add":
                db.add({"song": "must not leak"})
            elif operation == "update":
                db.update(record["id"], {"song": "must not leak"})
            elif operation == "delete":
                db.delete(record["id"])
            else:
                db.clear()
    assert db.all() == before
    assert db.get(record["id"]) is record
    assert db.path.read_bytes() == original
    assert not list(tmp_path.glob("*.tmp"))
    db.add({"song": "next healthy"})
    assert {r["song"] for r in HistoryDB(db.path).all()} == {"healthy", "next healthy"}


@pytest.mark.parametrize("payload", [b'{"records":[', b'null', b'{"records":[{},null]}', b'\xff'])
def test_history_original_is_preserved_before_new_save_and_restart(tmp_path, payload):
    path = tmp_path / "records.json"
    path.write_bytes(payload)
    db = HistoryDB(path)
    assert db.recovery_error
    db.add({"song": "new"})
    backup = Path(db.recovery_backup_path)
    assert backup.read_bytes() == payload
    assert any(row.get("song") == "new" for row in HistoryDB(path).all())


@pytest.mark.parametrize("kind", ["history", "draft"])
def test_recovery_backup_failure_never_overwrites_original(tmp_path, monkeypatch, kind):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    path = tmp_path / ("records.json" if kind == "history" else "draft.json")
    payload = b'{"recoverable":'
    path.write_bytes(payload)
    db = HistoryDB(path) if kind == "history" else None
    if kind == "draft":
        assert state.load_draft() is None
    real_open = Path.open

    def fail_backup(path, mode="r", *args, **kwargs):
        if ".recovery-" in path.name:
            raise OSError(errno.ENOSPC, "synthetic backup disk full")
        return real_open(path, mode, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", fail_backup)
        with pytest.raises(OSError):
            db.add({"song": "new"}) if db else state.save_draft(Draft(title="new"))
    assert path.read_bytes() == payload
    if db:
        assert db.all() == []
        db.add({"song": "new"})
    else:
        state.save_draft(Draft(title="new"))
    assert any(p.read_bytes() == payload for p in tmp_path.glob("*.bak"))


@pytest.mark.parametrize("kind", ["history", "draft", "library"])
def test_read_permission_error_stays_protected_even_after_read_recovers(tmp_path, monkeypatch, kind):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    path = tmp_path / {"history": "records.json", "draft": "draft.json", "library": "level_library.json"}[kind]
    payload = b'{"entries":{}}' if kind == "library" else b'{"title":"healthy","records":[]}'
    path.write_bytes(payload)
    original_bytes, original_text = Path.read_bytes, Path.read_text

    def fail_bytes(target, *args, **kwargs):
        if target == path:
            raise PermissionError("synthetic read denied")
        return original_bytes(target, *args, **kwargs)

    def fail_text(target, *args, **kwargs):
        if target == path:
            raise PermissionError("synthetic read denied")
        return original_text(target, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", fail_bytes)
        patch.setattr(Path, "read_text", fail_text)
        db = HistoryDB(path) if kind == "history" else LevelLibraryDB(path) if kind == "library" else None
        if kind == "draft":
            assert state.load_draft() is None
    with pytest.raises((OSError, ValueError)):
        db.save() if db else state.save_draft(Draft(title="new"))
    assert path.read_bytes() == payload


@pytest.mark.parametrize("field,value", [("speed", float("nan")), ("speed", float("inf")),
    ("judgements", {"perfect": float("inf")}), ("tags", "broken"),
    ("title", []), ("title", None), ("judgements", {"perfect": [1]}),
    ("review_judgements", {"perfect": "bad"}), ("level", {"duration_ms": float("inf")}),
    ("level", {"bpm": "bad"}), ("level", {"vfxers": [None]})])
def test_bad_draft_fields_restore_safely_and_original_survives_autosave(tmp_path, monkeypatch, field, value):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    payload = Draft(title="healthy title before field damage").to_dict()
    payload[field] = value
    path = tmp_path / "draft.json"
    original = json.dumps(payload).encode("utf-8")
    path.write_bytes(original)
    assert state.load_draft() is None
    assert state.draft_recovery_info()["protected"]
    assert path.read_bytes() == original
    state.save_draft(Draft(title="fresh"))
    info = state.draft_recovery_info()
    assert not info["protected"]
    assert Path(info["backup_path"]).read_bytes() == original
    assert state.load_draft().title == "fresh"
    state.save_draft(Draft(title="second save"))
    assert state.load_draft().title == "second save"


@pytest.mark.parametrize("payload", [{}, {"entries": []}, {"entries": None},
    {"entries": {"bad": []}}, {"entries": {}, "collections": [{}]}])
def test_invalid_library_refuses_save_even_when_source_removed_until_valid_reload(tmp_path, payload):
    path = tmp_path / "library.json"
    original = json.dumps(payload).encode("utf-8")
    path.write_bytes(original)
    db = LevelLibraryDB(path)
    assert db.recovery_error
    with pytest.raises(ValueError):
        db.save()
    assert path.read_bytes() == original
    path.unlink()
    with pytest.raises(ValueError):
        db.save()
    path.write_text('{"schema_version":4,"entries":{}}', encoding="utf-8")
    db.load()
    db.save()
    assert not db.recovery_error


def _chart(folder, song="Synthetic"):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "level.adofai"
    path.write_text(json.dumps({"angleData": [0, 90], "settings": {
        "song": song, "artist": "Synthetic", "author": "Synthetic", "bpm": 120,
    }}), encoding="utf-8")
    return path


@pytest.mark.skipif(os.name != "nt", reason="Windows reparse boundary")
@pytest.mark.parametrize("root_kind", ["junction_root", "junction_ancestor"])
def test_scan_refuses_junction_root_or_ancestor_before_any_parse(tmp_path, monkeypatch, root_kind):
    target = tmp_path / "target"
    chart = _chart(target / "child" / "grandchild")
    before = chart.read_bytes()
    link = tmp_path / "junction"
    created = subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(link), str(target)],
                             capture_output=True, timeout=10)
    assert created.returncode == 0
    monkeypatch.setattr("adofai_publisher.level_library.parse_ard",
                        lambda *a, **kw: pytest.fail("must reject before parsing"))
    real_lstat = Path.lstat

    def guarded_lstat(path, *args, **kwargs):
        if path != link and path.is_relative_to(link):
            pytest.fail("ancestor junction must be rejected before accessing its descendants")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", guarded_lstat)
    try:
        db = LevelLibraryDB(tmp_path / "library.json")
        result = db.scan(link if root_kind == "junction_root" else link / "child" / "grandchild")
        assert not result
        assert not db.all()
        assert result.scan_errors
    finally:
        link.rmdir()
    assert chart.read_bytes() == before


def test_scan_local_directory_error_keeps_other_valid_charts(tmp_path, monkeypatch):
    root = tmp_path / "root"
    chart = _chart(root / "healthy")
    before = chart.read_bytes()
    broken = root / "unreadable"
    broken.mkdir()
    real_scandir = os.scandir

    def fail_one(path):
        if Path(path) == broken:
            raise PermissionError("synthetic inaccessible directory")
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", fail_one)
    db = LevelLibraryDB(tmp_path / "library.json")
    result = db.scan(root)
    assert len(result) == 1
    assert result.failed_count == 1
    assert result.scan_errors
    assert chart.read_bytes() == before


@pytest.mark.parametrize("template", ["{song.nonexistent}", "{song[0]}", "{unknown}",
                                      "{0}", "{}", "{song!q}", "{song", "{song:04d}"])
def test_template_validation_reports_errors_without_losing_rendered_fallback(template):
    assert state.validate_copy_template(template)
    assert isinstance(state.render_text(template, {"song": "Synthetic"}), str)


@pytest.mark.parametrize("template", ["{song} / {accuracy} / {perfect}", "{{song}} {speed}",
                                      "{song!s:>20}", "{song:{unknown}}"])
def test_template_supported_syntax_and_missing_field_compatibility(template):
    assert state.validate_copy_template(template) is None
    assert isinstance(state.render_text(template, {"song": "Synthetic"}), str)
    assert state.render_text("{song}/{unknown}", {"song": "Synthetic"}) == "Synthetic/"


@pytest.mark.parametrize("kind", ["history", "draft"])
def test_backup_then_replace_failure_preserves_original_and_retry_state(tmp_path, monkeypatch, kind):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    path = tmp_path / ("records.json" if kind == "history" else "draft.json")
    original = b'{"recoverable":'
    path.write_bytes(original)
    db = HistoryDB(path) if kind == "history" else None
    if kind == "draft":
        state.load_draft()
    real_replace = Path.replace

    def fail_final(source, target):
        if Path(target) == path:
            raise PermissionError("synthetic final replacement rejected")
        return real_replace(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", fail_final)
        with pytest.raises(PermissionError, match="final replacement"):
            db.add({"song": "new"}) if db else state.save_draft(Draft(title="new"))
    assert path.read_bytes() == original
    assert any(p.read_bytes() == original for p in tmp_path.glob("*.bak"))
    assert db.recovery_error if db else state.draft_recovery_info()["protected"]
    db.add({"song": "new"}) if db else state.save_draft(Draft(title="new"))
    assert path.read_bytes() != original
    assert any(p.read_bytes() == original for p in tmp_path.glob("*.bak"))


@pytest.mark.parametrize("kind", ["history", "draft", "library"])
def test_cleanup_failure_does_not_hide_original_write_error(tmp_path, monkeypatch, kind):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    path = tmp_path / {"history": "records.json", "draft": "draft.json", "library": "level_library.json"}[kind]
    db = HistoryDB(path) if kind == "history" else LevelLibraryDB(path) if kind == "library" else None
    real_replace, real_unlink = Path.replace, Path.unlink

    def fail_final(source, target):
        if Path(target) == path:
            raise PermissionError("original replacement error")
        return real_replace(source, target)

    def fail_cleanup(source, *args, **kwargs):
        if source.name.endswith(".tmp"):
            raise OSError("later cleanup error")
        return real_unlink(source, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", fail_final)
        patch.setattr(Path, "unlink", fail_cleanup)
        with pytest.raises(PermissionError, match="original replacement error"):
            db.save() if db else state.save_draft(Draft(title="new"))


def test_history_nested_input_is_owned_by_committed_record(tmp_path):
    db = HistoryDB(tmp_path / "records.json")
    payload = {"song": "healthy", "judgements": {"perfect": 1}}
    record = db.add(payload)
    payload["judgements"]["perfect"] = 100
    assert record["judgements"]["perfect"] == 1
    values = {"judgements": {"perfect": 2}}
    db.update(record["id"], values)
    values["judgements"]["perfect"] = 100
    assert db.get(record["id"])["judgements"]["perfect"] == 2
    assert HistoryDB(db.path).get(record["id"])["judgements"]["perfect"] == 2


@pytest.mark.parametrize("bad_time", [None, [], 123])
def test_history_bad_times_recover_rows_and_preserve_original_before_rewrite(tmp_path, bad_time):
    path = tmp_path / "records.json"
    payload = [{"song": "healthy", "created_at": "2026-01-01"},
               {"song": "bad time only", "created_at": bad_time}]
    original = json.dumps(payload).encode("utf-8")
    path.write_bytes(original)
    db = HistoryDB(path)
    assert {r["song"] for r in db.all()} == {"healthy", "bad time only"}
    assert db.recovery_error
    db.add({"song": "new"})
    assert Path(db.recovery_backup_path).read_bytes() == original
    assert len(HistoryDB(path).all()) == 3


@pytest.mark.parametrize("bad_status", [[], {}, 123])
def test_bad_manifest_status_cannot_block_older_recoverable_manifest(tmp_path, bad_status):
    history = tmp_path / "history"
    history.mkdir()
    valid = history / "organize-20260101.json"
    valid.write_text(json.dumps({"items": [{"status": "moved", "key": "synthetic"}]}), encoding="utf-8")
    broken = history / "organize-99999999.json"
    broken.write_text(json.dumps({"items": [{"status": bad_status}]}), encoding="utf-8")
    before = {p.name: p.read_bytes() for p in history.iterdir()}
    assert organizer.latest_manifest(history) == valid
    assert any(row["path"] == str(valid) and row["can_undo"] for row in organizer.list_organize_manifests(history))
    assert {p.name: p.read_bytes() for p in history.iterdir()} == before


@pytest.mark.parametrize("kind", ["history", "draft"])
def test_changed_recovery_source_is_never_replaced_from_stale_state(tmp_path, monkeypatch, kind):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    path = tmp_path / ("records.json" if kind == "history" else "draft.json")
    path.write_bytes(b'{"old damaged":')
    db = HistoryDB(path) if kind == "history" else None
    if kind == "draft":
        state.load_draft()
    changed = b'{"different recoverable source":'
    path.write_bytes(changed)
    with pytest.raises(OSError, match="变化"):
        db.add({"song": "new"}) if db else state.save_draft(Draft(title="new"))
    assert path.read_bytes() == changed


@pytest.mark.parametrize("damaged", [False, True])
def test_clear_draft_delete_failure_propagates_and_preserves_original(tmp_path, monkeypatch, damaged):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    path = tmp_path / "draft.json"
    original = b'{"recoverable":' if damaged else json.dumps(Draft(title="Synthetic retained draft").to_dict()).encode("utf-8")
    path.write_bytes(original)
    real_unlink = Path.unlink

    def refuse_draft_delete(target, *args, **kwargs):
        if target == path:
            raise PermissionError("synthetic draft delete refused")
        return real_unlink(target, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", refuse_draft_delete)
        with pytest.raises(PermissionError, match="draft delete refused"):
            state.clear_draft()
    assert path.read_bytes() == original
    if damaged:
        assert any(backup.read_bytes() == original for backup in tmp_path.glob("*.bak"))
    else:
        assert state.load_draft().title == "Synthetic retained draft"
