"""Real persistent snapshots and deterministic process-stop windows; no real library/network."""
import json
from pathlib import Path

import pytest

from adofai_publisher.level_library import LevelLibraryDB
from adofai_publisher import level_organizer as organizer
from adofai_publisher.models import LevelInfo


class Interrupted(BaseException):
    pass


def setup_library(tmp_path, tuf_id=None):
    db = LevelLibraryDB(tmp_path / "library.json")
    root = tmp_path / "levels"
    source = root / "Incoming" / "Song"
    source.mkdir(parents=True)
    chart = source / "level.adofai"
    chart.write_text(json.dumps({"angleData": [0, 90], "settings": {
        "song": "Song", "artist": "Artist", "author": "Tester", "bpm": 120,
    }}), encoding="utf-8")
    (source / "audio.ogg").write_bytes(b"synthetic audio")
    entry = db.upsert(LevelInfo(song="Song", tuf_id=tuf_id, difficulty="P10"), chart,
                      {"folder": str(source), "category": "P", "band": "P10"})
    db.save()
    return db, root, source, entry["key"], tmp_path / "history"


@pytest.mark.parametrize("action", ["scan", "apply", "undo"])
def test_download_interleaves_worker_snapshot_and_stale_ui(tmp_path, action):
    ui, root, source, key, history = setup_library(tmp_path)
    if action == "undo":
        organizer.apply_organize_plan(ui, organizer.build_organize_plan(ui, root), history)
        ui.save()
    worker = LevelLibraryDB(ui.path)
    ui.upsert(LevelInfo(tuf_id=901, song="Downloaded"), tmp_path / "download.ard")
    ui.save()
    if action == "scan":
        worker.scan(root)
    elif action == "apply":
        organizer.apply_organize_plan(worker, organizer.build_organize_plan(worker, root), history)
    else:
        organizer.undo_last_organize(worker, history)
    worker.save()
    ui.upsert(LevelInfo(tuf_id=902, song="Later"), tmp_path / "later.ard")
    ui.save()
    current = LevelLibraryDB(ui.path)
    assert current.get("tuf:901") is not None
    assert current.get("tuf:902") is not None
    expected = source if action != "apply" else root / "P" / "P10" / "Song"
    assert current.find_by_folder(expected) is not None
    assert len(current.all()) == 3


@pytest.mark.parametrize("tuf_id", [None, 1234])
@pytest.mark.parametrize("phase", ["apply", "undo"])
def test_restart_before_index_save_is_recoverable(tmp_path, monkeypatch, tuf_id, phase):
    db, root, source, key, history = setup_library(tmp_path, tuf_id)
    if phase == "undo":
        organizer.apply_organize_plan(db, organizer.build_organize_plan(db, root), history)
        db.save()
    real_save = db.save
    monkeypatch.setattr(db, "save", lambda: (_ for _ in ()).throw(Interrupted()))
    with pytest.raises(Interrupted):
        if phase == "apply":
            organizer.apply_organize_plan(db, organizer.build_organize_plan(db, root), history)
            db.save()  # old worker's final-save window
        else:
            organizer.undo_last_organize(db, history)
            db.save()
    monkeypatch.setattr(db, "save", real_save)
    current = LevelLibraryDB(db.path)
    manifest = organizer.latest_manifest(history)
    assert manifest is not None
    assert organizer.list_organize_manifests(history)[0]["can_undo"]
    result = organizer.undo_manifest(current, manifest, history)
    assert result.failed == 0, result.errors
    assert (source / "audio.ogg").read_bytes() == b"synthetic audio"
    assert (source / "level.adofai").is_file()
    assert LevelLibraryDB(db.path).get(key)["folder"] == str(source)
    # Idempotent: retry must not move or overwrite anything.
    again = organizer.undo_manifest(LevelLibraryDB(db.path), manifest, history)
    assert again.moved == 0 and again.failed == 0
    assert (source / "audio.ogg").read_bytes() == b"synthetic audio"


