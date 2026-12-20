import errno
import hashlib
import json
import threading
import zipfile
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from adofai_publisher import level_organizer as organizer
from adofai_publisher.level_library import LevelLibraryDB
from adofai_publisher.models import LevelInfo


class Interrupted(BaseException):
    pass


@pytest.mark.parametrize("code, failures, attempts", [(5, 1, 2), (32, 2, 3), (33, 9, 4), (87, 1, 1)])
def test_manifest_replace_retry_is_bounded(tmp_path, monkeypatch, code, failures, attempts):
    path = tmp_path / "manifest.json"
    path.write_text("{}", encoding="utf-8")
    original = Path.replace
    calls = []

    def replace(source, target):
        calls.append(target)
        assert path.read_text(encoding="utf-8") == "{}"
        if len(calls) <= failures:
            error = PermissionError("synthetic lock")
            error.winerror = code
            raise error
        return original(source, target)

    monkeypatch.setattr(Path, "replace", replace)
    if failures >= attempts:
        with pytest.raises(PermissionError, match="synthetic lock"):
            organizer._write_json(path, {"ok": True})
        assert path.read_text(encoding="utf-8") == "{}"
    else:
        organizer._write_json(path, {"ok": True})
        assert json.loads(path.read_text(encoding="utf-8")) == {"ok": True}
    assert calls == [path] * attempts


@pytest.mark.parametrize("changed", ["source", "target", "new_target"])
def test_manifest_retry_stops_on_change(tmp_path, monkeypatch, changed):
    path = tmp_path / "manifest.json"
    if changed != "new_target":
        path.write_text("{}", encoding="utf-8")
    calls = []

    def replace(source, target):
        calls.append(target)
        (source if changed == "source" else target).write_bytes(b"other")
        error = PermissionError("synthetic lock")
        error.winerror = 5
        raise error

    monkeypatch.setattr(Path, "replace", replace)
    with pytest.raises(PermissionError, match="synthetic lock"):
        organizer._write_json(path, {"ok": True})
    assert calls == [path]
    assert path.read_bytes() == (b"{}" if changed == "source" else b"other")


def add_archive(db, root, relative="Incoming/Song.zip", song="Song", tuf_id=None):
    archive = root / relative
    archive.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive, "w") as package:
        package.writestr("level.adofai", json.dumps({"angleData": [0, 90], "settings": {
            "song": song, "artist": "Synthetic", "author": "Tester", "bpm": 120,
        }}))
        package.writestr("audio.ogg", b"synthetic audio")
    entry = db.upsert(LevelInfo(song=song, tuf_id=tuf_id, difficulty="P10"), archive,
                      {"folder": str(archive.parent), "category": "P", "band": "P10"})
    return archive, entry


def add_directory(db, root, relative, song="Folder"):
    folder = root / relative
    folder.mkdir(parents=True, exist_ok=True)
    chart = folder / "level.adofai"
    chart.write_text(json.dumps({"angleData": [0, 90], "settings": {"song": song}}), encoding="utf-8")
    entry = db.upsert(LevelInfo(song=song, difficulty="G2"), chart,
                      {"folder": str(folder), "category": "G", "band": "G2"})
    return folder, entry


def setup_archive(tmp_path):
    root = tmp_path / "levels"
    db = LevelLibraryDB(tmp_path / "library.json")
    archive, entry = add_archive(db, root)
    db.save()
    return db, root, archive, entry["key"], tmp_path / "history"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def force_cross_volume(monkeypatch, source, target):
    rename = Path.rename

    def hooked(path, destination):
        if (path, Path(destination)) in ((source, target), (target, source)):
            raise OSError(errno.EXDEV, "synthetic cross-volume rename")
        return rename(path, destination)

    monkeypatch.setattr(Path, "rename", hooked)


