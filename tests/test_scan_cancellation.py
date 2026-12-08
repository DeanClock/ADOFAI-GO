"""仅使用合成谱面，覆盖扫描取消的事务和单一终态。"""

import io
import json
import threading
import zipfile
from copy import deepcopy

import pytest

from adofai_publisher import level_library as library
from adofai_publisher import workers
from adofai_publisher.models import LevelInfo


def _chart(folder, song="Synthetic"):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "main.adofai"
    path.write_text(json.dumps({"angleData": [0, 90, 180],
                                "settings": {"song": song}}), encoding="utf-8")
    return path


def _pair(tmp_path, size=0):
    folder = tmp_path / "Synthetic"
    chart = _chart(folder)
    archive = tmp_path / "Synthetic.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as package:
        package.writestr(chart.name, chart.read_bytes())
        if size:
            payload = b"synthetic-resource" * (size // 18 + 1)
            (folder / "audio.bin").write_bytes(payload)
            package.writestr("audio.bin", payload)
    return archive, folder


def _outcomes(worker):
    outcomes = []
    for name in ("finished", "failed", "cancelled"):
        getattr(worker, name).connect(lambda value, kind=name: outcomes.append((kind, value)))
    return outcomes


def test_scan_with_zip_remains_compatible_without_cancel(tmp_path):
    _pair(tmp_path)
    db = library.LevelLibraryDB(tmp_path / "library.json")
    result = db.scan(tmp_path)
    assert len(result) == 1
    assert result.failed_count == 0


def test_scan_cancel_before_start_preserves_memory_and_disk(tmp_path):
    db = library.LevelLibraryDB(tmp_path / "library.json")
    db.upsert(LevelInfo(song="Existing"), tmp_path / "existing.ard")
    db.save()
    before = db.path.read_bytes()
    state = deepcopy(db.all())
    event = threading.Event()
    event.set()
    with pytest.raises(library.ScanCancelled):
        db.scan(tmp_path, cancel_event=event)
    assert db.all() == state
    assert db.path.read_bytes() == before


@pytest.mark.parametrize("point", ["parse", "upsert", "last_chart"])
def test_scan_cancel_rolls_back_all_memory_and_never_returns_partial(tmp_path, monkeypatch, point):
    root = tmp_path / "root"
    _chart(root / "A")
    _chart(root / "B")
    db = library.LevelLibraryDB(tmp_path / "library.json")
    db.upsert(LevelInfo(song="Unsaved"), tmp_path / "pending.ard", {"collection": "Keep"})
    before = deepcopy((db._entries, db._collection_names, db._rekey_sources))
    event = threading.Event()
    if point == "parse":
        original = library.parse_ard

        def parse(*args, **kwargs):
            profile = original(*args, **kwargs)
            event.set()
            return profile

        monkeypatch.setattr(library, "parse_ard", parse)
    else:
        name = "upsert" if point == "upsert" else "_scan_chart"
        original = getattr(db, name)
        calls = []

        def mutate(*args, **kwargs):
            value = original(*args, **kwargs)
            calls.append(1)
            if point == "upsert" or len(calls) == 2:
                event.set()
            return value

        monkeypatch.setattr(db, name, mutate)
    with pytest.raises(library.ScanCancelled):
        db.scan(root, cancel_event=event)
    assert (db._entries, db._collection_names, db._rekey_sources) == before
    db.save()
    assert [entry["song"] for entry in library.LevelLibraryDB(db.path).all()] == ["Unsaved"]


def test_parser_cancellation_is_not_an_invalid_chart(tmp_path, monkeypatch):
    _chart(tmp_path / "A")
    db = library.LevelLibraryDB(tmp_path / "library.json")

    def cancel(*args):
        raise library.ScanCancelled("synthetic")

    monkeypatch.setattr(library, "parse_ard", cancel)
    with pytest.raises(library.ScanCancelled):
        db.scan(tmp_path, cancel_event=threading.Event())
    assert not db.all()


def test_cancel_while_listing_directory_stops_before_parsing(tmp_path, monkeypatch):
    _chart(tmp_path / "A")
    event = threading.Event()
    original = library.os.scandir

    def scandir(path):
        value = original(path)
        event.set()
        return value

    monkeypatch.setattr(library.os, "scandir", scandir)
    monkeypatch.setattr(library, "parse_ard", lambda *_: pytest.fail("parsed after cancellation"))
    db = library.LevelLibraryDB(tmp_path / "library.json")
    with pytest.raises(library.ScanCancelled):
        db.scan(tmp_path, cancel_event=event)
    assert not db.all()


def test_real_zip_read_cancellation_propagates_and_closes_stream(tmp_path, monkeypatch):
    archive, folder = _pair(tmp_path, library._COPY_CHUNK_SIZE * 3)
    event = threading.Event()
    original = zipfile.ZipExtFile.read
    reads = []
    opened = []

    def read(stream, size=-1):
        payload = original(stream, size)
        reads.append(len(payload))
        opened.append(stream)
        event.set()
        return payload

    monkeypatch.setattr(zipfile.ZipExtFile, "read", read)
    with pytest.raises(library.ScanCancelled):
        library._archive_has_extracted_copy(archive, {folder}, cancel_event=event)
    assert len(reads) == 1
    assert 0 < reads[0] <= library._COPY_CHUNK_SIZE
    assert all(stream.closed for stream in opened)
    with zipfile.ZipFile(archive) as package:
        assert package.namelist() == ["main.adofai", "audio.bin"]


@pytest.mark.parametrize("helper", ["_copy_archive_manifest", "_copy_directory_manifest"])
def test_copy_manifest_cancellation_is_not_swallowed(tmp_path, monkeypatch, helper):
    archive, folder = _pair(tmp_path)

    def cancel(*args, **kwargs):
        raise library.ScanCancelled("synthetic")

    monkeypatch.setattr(library, helper, cancel)
    with pytest.raises(library.ScanCancelled):
        library._archive_has_extracted_copy(archive, {folder}, cancel_event=threading.Event())


def test_digest_checks_cancellation_after_last_read():
    event = threading.Event()

    class Stream(io.BytesIO):
        def read(self, size=-1):
            value = super().read(size)
            if not value:
                event.set()
            return value

    with pytest.raises(library.ScanCancelled):
        library._copy_stream_digest(Stream(b"test"), 4, library._CopyReadBudget(100), event)


@pytest.mark.parametrize("point", ["before", "after_scan", "parse_error"])
def test_worker_cancel_has_one_terminal_and_does_not_save(tmp_path, monkeypatch, point):
    path = tmp_path / "library.json"
    db = library.LevelLibraryDB(path)
    db.upsert(LevelInfo(song="Keep"), tmp_path / "keep.ard")
    db.save()
    before = path.read_bytes()
    worker = workers.LevelScanWorker(str(path), str(tmp_path))
    outcomes = _outcomes(worker)
    if point == "before":
        worker.cancel()
        monkeypatch.setattr(workers, "LevelLibraryDB", lambda *_a, **_k: pytest.fail("opened after cancel"))
    else:
        original = library.LevelLibraryDB.scan

        def scan(db, *args, **kwargs):
            result = original(db, *args, **kwargs)
            worker.cancel()
            if point == "parse_error":
                raise OSError("interrupted synthetic read")
            return result

        monkeypatch.setattr(library.LevelLibraryDB, "scan", scan)
    worker.run()
    assert [kind for kind, _ in outcomes] == ["cancelled"]
    assert path.read_bytes() == before


@pytest.mark.parametrize("fail_save", [False, True])
def test_worker_commit_boundary_has_one_terminal(tmp_path, monkeypatch, fail_save):
    root = tmp_path / "root"
    _chart(root / "A")
    path = tmp_path / "library.json"
    worker = workers.LevelScanWorker(str(path), str(root))
    outcomes = _outcomes(worker)
    original = library.LevelLibraryDB.save

    def save(db):
        # 另一个线程请求取消不能被文件提交锁住；提交边界之后只保留提交结果。
        cancel_thread = threading.Thread(target=worker.cancel)
        cancel_thread.start()
        cancel_thread.join(2)
        assert not cancel_thread.is_alive()
        if fail_save:
            raise OSError("synthetic commit error")
        original(db)

    monkeypatch.setattr(library.LevelLibraryDB, "save", save)
    worker.run()
    worker.cancel()
    assert [kind for kind, _ in outcomes] == ["failed" if fail_save else "finished"]
    if fail_save:
        assert not path.exists()
    else:
        assert outcomes[0][1]["count"] == 1
        assert len(library.LevelLibraryDB(path).all()) == 1


def test_worker_cancel_during_scan_keeps_legacy_file_unmigrated(tmp_path, monkeypatch):
    path = tmp_path / "library.json"
    original_bytes = json.dumps({"schema_version": 3, "entries": {}}).encode()
    path.write_bytes(original_bytes)
    worker = workers.LevelScanWorker(str(path), str(tmp_path))
    outcomes = _outcomes(worker)

    def scan(db, *args, **kwargs):
        worker.cancel()
        raise library.ScanCancelled("synthetic")

    monkeypatch.setattr(library.LevelLibraryDB, "scan", scan)
    worker.run()
    assert [kind for kind, _ in outcomes] == ["cancelled"]
    assert path.read_bytes() == original_bytes


@pytest.mark.parametrize("cancel_migration", [False, True])
def test_worker_legacy_migration_is_deferred_and_cancellable(tmp_path, monkeypatch, cancel_migration):
    # 旧条目在扫描根之外；成功仍须迁移它，取消则不能只升级 schema 或写半库。
    chart = _chart(tmp_path / "legacy")
    root = tmp_path / "scan"
    root.mkdir()
    path = tmp_path / "library.json"
    path.write_text(json.dumps({"schema_version": 3, "entries": {"old": {
        "source": "scan", "path": str(chart), "folder": str(chart.parent),
        "song": "Before", "tilecount": 100, "playable_hits": 100,
    }}}), encoding="utf-8")
    before = path.read_bytes()
    worker = workers.LevelScanWorker(str(path), str(root))
    outcomes = _outcomes(worker)
    original = library.LevelLibraryDB._parse_entry_chart
    parses = []

    def parse(db, *args, **kwargs):
        assert path.read_bytes() == before
        value = original(db, *args, **kwargs)
        parses.append(1)
        if cancel_migration:
            worker.cancel()
        return value

    monkeypatch.setattr(library.LevelLibraryDB, "_parse_entry_chart", parse)
    worker.run()
    assert parses == [1]
    assert [kind for kind, _ in outcomes] == ["cancelled" if cancel_migration else "finished"]
    if cancel_migration:
        assert path.read_bytes() == before
    else:
        payload = json.loads(path.read_text(encoding="utf-8"))
        assert payload["schema_version"] == library.LIBRARY_SCHEMA_VERSION
        assert payload["entries"]["old"]["tilecount"] == 3
        assert payload["entries"]["old"]["playable_hits"] == 3


def test_scan_cancel_during_real_zip_hash_rolls_back_prior_chart(tmp_path, monkeypatch):
    _pair(tmp_path, library._COPY_CHUNK_SIZE * 2)
    db = library.LevelLibraryDB(tmp_path / "library.json")
    event = threading.Event()
    original = zipfile.ZipExtFile.read
    reads = []

    def read(stream, size=-1):
        value = original(stream, size)
        reads.append(1)
        # 文件夹谱面已完成内存入库，取消必须将它一起回滚。
        assert len(db.all()) == 1
        event.set()
        return value

    monkeypatch.setattr(zipfile.ZipExtFile, "read", read)
    with pytest.raises(library.ScanCancelled):
        db.scan(tmp_path, cancel_event=event)
    assert reads == [1]
    assert db.all() == []
    assert not db.path.exists()


@pytest.mark.parametrize("helper", ["archive", "directory"])
def test_real_manifest_stops_at_next_member(tmp_path, monkeypatch, helper):
    archive, folder = _pair(tmp_path, 100)
    event = threading.Event()
    original = library._copy_path_key
    visited = []

    def key(name):
        value = original(name)
        visited.append(name)
        event.set()
        return value

    monkeypatch.setattr(library, "_copy_path_key", key)
    with pytest.raises(library.ScanCancelled):
        if helper == "archive":
            with zipfile.ZipFile(archive) as package:
                library._copy_archive_manifest(package, event)
        else:
            library._copy_directory_manifest(folder, event)
    assert len(visited) == 1