# These hooks interrupt actual filesystem/JSON/index operations, rather than
# constructing an idealized manifest. A fresh DB and manifest are used to recover.
_COPY_WINDOWS = [
    "copy_intent_before", "copy_intent_after", "stage_mkdir_after",
    "stage_id_before", "stage_id_after", "copy_partial", "copy_finished",
    "ready_before", "ready_after", "publish_before", "publish_after",
    "published_before", "published_after", "index_before", "index_after",
    "retire_before", "retire_after", "cleanup_partial", "cleanup_after",
    "complete_before", "complete_after", "settled_before", "settled_after",
]


def _force_cross_volume(monkeypatch, source, target):
    import errno

    real_rename = Path.rename

    def rename(self, destination):
        if (self, Path(destination)) in ((source, target), (target, source)):
            raise OSError(errno.EXDEV, "simulated cross-device rename")
        return real_rename(self, destination)

    monkeypatch.setattr(Path, "rename", rename)


def _inject_copy_window(patch, db, window, exception):
    fired = []

    def stop():
        if not fired:
            fired.append(window)
            raise exception("injected " + window)

    write = organizer._write_json
    mkdir = Path.mkdir
    rename = Path.rename
    copytree = organizer.shutil.copytree
    rmtree = organizer.shutil.rmtree
    save = db.save

    def write_hook(path, payload):
        rows = payload.get("items", [])
        row = rows[0] if rows else {}
        transfer = row.get("transfer") or {}
        label = None
        if row.get("status") in ("moved", "undone"):
            label = "settled"
        elif transfer.get("phase") == "copying":
            label = "stage_id" if transfer.get("stage_id") else "copy_intent"
        elif transfer.get("phase") in ("ready", "published", "complete"):
            label = transfer["phase"]
        if window == str(label) + "_before":
            stop()
        write(path, payload)
        if window == str(label) + "_after":
            stop()

    def mkdir_hook(self, *args, **kwargs):
        result = mkdir(self, *args, **kwargs)
        if ".adofai-copy-" in self.name and window == "stage_mkdir_after":
            stop()
        return result

    def rename_hook(self, destination):
        label = None
        if ".adofai-copy-" in self.name:
            label = "publish"
        elif ".adofai-retired-" in Path(destination).name:
            label = "retire"
        if window == str(label) + "_before":
            stop()
        result = rename(self, destination)
        if window == str(label) + "_after":
            stop()
        return result

    def copy_hook(src, dst, *args, **kwargs):
        if window == "copy_partial":
            (Path(dst) / "partial.bin").write_bytes(b"partial copy")
            stop()
        result = copytree(src, dst, *args, **kwargs)
        if window == "copy_finished":
            stop()
        return result

    def remove_hook(folder, *args, **kwargs):
        if ".adofai-retired-" in Path(folder).name:
            if window == "cleanup_partial":
                (Path(folder) / "audio.ogg").unlink()
                stop()
            result = rmtree(folder, *args, **kwargs)
            if window == "cleanup_after":
                stop()
            return result
        return rmtree(folder, *args, **kwargs)

    def save_hook():
        if window == "index_before":
            stop()
        save()
        if window == "index_after":
            stop()

    patch.setattr(organizer, "_write_json", write_hook)
    patch.setattr(Path, "mkdir", mkdir_hook)
    patch.setattr(Path, "rename", rename_hook)
    patch.setattr(organizer.shutil, "copytree", copy_hook)
    patch.setattr(organizer.shutil, "rmtree", remove_hook)
    patch.setattr(db, "save", save_hook)
    return fired