@pytest.mark.parametrize("suffix", [".zip", ".adozip"])
def test_archives_move_individually_from_shared_root_and_independent_parents(tmp_path, suffix):
    root = tmp_path / "levels"
    db = LevelLibraryDB(tmp_path / "library.json")
    sources = [add_archive(db, root, relative + suffix, song)[0] for relative, song in [
        ("Shared/One", "One"), ("Shared/Two", "Two"), ("Root", "Root"),
        ("Independent/Three", "Three"),
    ]]
    folder, _entry = add_directory(db, root, "Shared/Extracted", "Extracted")
    keep = root / "Shared" / "keep.bin"
    keep.write_bytes(b"unindexed data stays")
    expected = {str(path): digest(path) for path in sources}
    db.save()
    plan = organizer.build_organize_plan(db, root)
    assert plan.counts()["move"] == 5
    result = organizer.apply_organize_plan(db, plan, tmp_path / "history")
    assert (result.moved, result.failed) == (5, 0), result.errors
    for item in plan.items:
        if item.unit_type == "archive":
            assert digest(Path(item.target_path)) == expected[item.source_path]
            assert list(Path(item.target_folder).iterdir()) == [Path(item.target_path)]
            assert not Path(item.source_path).exists()
    assert keep.read_bytes() == b"unindexed data stays"
    undone = organizer.undo_manifest(LevelLibraryDB(db.path), result.manifest_path, tmp_path / "history")
    assert (undone.moved, undone.failed) == (5, 0), undone.errors
    assert folder.is_dir()
    assert all(digest(path) == expected[str(path)] for path in sources)
    assert keep.read_bytes() == b"unindexed data stays"
    for item in plan.move_items:
        assert not Path(item.target_folder).exists()


@pytest.mark.parametrize("child_kind", ["directory", "archive", "skip", "same"])
def test_directory_ancestor_cannot_carry_any_other_library_entry(tmp_path, child_kind):
    root = tmp_path / "levels"
    db = LevelLibraryDB(tmp_path / "library.json")
    parent_relative = "G" if child_kind == "same" else "Incoming/Parent"
    parent, entry = add_directory(db, root, parent_relative, "Parent")
    entry["category"] = "P"
    entry["band"] = "P10"
    if child_kind == "archive":
        add_archive(db, root, "Incoming/Parent/child.zip", "Child")
    elif child_kind == "skip":
        child = parent / "Missing" / "missing.adofai"
        db.upsert(LevelInfo(song="Missing"), child, {"folder": str(child.parent)})
    else:
        child_relative = "G/G2/Child" if child_kind == "same" else "Incoming/Parent/Child"
        _folder, child = add_directory(db, root, child_relative, "Child")
    db.save()
    plan = organizer.build_organize_plan(db, root)
    own = next(item for item in plan.items if item.key == entry["key"])
    assert own.status == "conflict"
    own.status = "move"
    result = organizer.apply_organize_plan(db, plan, tmp_path / "history", {entry["key"]})
    assert (result.moved, result.failed) == (0, 1)
    assert parent.is_dir()


@pytest.mark.parametrize("tamper", ["path", "unit", "content", "new_child", "new_target", "target_overlap"])
def test_apply_rechecks_stale_or_forged_archive_plans(tmp_path, tamper):
    db, root, archive, key, history = setup_archive(tmp_path)
    plan = organizer.build_organize_plan(db, root)
    item = plan.move_items[0]
    original = archive.read_bytes()
    if tamper == "path":
        item.target_folder = str(root / "Elsewhere")
        item.target_path = str(root / "Elsewhere" / archive.name)
    elif tamper == "unit":
        item.unit_type = "directory"
    elif tamper == "content":
        archive.write_bytes(original + b"changed")
    elif tamper == "new_child":
        db.upsert(LevelInfo(song="Same file"), archive,
                  {"folder": str(archive.parent), "key": "unused"})
        add_directory(db, root, "Incoming", "Ancestor")
    elif tamper == "new_target":
        target = Path(item.target_folder)
        target.mkdir(parents=True)
        (target / "keep.bin").write_bytes(b"keep")
    else:
        other = db.upsert(LevelInfo(song="Missing target descendant"),
                          Path(item.target_folder) / "Missing" / "level.adofai",
                          {"folder": str(Path(item.target_folder) / "Missing")})
        assert other
    db.save()
    result = organizer.apply_organize_plan(db, plan, history)
    assert (result.moved, result.failed) == (0, 1)
    assert archive.is_file()


