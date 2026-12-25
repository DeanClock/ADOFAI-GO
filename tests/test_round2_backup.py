import hashlib
import json
import zipfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from adofai_publisher.data_backup import (
    BACKUP_FORMAT,
    BACKUP_VERSION,
    DataBackupError,
    export_backup,
)
from adofai_publisher.data_restore import (
    MAX_FILE_BYTES,
    RESTORABLE_FILES,
    RestoreValidationError,
    inspect_backup,
    restore_backup,
)
from adofai_publisher.download_tasks import (
    STATUS_CANCELLED,
    STATUS_CANCELLING,
    STATUS_COMPLETED,
    STATUS_DOWNLOADING,
    STATUS_EXTRACTING,
    STATUS_FAILED,
    STATUS_PENDING,
    DownloadQueue,
    save_queue,
)
from adofai_publisher.models import LevelInfo

MAX_BACKUP_MEMBERS = 64


def _seed_home(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "settings.json").write_text('{"theme":"light"}', encoding="utf-8")
    (root / "draft.json").write_text(
        json.dumps(
            {
                "title": "合成投稿",
                "video_path": str(root / "synthetic.mp4"),
                "level": {"tuf_id": 900001, "song": "合成谱面"},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (root / "records.json").write_text('{"version":2,"records":[]}', encoding="utf-8")
    (root / "level_library.json").write_text(
        '{"version":1,"schema_version":5,"collections":[],"entries":{}}',
        encoding="utf-8",
    )
    (root / "download_queue.json").write_text(
        '{"version":1,"tasks":[],"order":[],"max_active":2}',
        encoding="utf-8",
    )


def _manifest(files: list[dict]) -> bytes:
    return json.dumps(
        {"format": BACKUP_FORMAT, "version": BACKUP_VERSION, "files": files},
        ensure_ascii=False,
    ).encode("utf-8")


def _row(name: str, payload: bytes) -> dict:
    return {
        "path": name,
        "bytes": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
    }


def _write_archive(path: Path, payloads: dict[str, bytes]) -> None:
    files = [_row(name, payload) for name, payload in payloads.items()]
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as archive:
        for name, payload in payloads.items():
            archive.writestr(name, payload)
        archive.writestr("backup-manifest.json", _manifest(files))


def _queue_task(
    queue: DownloadQueue,
    tuf_id: int,
    status: str,
    *,
    error: str = "",
    path: str = "",
    received: int = 0,
    total: int = 0,
    finished_at: str = "",
):
    task = queue.add(
        LevelInfo(
            tuf_id=tuf_id,
            song=f"合成下载 {tuf_id}",
            charter="Synthetic",
            difficulty="P10",
        )
    )
    task.status = status
    task.error = error
    task.path = path
    task.received = received
    task.total = total
    task.finished_at = finished_at
    return task


def test_r2_01_history_is_validated_readonly_archive(tmp_path):
    source = tmp_path / "source"
    _seed_home(source)
    history = source / "organize_history" / "nested"
    history.mkdir(parents=True)
    (history / "organize-synthetic.json").write_text(
        json.dumps(
            {
                "version": 3,
                "mode": "organize",
                "status": "applied",
                "items": [{"status": "pending"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    archive = export_backup(tmp_path / "history-backup.zip", source)
    plan = inspect_backup(archive)

    assert {item["path"] for item in plan["items"]} == set(RESTORABLE_FILES)
    assert len(plan["archived"]) == 1
    archived = plan["archived"][0]
    assert archived["path"] == "organize_history/nested/organize-synthetic.json"
    assert archived["value"]["status"] == "archived"
    assert archived["value"]["items"][0]["status"] == "archived"
    assert all(not item["path"].startswith("organize_history/") for item in plan["items"])

    target = tmp_path / "target"
    target.mkdir()
    restore_backup(plan, set(RESTORABLE_FILES), target)
    assert {item["path"] for item in plan["items"]} == set(RESTORABLE_FILES)
    assert not (target / "organize_history").exists()
    with pytest.raises(RestoreValidationError):
        restore_backup(plan, {archived["path"]}, target)


@pytest.mark.parametrize(
    "name,payload",
    [
        ("organize_history/notes.txt", b'{"version":1,"items":[]}'),
        ("organize_history/../outside.json", b'{"version":1,"items":[]}'),
        ("organize_history/invalid.json", b'{"version":3,"items":[]}'),
    ],
)
def test_r2_01_rejects_unsupported_or_invalid_history(tmp_path, name, payload):
    archive = tmp_path / "invalid-history.zip"
    _write_archive(archive, {name: payload})
    with pytest.raises(RestoreValidationError):
        inspect_backup(archive)


def test_r2_01_rejects_tampered_history_checksum(tmp_path):
    source = tmp_path / "source"
    _seed_home(source)
    history = source / "organize_history"
    history.mkdir()
    history_file = history / "organize-synthetic.json"
    history_file.write_text('{"version":1,"items":[]}', encoding="utf-8")
    archive = export_backup(tmp_path / "history-backup.zip", source)

    tampered = tmp_path / "tampered-history.zip"
    with ZipFile(archive) as original, ZipFile(tampered, "w", compression=ZIP_DEFLATED) as changed:
        for info in original.infolist():
            payload = original.read(info.filename)
            if info.filename == "organize_history/organize-synthetic.json":
                payload = b'{"version":1,"items":[{"status":"changed"}]}'
            changed.writestr(info.filename, payload)

    with pytest.raises(RestoreValidationError, match="摘要"):
        inspect_backup(tampered)


def test_r2_01_rejects_unsupported_member_before_reading_any_member(tmp_path, monkeypatch):
    archive = tmp_path / "unsupported-after-valid.zip"
    _write_archive(
        archive,
        {
            "records.json": b'{"version":2,"records":[]}',
            "organize_history/notes.txt": b"not a history manifest",
        },
    )
    calls = []
    original_read = zipfile.ZipExtFile.read

    def tracked_read(stream, *args, **kwargs):
        calls.append(1)
        return original_read(stream, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipExtFile, "read", tracked_read)
    with pytest.raises(RestoreValidationError, match="不支持"):
        inspect_backup(archive)
    assert calls == []


def test_r2_04_export_enforces_shared_per_file_budget(tmp_path):
    source = tmp_path / "source"
    _seed_home(source)
    history = source / "organize_history"
    history.mkdir()
    (history / "organize-large.json").write_text(
        json.dumps({"version": 1, "items": [], "synthetic": "x" * MAX_FILE_BYTES}),
        encoding="utf-8",
    )
    destination = tmp_path / "oversized.zip"
    with pytest.raises(DataBackupError, match="预算"):
        export_backup(destination, source)
    assert not destination.exists()


def test_r2_04_export_enforces_shared_total_budget(tmp_path):
    source = tmp_path / "source"
    _seed_home(source)
    history = source / "organize_history"
    history.mkdir()
    per_file = 7 * 1024 * 1024
    for index in range(5):
        (history / f"organize-{index}.json").write_text(
            json.dumps({"version": 1, "items": [], "synthetic": "x" * per_file}),
            encoding="utf-8",
        )
    destination = tmp_path / "oversized-total.zip"
    with pytest.raises(DataBackupError, match="预算"):
        export_backup(destination, source)
    assert not destination.exists()


def test_r2_04_export_enforces_shared_member_budget(tmp_path):
    source = tmp_path / "source"
    _seed_home(source)
    history = source / "organize_history"
    history.mkdir()
    for index in range(MAX_BACKUP_MEMBERS):
        (history / f"organize-{index}.json").write_text(
            '{"version":1,"items":[]}', encoding="utf-8"
        )
    destination = tmp_path / "too-many-members.zip"
    with pytest.raises(DataBackupError, match="预算"):
        export_backup(destination, source)
    assert not destination.exists()


@pytest.mark.parametrize("mode", ["single", "total"])
def test_r2_04_restore_rejects_budget_before_decompressing(tmp_path, monkeypatch, mode):
    payloads: dict[str, bytes] = {}
    if mode == "single":
        payloads["records.json"] = b'{"version":2,"records":[]}' + b" " * MAX_FILE_BYTES
    else:
        member_size = 7 * 1024 * 1024
        for index in range(5):
            payloads[f"organize_history/organize-{index}.json"] = (
                b'{"version":1,"items":[]}' + b" " * (member_size - 22)
            )
    archive = tmp_path / f"over-budget-{mode}.zip"
    _write_archive(archive, payloads)

    calls = []
    original_read = zipfile.ZipExtFile.read

    def tracked_read(stream, *args, **kwargs):
        calls.append(1)
        return original_read(stream, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipExtFile, "read", tracked_read)
    with pytest.raises(RestoreValidationError, match="预算"):
        inspect_backup(archive)
    assert calls == []


def test_r2_04_exact_single_file_boundary_is_read_and_validated(tmp_path):
    payload = b'{"version":1,"items":[]}' + b" " * (
        MAX_FILE_BYTES - len(b'{"version":1,"items":[]}')
    )
    assert len(payload) == MAX_FILE_BYTES
    archive = tmp_path / "exact-boundary.zip"
    _write_archive(archive, {"organize_history/organize-boundary.json": payload})

    plan = inspect_backup(archive)

    assert plan["items"] == []
    assert plan["archived"][0]["bytes"] == MAX_FILE_BYTES


def test_r2_04_crc_mismatch_is_rejected(tmp_path):
    archive = tmp_path / "bad-crc.zip"
    _write_archive(archive, {"records.json": b'{"version":2,"records":[]}'})
    raw = bytearray(archive.read_bytes())
    offset = 0
    while True:
        header = raw.find(b"PK\x01\x02", offset)
        assert header >= 0
        name_length = int.from_bytes(raw[header + 28:header + 30], "little")
        name = bytes(raw[header + 46:header + 46 + name_length])
        if name == b"records.json":
            crc = int.from_bytes(raw[header + 16:header + 20], "little")
            raw[header + 16:header + 20] = (crc ^ 0xFFFFFFFF).to_bytes(4, "little")
            break
        offset = header + 4
    archive.write_bytes(raw)

    with pytest.raises(RestoreValidationError, match="无法读取"):
        inspect_backup(archive)


def test_r2_03_backup_and_restore_preserve_download_terminal_states(tmp_path):
    source = tmp_path / "source"
    _seed_home(source)
    queue = DownloadQueue(max_active=2)
    cancelled = _queue_task(
        queue,
        1001,
        STATUS_CANCELLED,
        error="用户取消",
        finished_at="2026-12-25T10:00:01",
    )
    failed = _queue_task(
        queue,
        1002,
        STATUS_FAILED,
        error="网络中断",
        finished_at="2026-12-25T10:00:02",
    )
    completed = _queue_task(
        queue,
        1003,
        STATUS_COMPLETED,
        path="/synthetic/final.ard",
        received=100,
        total=100,
        finished_at="2026-12-25T10:00:03",
    )
    downloading = _queue_task(
        queue,
        1004,
        STATUS_DOWNLOADING,
        path="/synthetic/partial.ard",
        received=35,
        total=100,
    )
    extracting = _queue_task(
        queue,
        1005,
        STATUS_EXTRACTING,
        received=100,
        total=100,
    )
    pending = _queue_task(queue, 1006, STATUS_PENDING)
    cancelling = _queue_task(queue, 1007, STATUS_CANCELLING, error="停止请求")
    expected_order = [
        task.task_id
        for task in (
            cancelled,
            failed,
            completed,
            downloading,
            extracting,
            pending,
            cancelling,
        )
    ]
    assert save_queue(queue, source / "download_queue.json")

    archive = export_backup(tmp_path / "queue-backup.zip", source)
    plan = inspect_backup(archive)
    queue_item = next(
        item for item in plan["items"] if item["path"] == "download_queue.json"
    )
    tasks = queue_item["value"]["tasks"]

    assert [task["task_id"] for task in tasks] == expected_order
    assert [task["status"] for task in tasks] == [
        STATUS_CANCELLED,
        STATUS_FAILED,
        STATUS_COMPLETED,
        STATUS_PENDING,
        STATUS_PENDING,
        STATUS_PENDING,
        STATUS_CANCELLED,
    ]
    assert tasks[0]["error"] == "用户取消"
    assert tasks[0]["finished_at"] == "2026-12-25T10:00:01"
    assert tasks[1]["error"] == "网络中断"
    assert tasks[2]["path"] == "/synthetic/final.ard"
    assert tasks[2]["received"] == tasks[2]["total"] == 100
    assert tasks[3]["path"] == "/synthetic/partial.ard"
    assert (tasks[3]["received"], tasks[3]["total"]) == (35, 100)
    assert tasks[4]["received"] == tasks[4]["total"] == 100
    assert [task.task_id for task in DownloadQueue.from_dict(queue_item["value"]).pending_tasks()] == [
        downloading.task_id,
        extracting.task_id,
        pending.task_id,
    ]

    target = tmp_path / "target"
    target.mkdir()
    restore_backup(plan, {"download_queue.json"}, target)
    restored = json.loads((target / "download_queue.json").read_text(encoding="utf-8"))
    assert restored["order"] == expected_order
    assert restored["tasks"] == tasks