@pytest.mark.parametrize("mode", ["apply", "undo"])
@pytest.mark.parametrize("exception", [Interrupted, OSError], ids=["stop", "io_error"])
@pytest.mark.parametrize("window", _COPY_WINDOWS)
def test_cross_volume_fault_windows_recover_files_index_and_retry(
    tmp_path, monkeypatch, mode, exception, window
):
    db, root, source, key, history = setup_library(tmp_path)
    target = root / "P" / "P10" / "Song"
    expected_chart = (source / "level.adofai").read_bytes()
    (source / "empty").mkdir()
    _force_cross_volume(monkeypatch, source, target)
    if mode == "undo":
        applied = organizer.apply_organize_plan(db, organizer.build_organize_plan(db, root), history)
        assert applied.failed == 0, applied.errors
    with monkeypatch.context() as patch:
        fired = _inject_copy_window(patch, db, window, exception)
        try:
            if mode == "apply":
                organizer.apply_organize_plan(db, organizer.build_organize_plan(db, root), history)
            else:
                organizer.undo_last_organize(db, history)
        except (Interrupted, OSError):
            pass
        assert fired == [window], "injection did not reach intended operation"
    manifest = next(history.glob("organize-*.json"))
    # No loss of the complete chart/audio pair at any interruption point.
    full = [folder for folder in root.rglob("*") if folder.is_dir()
            and (folder / "level.adofai").is_file()
            and (folder / "level.adofai").read_bytes() == expected_chart
            and (folder / "audio.ogg").is_file()
            and (folder / "audio.ogg").read_bytes() == b"synthetic audio"]
    assert full
    recovered = organizer.undo_manifest(LevelLibraryDB(db.path), manifest, history)
    assert recovered.failed == 0, recovered.errors
    assert (source / "level.adofai").read_bytes() == expected_chart
    assert (source / "audio.ogg").read_bytes() == b"synthetic audio"
    assert (source / "empty").is_dir()
    assert not target.exists()
    assert LevelLibraryDB(db.path).get(key)["folder"] == str(source)
    again = organizer.undo_manifest(LevelLibraryDB(db.path), manifest, history)
    assert again.moved == 0 and again.failed == 0


@pytest.mark.parametrize("window", ["copy_partial", "publish_after", "retire_after"])
@pytest.mark.parametrize("tamper", ["source_content", "target_content", "occupied_source", "foreign_stage"])
def test_cross_volume_recovery_refuses_changed_or_unowned_objects(tmp_path, monkeypatch, window, tamper):
    db, root, source, key, history = setup_library(tmp_path)
    target = root / "P" / "P10" / "Song"
    _force_cross_volume(monkeypatch, source, target)
    with monkeypatch.context() as patch:
        _inject_copy_window(patch, db, window, Interrupted)
        with pytest.raises(Interrupted):
            organizer.apply_organize_plan(db, organizer.build_organize_plan(db, root), history)
    manifest = next(history.glob("organize-*.json"))
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    row = payload["items"][0]
    stage, retired = organizer._copy_paths(row["transfer"], source, target)
    # Restrict negative controls to objects that exist at the selected window.
    if tamper == "source_content":
        original = source if source.exists() else retired
        (original / "audio.ogg").write_bytes(b"new user audio")
        protected = original / "audio.ogg"
    elif tamper == "target_content":
        published = target if target.exists() else stage
        (published / "keep.txt").write_bytes(b"new user content")
        protected = published / "keep.txt"
    elif tamper == "occupied_source":
        if source.exists():
            source.rename(source.with_name("saved-source"))
        source.mkdir()
        protected = source / "keep.txt"
        protected.write_bytes(b"unrelated source occupant")
    else:
        if stage.exists():
            stage.rename(stage.with_name("saved-stage"))
        stage.mkdir()
        protected = stage / "keep.txt"
        protected.write_bytes(b"unrelated stage occupant")
    before = protected.read_bytes()
    result = organizer.undo_manifest(LevelLibraryDB(db.path), manifest, history)
    # A partial stage owned by us is disposable, but not user changes to an
    # already verified tree, retired source, or a foreign inode at our stage path.
    disposable_partial = tamper == "target_content" and window == "copy_partial"
    if not disposable_partial:
        assert result.failed == 1
        assert protected.read_bytes() == before
    else:
        assert result.failed == 0, result.errors
        assert (source / "audio.ogg").read_bytes() == b"synthetic audio"