def test_target_directories_cannot_overlap_even_when_missing(tmp_path, monkeypatch):
    root = tmp_path / "levels"
    db = LevelLibraryDB(tmp_path / "library.json")
    add_archive(db, root, "Incoming/One.zip", "One")
    add_archive(db, root, "Incoming/Two.zip", "Child")
    monkeypatch.setattr(organizer, "target_chart_folder",
                        lambda root, level, *_args: root / "Planned" if level.song == "One"
                        else root / "Planned" / "Child")
    plan = organizer.build_organize_plan(db, root)
    assert plan.counts()["conflict"] == 2


@pytest.mark.parametrize("phase", ["apply", "undo"])
@pytest.mark.parametrize("cross_volume", [False, True])
@pytest.mark.parametrize("exception", [Interrupted, OSError])
def test_archive_index_save_failure_can_be_undone_after_reload(tmp_path, monkeypatch, phase, cross_volume, exception):
    db, root, source, key, history = setup_archive(tmp_path)
    target = root / "P" / "P10" / "Song" / source.name
    expected = digest(source)
    if cross_volume:
        force_cross_volume(monkeypatch, source, target)
    if phase == "undo":
        applied = organizer.apply_organize_plan(db, organizer.build_organize_plan(db, root), history)
        assert applied.failed == 0, applied.errors
    with monkeypatch.context() as patch:
        patch.setattr(db, "save", lambda: (_ for _ in ()).throw(exception("index save")))
        try:
            if phase == "apply":
                organizer.apply_organize_plan(db, organizer.build_organize_plan(db, root), history)
            else:
                organizer.undo_last_organize(db, history)
        except Interrupted:
            pass
    manifest = next(history.glob("organize-*.json"))
    recovered = organizer.undo_manifest(LevelLibraryDB(db.path), manifest, history)
    assert recovered.failed == 0, recovered.errors
    assert digest(source) == expected
    assert not target.exists()
    assert LevelLibraryDB(db.path).get(key)["path"] == str(source)


COPY_WINDOWS = ["intent_after", "stage_id_before", "stage_id_after", "copy_partial",
                "copy_finished", "ready_before", "ready_after", "publish_before", "publish_after",
                "published_before", "published_after", "index_before", "index_after",
                "retire_before", "retire_after", "cleanup_before", "cleanup_after",
                "complete_before", "complete_after", "settled_before", "settled_after"]


def inject_window(patch, db, window, exception):
    fired = []
    write = organizer._write_json
    rename = Path.rename
    unlink = Path.unlink
    copy = organizer.shutil.copyfileobj
    save = db.save

    def stop(label):
        if label == window and not fired:
            fired.append(label)
            raise exception("synthetic " + label)

    def write_hook(path, payload):
        row = payload.get("items", [{}])[0]
        transfer = row.get("transfer") or {}
        if row.get("status") in {"moved", "undone"}:
            label = "settled"
        elif transfer.get("phase") == "copying":
            label = "stage_id" if transfer.get("stage_id") else "intent"
        else:
            label = transfer.get("phase", "")
        stop(label + "_before")
        write(path, payload)
        stop(label + "_after")

    def rename_hook(path, destination):
        label = "publish" if ".adofai-copy-" in path.name else (
            "retire" if ".adofai-retired-" in Path(destination).name else "")
        stop(label + "_before")
        result = rename(path, destination)
        stop(label + "_after")
        return result

    def unlink_hook(path, *args, **kwargs):
        label = "cleanup" if ".adofai-retired-" in path.name else ""
        stop(label + "_before")
        result = unlink(path, *args, **kwargs)
        stop(label + "_after")
        return result

    def copy_hook(source, target, *args, **kwargs):
        if window == "copy_partial":
            target.write(source.read(8))
            target.flush()
            stop("copy_partial")
        result = copy(source, target, *args, **kwargs)
        stop("copy_finished")
        return result

    def save_hook():
        stop("index_before")
        result = save()
        stop("index_after")
        return result

    patch.setattr(organizer, "_write_json", write_hook)
    patch.setattr(Path, "rename", rename_hook)
    patch.setattr(Path, "unlink", unlink_hook)
    patch.setattr(organizer.shutil, "copyfileobj", copy_hook)
    patch.setattr(db, "save", save_hook)
    return fired


@pytest.mark.parametrize("mode", ["apply", "undo"])
@pytest.mark.parametrize("exception", [Interrupted, OSError])
@pytest.mark.parametrize("window", COPY_WINDOWS)
def test_archive_cross_volume_fault_windows_keep_bytes_and_recover(tmp_path, monkeypatch, mode, exception, window):
    db, root, source, key, history = setup_archive(tmp_path)
    target = root / "P" / "P10" / "Song" / source.name
    expected = source.read_bytes()
    force_cross_volume(monkeypatch, source, target)
    if mode == "undo":
        applied = organizer.apply_organize_plan(db, organizer.build_organize_plan(db, root), history)
        assert applied.failed == 0, applied.errors
    with monkeypatch.context() as patch:
        fired = inject_window(patch, db, window, exception)
        try:
            if mode == "apply":
                organizer.apply_organize_plan(db, organizer.build_organize_plan(db, root), history)
            else:
                organizer.undo_last_organize(db, history)
        except (Interrupted, OSError):
            pass
        assert fired == [window]
    assert any(path.is_file() and path.read_bytes() == expected for path in root.rglob("*"))
    manifest = next(history.glob("organize-*.json"))
    recovered = organizer.undo_manifest(LevelLibraryDB(db.path), manifest, history)
    assert recovered.failed == 0, recovered.errors
    assert source.read_bytes() == expected
    assert not target.exists()
    assert LevelLibraryDB(db.path).get(key)["path"] == str(source)
    again = organizer.undo_manifest(LevelLibraryDB(db.path), manifest, history)
    assert (again.moved, again.failed) == (0, 0)


@pytest.mark.parametrize("event", ["before_identity", "after_identity", "unknown_added_file", "added_file"])
def test_archive_wrapper_interruption_or_new_user_files_are_retained(tmp_path, monkeypatch, event):
    db, root, source, key, history = setup_archive(tmp_path)
    plan = organizer.build_organize_plan(db, root)
    wrapper = Path(plan.move_items[0].target_folder)
    if event in {"before_identity", "unknown_added_file"}:
        mkdir = Path.mkdir

        def hooked(path, *args, **kwargs):
            result = mkdir(path, *args, **kwargs)
            if path == wrapper:
                raise Interrupted("wrapper created before identity journal")
            return result

        with monkeypatch.context() as patch:
            patch.setattr(Path, "mkdir", hooked)
            with pytest.raises(Interrupted):
                organizer.apply_organize_plan(db, plan, history)
    elif event == "after_identity":
        write = organizer._write_json

        def write_hook(path, payload):
            write(path, payload)
            if payload["items"][0].get("wrapper_identity"):
                raise Interrupted("wrapper identity committed")

        with monkeypatch.context() as patch:
            patch.setattr(organizer, "_write_json", write_hook)
            with pytest.raises(Interrupted):
                organizer.apply_organize_plan(db, plan, history)
    else:
        applied = organizer.apply_organize_plan(db, plan, history)
        assert applied.failed == 0
    if event in {"unknown_added_file", "added_file"}:
        (wrapper / "keep.txt").write_text("new user data", encoding="utf-8")
    manifest = next(history.glob("organize-*.json"))
    recovered = organizer.undo_manifest(LevelLibraryDB(db.path), manifest, history)
    assert recovered.failed == 0, recovered.errors
    assert source.is_file()
    if event == "after_identity":
        assert not wrapper.exists()
    else:
        assert wrapper.is_dir()
    if event in {"unknown_added_file", "added_file"}:
        assert (wrapper / "keep.txt").read_text(encoding="utf-8") == "new user data"