@pytest.mark.parametrize("mode", ["apply", "undo"])
def test_cross_volume_recovery_preserves_changes_in_verified_unpublished_stage(tmp_path, monkeypatch, mode):
    db, root, source, key, history = setup_library(tmp_path)
    target = root / "P" / "P10" / "Song"
    _force_cross_volume(monkeypatch, source, target)
    if mode == "undo":
        applied = organizer.apply_organize_plan(db, organizer.build_organize_plan(db, root), history)
        assert applied.failed == 0, applied.errors
    with monkeypatch.context() as patch:
        fired = _inject_copy_window(patch, db, "ready_after", Interrupted)
        with pytest.raises(Interrupted):
            if mode == "apply":
                organizer.apply_organize_plan(db, organizer.build_organize_plan(db, root), history)
            else:
                organizer.undo_last_organize(db, history)
        assert fired == ["ready_after"]
    manifest = next(history.glob("organize-*.json"))
    transfer = json.loads(manifest.read_text(encoding="utf-8"))["items"][0]["transfer"]
    copy_source, copy_target = (source, target) if mode == "apply" else (target, source)
    stage, _retired = organizer._copy_paths(transfer, copy_source, copy_target)
    protected = stage / "keep.txt"
    protected.write_bytes(b"new user content after copy verification")
    indexed_before = LevelLibraryDB(db.path).all()
    result = organizer.undo_manifest(LevelLibraryDB(db.path), manifest, history)
    assert result.failed == 1
    assert protected.read_bytes() == b"new user content after copy verification"
    assert (copy_source / "audio.ogg").read_bytes() == b"synthetic audio"
    assert LevelLibraryDB(db.path).all() == indexed_before


def test_cross_volume_undo_copy_can_restart_after_repeated_interruptions(tmp_path, monkeypatch):
    db, root, source, key, history = setup_library(tmp_path)
    target = root / "P" / "P10" / "Song"
    _force_cross_volume(monkeypatch, source, target)
    applied = organizer.apply_organize_plan(db, organizer.build_organize_plan(db, root), history)
    assert applied.failed == 0, applied.errors
    manifest = Path(applied.manifest_path)
    for window in ("ready_after", "copy_partial"):
        current = LevelLibraryDB(db.path)
        with monkeypatch.context() as patch:
            fired = _inject_copy_window(patch, current, window, Interrupted)
            with pytest.raises(Interrupted):
                organizer.undo_manifest(current, manifest, history)
            assert fired == [window]
        assert (target / "audio.ogg").read_bytes() == b"synthetic audio"
    result = organizer.undo_manifest(LevelLibraryDB(db.path), manifest, history)
    assert result.failed == 0, result.errors
    assert (source / "audio.ogg").read_bytes() == b"synthetic audio"
    assert not (source / "partial.bin").exists()
    assert LevelLibraryDB(db.path).get(key)["folder"] == str(source)
    assert not target.exists()