@pytest.mark.parametrize("tamper", ["source", "target", "stage", "wrapper", "restore_path"])
def test_archive_recovery_refuses_replaced_files_or_directories(tmp_path, monkeypatch, tamper):
    db, root, source, key, history = setup_archive(tmp_path)
    target = root / "P" / "P10" / "Song" / source.name
    force_cross_volume(monkeypatch, source, target)
    with monkeypatch.context() as patch:
        inject_window(patch, db, "published_after", Interrupted)
        with pytest.raises(Interrupted):
            organizer.apply_organize_plan(db, organizer.build_organize_plan(db, root), history)
    manifest = next(history.glob("organize-*.json"))
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    row = payload["items"][0]
    if tamper in {"source", "target"}:
        victim = source if tamper == "source" else target
        victim.write_bytes(b"new user content")
    elif tamper == "stage":
        stage, _retired = organizer._copy_paths(row["transfer"], source, target)
        stage.write_bytes(b"new user content")
    elif tamper == "wrapper":
        target.parent.rename(target.parent.with_name("saved-wrapper"))
        target.parent.mkdir()
        target.write_bytes(b"new user content")
    else:
        row["source_path"] = str(source.with_name("Different.zip"))
        manifest.write_text(json.dumps(payload), encoding="utf-8")
    result = organizer.undo_manifest(LevelLibraryDB(db.path), manifest, history)
    assert result.failed == 1
    assert target.is_file()
    assert source.exists()


def test_old_v2_directory_manifest_without_unit_type_is_still_supported(tmp_path):
    root = tmp_path / "levels"
    db = LevelLibraryDB(tmp_path / "library.json")
    folder, _entry = add_directory(db, root, "Incoming/Folder")
    db.save()
    applied = organizer.apply_organize_plan(db, organizer.build_organize_plan(db, root), tmp_path / "history")
    manifest = Path(applied.manifest_path)
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    payload["version"] = 2
    for row in payload["items"]:
        row.pop("unit_type")
        row.pop("source_identity")
    manifest.write_text(json.dumps(payload), encoding="utf-8")
    undone = organizer.undo_manifest(LevelLibraryDB(db.path), manifest, tmp_path / "history")
    assert (undone.moved, undone.failed) == (1, 0), undone.errors
    assert folder.is_dir()


def test_legacy_bound_folder_key_organizes_without_weakening_identity(tmp_path):
    root = tmp_path / "levels"
    db = LevelLibraryDB(tmp_path / "library.json")
    folder, entry = add_directory(db, root, "Incoming/Folder")
    key = entry["key"]
    entry["tuf_id"] = 1234
    db.save()
    plan = organizer.build_organize_plan(db, root)
    result = organizer.apply_organize_plan(db, plan, tmp_path / "history")
    assert (result.moved, result.failed) == (1, 0), result.errors
    assert LevelLibraryDB(db.path).get("tuf:1234")
    undone = organizer.undo_manifest(LevelLibraryDB(db.path), result.manifest_path, tmp_path / "history")
    assert (undone.moved, undone.failed) == (1, 0), undone.errors
    assert folder.is_dir()
    assert key.startswith("folder:")


def test_same_volume_preview_and_apply_never_hash_whole_directory_trees(tmp_path, monkeypatch):
    root = tmp_path / "levels"
    db = LevelLibraryDB(tmp_path / "library.json")
    for index in range(6):
        add_directory(db, root, f"Incoming/{index}", f"Folder {index}")
    db.save()

    def unexpected(_folder):
        raise AssertionError("same-volume organize must not hash resource trees")

    monkeypatch.setattr(organizer, "_tree_inventory", unexpected)
    plan = organizer.build_organize_plan(db, root)
    result = organizer.apply_organize_plan(db, plan, tmp_path / "history")
    assert (result.moved, result.failed) == (6, 0), result.errors


def test_archive_hashes_scale_per_item_not_per_complete_library(tmp_path, monkeypatch):
    root = tmp_path / "levels"
    db = LevelLibraryDB(tmp_path / "library.json")
    for index in range(8):
        add_archive(db, root, f"Incoming/{index}.zip", f"Archive {index}")
    db.save()
    original = organizer._archive_identity
    calls = []

    def counted(path, *args, **kwargs):
        calls.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(organizer, "_archive_identity", counted)
    plan = organizer.build_organize_plan(db, root)
    assert len(calls) == 8
    calls.clear()
    result = organizer.apply_organize_plan(db, plan, tmp_path / "history")
    assert (result.moved, result.failed) == (8, 0), result.errors
    assert len(calls) <= 8 * 3


def test_preview_resolves_each_location_linearly_before_overlap_comparisons(tmp_path, monkeypatch):
    root = tmp_path / "levels"
    db = LevelLibraryDB(tmp_path / "library.json")
    total = 24
    for index in range(total):
        add_archive(db, root, f"Incoming/{index}.zip", f"Archive {index}")
    db.save()
    resolve = Path.resolve
    calls = []

    def counted(path, *args, **kwargs):
        calls.append(path)
        return resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", counted)
    plan = organizer.build_organize_plan(db, root)
    assert len(plan.move_items) == total
    assert len(calls) <= total * 40


@pytest.mark.parametrize("location", ["source", "source_parent", "target_parent", "directory_resource"])
def test_preview_and_apply_refuse_reparse_files_and_parent_chains(tmp_path, monkeypatch, location):
    db, root, source, key, history = setup_archive(tmp_path)
    if location == "directory_resource":
        db = LevelLibraryDB(tmp_path / "directory-library.json")
        folder, _entry = add_directory(db, root, "Directory", "Folder")
        affected = folder / "audio.ogg"
        affected.write_bytes(b"resource")
        db.save()
    elif location == "target_parent":
        affected = root / "P"
        affected.mkdir()
    else:
        affected = source if location == "source" else source.parent
    plan = organizer.build_organize_plan(db, root)
    assert plan.move_items
    lstat = Path.lstat

    def hooked(path, *args, **kwargs):
        info = lstat(path, *args, **kwargs)
        if path == affected:
            return SimpleNamespace(st_file_attributes=0x400, st_mode=info.st_mode,
                                   st_ino=info.st_ino, st_dev=info.st_dev)
        return info

    monkeypatch.setattr(Path, "lstat", hooked)
    preview = organizer.build_organize_plan(db, root)
    assert not preview.move_items
    result = organizer.apply_organize_plan(db, plan, history)
    assert (result.moved, result.failed) == (0, 1)
    assert source.is_file()


def test_new_unselected_disk_index_inside_source_is_not_carried(tmp_path):
    root = tmp_path / "levels"
    db = LevelLibraryDB(tmp_path / "library.json")
    parent, _entry = add_directory(db, root, "Incoming/Parent", "Parent")
    db.save()
    plan = organizer.build_organize_plan(db, root)
    concurrent = LevelLibraryDB(db.path)
    child, _entry = add_directory(concurrent, root, "Incoming/Parent/Child", "Child")
    concurrent.save()
    result = organizer.apply_organize_plan(db, plan, tmp_path / "history")
    assert (result.moved, result.failed) == (0, 1)
    assert parent.is_dir() and child.is_dir()


def test_target_wrapper_new_library_entry_is_preserved_during_undo(tmp_path):
    db, root, source, key, history = setup_archive(tmp_path)
    plan = organizer.build_organize_plan(db, root)
    result = organizer.apply_organize_plan(db, plan, history)
    wrapper = Path(plan.move_items[0].target_folder)
    child, _entry = add_directory(db, root, str(wrapper.relative_to(root) / "Child"), "Child")
    db.save()
    undone = organizer.undo_manifest(LevelLibraryDB(db.path), result.manifest_path, history)
    assert (undone.moved, undone.failed) == (1, 0), undone.errors
    assert source.is_file() and child.is_dir()


def test_missing_path_without_explicit_folder_has_no_directory_unit(tmp_path):
    db, root, source, key, history = setup_archive(tmp_path)
    db.upsert(LevelInfo(song="Ghost", tuf_id=901), tmp_path / "missing.ard")
    db.save()
    plan = organizer.build_organize_plan(db, root)
    own = next(item for item in plan.items if item.key == key)
    assert own.status == "move"
    result = organizer.apply_organize_plan(db, plan, history, {key})
    assert (result.moved, result.failed) == (1, 0), result.errors