@pytest.mark.parametrize("window", ["publish_after", "index_after"])
def test_cross_volume_rollback_cleanup_interruption_is_retryable(tmp_path, monkeypatch, window):
    db, root, source, key, history = setup_library(tmp_path)
    target = root / "P" / "P10" / "Song"
    _force_cross_volume(monkeypatch, source, target)
    with monkeypatch.context() as patch:
        _inject_copy_window(patch, db, window, Interrupted)
        with pytest.raises(Interrupted):
            organizer.apply_organize_plan(db, organizer.build_organize_plan(db, root), history)
    manifest = next(history.glob("organize-*.json"))
    real_remove = organizer.shutil.rmtree
    fired = []

    def partial_remove(folder, *args, **kwargs):
        if ".adofai-rollback-" in Path(folder).name and not fired:
            fired.append(True)
            (Path(folder) / "audio.ogg").unlink()
            raise Interrupted()
        return real_remove(folder, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(organizer.shutil, "rmtree", partial_remove)
        with pytest.raises(Interrupted):
            organizer.undo_manifest(LevelLibraryDB(db.path), manifest, history)
    assert fired
    result = organizer.undo_manifest(LevelLibraryDB(db.path), manifest, history)
    assert result.failed == 0, result.errors
    assert (source / "audio.ogg").read_bytes() == b"synthetic audio"
    assert LevelLibraryDB(db.path).get(key)["folder"] == str(source)


def test_cross_volume_move_uses_verified_staging_and_undo(tmp_path, monkeypatch):
    import errno

    db, root, source, key, history = setup_library(tmp_path)
    target = root / "P" / "P10" / "Song"
    real_rename = Path.rename

    def exdev_rename(self, destination):
        destination = Path(destination)
        if (self, destination) in ((source, target), (target, source)):
            raise OSError(errno.EXDEV, "simulated cross-device rename")
        return real_rename(self, destination)

    monkeypatch.setattr(Path, "rename", exdev_rename)
    applied = organizer.apply_organize_plan(db, organizer.build_organize_plan(db, root), history)
    assert applied.moved == 1 and applied.failed == 0, applied.errors
    assert not source.exists()
    assert (target / "audio.ogg").read_bytes() == b"synthetic audio"
    undone = organizer.undo_manifest(LevelLibraryDB(db.path), applied.manifest_path, history)
    assert undone.moved == 1 and undone.failed == 0, undone.errors
    assert (source / "audio.ogg").read_bytes() == b"synthetic audio"
    assert not target.exists()


def test_concurrent_metadata_edit_survives_move_save_conflict_and_recovery(tmp_path, monkeypatch):
    db, root, source, key, history = setup_library(tmp_path)
    organizer_db = LevelLibraryDB(db.path)
    concurrent = LevelLibraryDB(db.path)
    original_rename = Path.rename
    injected = False

    def rename_then_edit(self, target):
        nonlocal injected
        result = original_rename(self, target)
        if self == source and not injected:
            injected = True
            concurrent.load()
            concurrent.get(key)["tags"] = [{"id": "note", "name": "Concurrent"}]
            concurrent.get(key)["review_note"] = "Keep this note"
            concurrent.save()
        return result

    monkeypatch.setattr(Path, "rename", rename_then_edit)
    apply = organizer.apply_organize_plan(
        organizer_db, organizer.build_organize_plan(organizer_db, root), history
    )
    assert apply.failed == 1 and injected
    manifest = organizer.latest_manifest(history)
    assert manifest is not None
    recovered = LevelLibraryDB(db.path)
    undo = organizer.undo_manifest(recovered, manifest, history)
    assert undo.failed == 0, undo.errors
    final = LevelLibraryDB(db.path).get(key)
    assert final["folder"] == str(source)
    assert final["tags"] == [{"id": "note", "name": "Concurrent"}]
    assert final["review_note"] == "Keep this note"


def test_legacy_manifest_undo_uses_backup_and_chart_identity(tmp_path):
    db, root, source, key, history = setup_library(tmp_path)
    batch = organizer.apply_organize_plan(db, organizer.build_organize_plan(db, root), history)
    db.save()
    path = Path(batch.manifest_path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["version"] = 1
    for row in payload["items"]:
        row.pop("entry_before", None)
        row.pop("folder_identity", None)
        row.pop("backup_path", None)
    path.write_text(json.dumps(payload), encoding="utf-8")
    result = organizer.undo_manifest(LevelLibraryDB(db.path), path, history)
    assert result.moved == 1 and result.failed == 0
    assert (source / "audio.ogg").read_bytes() == b"synthetic audio"


@pytest.mark.parametrize("tamper", ["identity", "escape", "occupied", "foreign_index", "foreign_folder"])
def test_recovery_refuses_unrelated_or_unsafe_objects(tmp_path, monkeypatch, tamper):
    db, root, source, key, history = setup_library(tmp_path)
    monkeypatch.setattr(db, "save", lambda: (_ for _ in ()).throw(Interrupted()))
    with pytest.raises(Interrupted):
        organizer.apply_organize_plan(db, organizer.build_organize_plan(db, root), history)
        db.save()
    manifest_path = next(history.glob("organize-*.json"))
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    row = payload["items"][0]
    target = Path(row["target_folder"])
    current = LevelLibraryDB(db.path)
    if tamper == "identity":
        current.get(key)["song"] = "Someone else"
        current.save()
    elif tamper == "escape":
        row["source_path"] = str(tmp_path / "outside.adofai")
        manifest_path.write_text(json.dumps(payload), encoding="utf-8")
    elif tamper == "occupied":
        source.mkdir(parents=True)
        (source / "keep.txt").write_text("do not overwrite", encoding="utf-8")
    elif tamper == "foreign_index":
        current.upsert(LevelInfo(tuf_id=99, song="Other"), target / "level.adofai", {"folder": str(target)})
        current.save()
    else:
        # Same files, different directory: content alone must not identify it.
        target.rename(target.with_name("saved-original"))
        target.mkdir()
        (target / "level.adofai").write_text("{}", encoding="utf-8")
    result = organizer.undo_manifest(LevelLibraryDB(db.path), manifest_path, history)
    assert result.failed == 1
    assert target.is_dir()
    if tamper == "occupied":
        assert (source / "keep.txt").read_text(encoding="utf-8") == "do not overwrite"