@pytest.mark.parametrize("unit_type", [None, "directory", "file"])
def test_archive_manifest_cannot_be_reinterpreted_as_old_directory(tmp_path, unit_type):
    db, root, source, key, history = setup_archive(tmp_path)
    applied = organizer.apply_organize_plan(db, organizer.build_organize_plan(db, root), history)
    path = Path(applied.manifest_path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    if unit_type is None:
        payload["items"][0].pop("unit_type")
    else:
        payload["items"][0]["unit_type"] = unit_type
    path.write_text(json.dumps(payload), encoding="utf-8")
    undone = organizer.undo_manifest(LevelLibraryDB(db.path), path, history)
    assert (undone.moved, undone.failed) == (0, 1)
    assert not source.exists()


def test_old_v2_zip_parent_directory_manifest_keeps_original_directory_semantics(tmp_path):
    db, root, source, key, history = setup_archive(tmp_path)
    original = source.parent
    before = deepcopy(db.get(key))
    target = root / "P" / "P10" / "Song"
    target.parent.mkdir(parents=True)
    original.rename(target)
    current = target / source.name
    moved = db.move_entry(key, target, current)
    db.save()
    history.mkdir()
    manifest = history / "organize-legacy-v2.json"
    manifest.write_text(json.dumps({"version": 2, "root": str(root), "items": [{
        "key": key, "new_key": moved["key"], "song": "Song", "status": "moved",
        "source_folder": str(original), "target_folder": str(target),
        "source_path": str(source), "target_path": str(current),
        "old_category": "P", "old_band": "P10", "old_collection": "",
        "entry_before": before, "folder_identity": organizer._folder_identity(target, current),
    }]}), encoding="utf-8")
    undone = organizer.undo_manifest(LevelLibraryDB(db.path), manifest, history)
    assert (undone.moved, undone.failed) == (1, 0), undone.errors
    assert source.is_file() and not target.exists()


def test_cancelled_archive_preview_stops_actual_stream_read_without_mutation(tmp_path, monkeypatch):
    db, root, source, key, history = setup_archive(tmp_path)
    source.write_bytes(source.read_bytes() + bytes(3 * 1024 * 1024))
    expected = source.read_bytes()
    database_before = db.path.read_bytes()
    event = threading.Event()
    opened = Path.open
    blocks = []

    class Reader:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.stream.close()

        def read(self, amount=-1):
            result = self.stream.read(amount)
            blocks.append(len(result))
            event.set()
            return result

    def hooked(path, mode="r", *args, **kwargs):
        stream = opened(path, mode, *args, **kwargs)
        return Reader(stream) if path == source and mode == "rb" else stream

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", hooked)
        with pytest.raises(organizer.OrganizeCancelled, match="已取消"):
            organizer.build_organize_plan(db, root, cancel_event=event)
    assert blocks == [1024 * 1024]
    assert source.read_bytes() == expected
    assert db.path.read_bytes() == database_before
    assert not history.exists()
    assert db.get(key)["path"] == str(source)


def test_cancelled_directory_preview_interrupts_lstat_walk_without_conflict_result(tmp_path, monkeypatch):
    root = tmp_path / "levels"
    db = LevelLibraryDB(tmp_path / "library.json")
    folder, _entry = add_directory(db, root, "Incoming/Folder")
    trigger = folder / "first.bin"
    trigger.write_bytes(b"resource")
    (folder / "second.bin").write_bytes(b"resource")
    db.save()
    before = db.path.read_bytes()
    event = threading.Event()
    lstat = Path.lstat

    def hooked(path, *args, **kwargs):
        info = lstat(path, *args, **kwargs)
        if path == trigger:
            event.set()
        return info

    monkeypatch.setattr(Path, "lstat", hooked)
    with pytest.raises(organizer.OrganizeCancelled):
        organizer.build_organize_plan(db, root, cancel_event=event)
    assert db.path.read_bytes() == before
    assert trigger.read_bytes() == b"resource"


def test_already_cancelled_preview_does_not_even_open_source_files(tmp_path, monkeypatch):
    db, root, source, key, history = setup_archive(tmp_path)
    event = threading.Event()
    event.set()

    def forbidden(*_args, **_kwargs):
        raise AssertionError("cancelled plan must not start file hashing")

    monkeypatch.setattr(organizer, "_archive_identity", forbidden)
    with pytest.raises(organizer.OrganizeCancelled):
        organizer.build_organize_plan(db, root, cancel_event=event)
