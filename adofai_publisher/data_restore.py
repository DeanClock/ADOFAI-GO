from __future__ import annotations

import hashlib
import json
import os
import stat
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any
from zipfile import ZipFile

from .config import DEFAULT_SETTINGS, base_dir
from .modules import module_preferences
from .data_backup import BACKUP_FORMAT, BACKUP_VERSION, DATA_FILES, DataBackupError, _without_sensitive
from .download_tasks import STATUS_PENDING

MAX_BACKUP_BYTES = 32 * 1024 * 1024
MAX_FILE_BYTES = 8 * 1024 * 1024
RESTORABLE_FILES = tuple(name for name, _description in DATA_FILES)


class RestoreValidationError(DataBackupError):
    pass


def _safe_regular_file(path: Path) -> bool:
    try:
        info = path.lstat()
        if os.name == "nt" and info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return False
        return stat.S_ISREG(info.st_mode) and not path.is_symlink()
    except OSError:
        return False


def _safe_root(root: Path) -> None:
    try:
        info = root.stat(follow_symlinks=False)
        if root.is_symlink() or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise RestoreValidationError("数据目录包含重解析点，已停止恢复。")
    except OSError as exc:
        raise RestoreValidationError(f"数据目录不可用：{exc}") from exc


def _archive_entries(archive: ZipFile) -> dict[str, bytes]:
    infos = archive.infolist()
    names = [info.filename for info in infos]
    if len(names) != len(set(names)) or len(infos) > 64:
        raise RestoreValidationError("备份包含重复或过多成员，已停止恢复。")
    result = {}
    total = 0
    for info in infos:
        name = info.filename
        parts = PurePosixPath(name).parts
        if not name or name.startswith(("/", "\\")) or ".." in parts or any(":" in part or not part or part in (".", "\\") for part in parts):
            raise RestoreValidationError("备份含不安全的成员路径，已停止恢复。")
        if name == "backup-manifest.json":
            allowed_name = True
        else:
            allowed_name = name in RESTORABLE_FILES
        if not allowed_name:
            raise RestoreValidationError("备份含不支持的数据文件，已停止恢复。")
        if info.is_dir() or info.flag_bits & 1 or info.compress_type != 8 or info.create_system == 3 and info.external_attr >> 16 & 0o170000 != 0o100000:
            raise RestoreValidationError(f"不支持的备份成员：{name}")
        if info.file_size < 0 or info.file_size > MAX_FILE_BYTES or total + info.file_size > MAX_BACKUP_BYTES:
            raise RestoreValidationError("备份超过安全读取预算，已停止恢复。")
        total += info.file_size
        try:
            payload = archive.read(info)
        except Exception as exc:
            raise RestoreValidationError(f"备份成员无法读取：{name}；{exc}") from exc
        if len(payload) != info.file_size:
            raise RestoreValidationError(f"备份成员长度异常：{name}")
        result[name] = payload
    return result


def _validated_json(name: str, payload: bytes) -> Any:
    try:
        value = json.loads(payload.decode("utf-8"))
    except (UnicodeError, ValueError) as exc:
        raise RestoreValidationError(f"{name} 不是有效 JSON：{exc}") from exc
    if name == "settings.json":
        if not isinstance(value, dict) or set(value) - set(DEFAULT_SETTINGS):
            raise RestoreValidationError("设置包含本版本不支持的字段。")
        if module_preferences(value)[1]:
            raise RestoreValidationError("功能与个性化设置格式异常。")
        return {key: item for key, item in value.items() if key not in ("adofaitools_token", "obs_password", "pending_update")}
    if name == "draft.json":
        from .models import Draft
        try:
            Draft.from_dict(value, strict=True)
        except (ValueError, TypeError, AttributeError, OverflowError) as exc:
            raise RestoreValidationError(f"草稿格式异常：{exc}") from exc
    elif name == "records.json":
        rows = value.get("records") if isinstance(value, dict) else value
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise RestoreValidationError("投稿历史格式异常。")
        value = {"version": 2, "records": rows}
    elif name == "level_library.json":
        from .level_library import _validate_library_payload
        try:
            _validate_library_payload(value)
        except ValueError as exc:
            raise RestoreValidationError(f"谱面索引格式异常：{exc}") from exc
    elif name == "download_queue.json":
        from .download_tasks import DownloadTask
        if not isinstance(value, dict) or not isinstance(value.get("tasks"), list):
            raise RestoreValidationError("下载队列格式异常。")
        for row in value["tasks"]:
            try:
                task = DownloadTask.from_dict(row)
            except (ValueError, TypeError, AttributeError, OverflowError) as exc:
                raise RestoreValidationError(f"下载任务格式异常：{exc}") from exc
            if task is None:
                raise RestoreValidationError("下载任务含无法识别的记录。")
        value = dict(value)
        value["tasks"] = [dict(row, status=STATUS_PENDING) if row.get("status") != "completed" else row for row in value["tasks"]]
    return _without_sensitive(value)


def inspect_backup(path: Path | str) -> dict[str, Any]:
    archive_path = Path(path)
    if not _safe_regular_file(archive_path) or archive_path.stat().st_size > MAX_BACKUP_BYTES:
        raise RestoreValidationError("请选择普通 ZIP 备份文件。")
    try:
        with ZipFile(archive_path) as archive:
            if archive.testzip() is not None:
                raise RestoreValidationError("ZIP 完整性校验失败。")
            entries = _archive_entries(archive)
    except RestoreValidationError:
        raise
    except Exception as exc:
        raise RestoreValidationError(f"无法读取备份：{exc}") from exc
    try:
        manifest = json.loads(entries["backup-manifest.json"])
    except (KeyError, UnicodeError, ValueError) as exc:
        raise RestoreValidationError("备份缺少有效清单。") from exc
    if not isinstance(manifest, dict) or manifest.get("format") != BACKUP_FORMAT or manifest.get("version") != BACKUP_VERSION:
        raise RestoreValidationError("这不是受支持的 ADOFAI GO 数据备份。")
    rows = manifest.get("files")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise RestoreValidationError("备份清单格式异常。")
    expected = {"backup-manifest.json"}
    items = []
    for row in rows:
        name = row.get("path")
        if name not in RESTORABLE_FILES or name in expected or name not in entries:
            raise RestoreValidationError("备份清单包含不支持或缺失的数据文件。")
        payload = entries[name]
        if not isinstance(row.get("sha256"), str) or not hashlib.sha256(payload).hexdigest() == row["sha256"] or row.get("bytes") != len(payload):
            raise RestoreValidationError(f"{name} 与备份清单摘要不一致。")
        cleaned = _validated_json(name, payload)
        expected.add(name)
        items.append({"path": name, "description": next(description for candidate, description in DATA_FILES if candidate == name), "bytes": len(payload), "value": cleaned})
    if set(entries) != expected:
        raise RestoreValidationError("备份包含清单之外的文件，已停止恢复。")
    return {"created_at": str(manifest.get("created_at") or ""), "application_version": str(manifest.get("application_version") or ""), "items": items}


def _write_atomic(target: Path, payload: bytes) -> Path:
    temporary = target.with_name(target.name + ".restore-tmp")
    if temporary.exists() or temporary.is_symlink():
        raise OSError(f"临时文件已存在，未覆盖：{temporary.name}")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    if temporary.read_bytes() != payload:
        raise OSError("恢复临时文件核对失败。")
    try:
        os.replace(temporary, target)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    if target.read_bytes() != payload:
        raise OSError("恢复后的文件核对失败。")
    return target


def restore_backup(plan: dict[str, Any], selected: set[str], root: Path | str | None = None) -> dict[str, Any]:
    root = Path(root) if root is not None else base_dir()
    if not selected or not selected.issubset({item["path"] for item in plan.get("items", [])}):
        raise RestoreValidationError("请选择备份中至少一项可恢复的数据。")
    _safe_root(root)
    items = [item for item in plan["items"] if item["path"] in selected]
    snapshots = {}
    for item in items:
        target = root / item["path"]
        if target.exists() and not _safe_regular_file(target):
            raise RestoreValidationError(f"目标不是普通文件，未覆盖：{item['path']}")
        snapshots[item["path"]] = target.read_bytes() if target.is_file() else None
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    safety = root / "restore_backups" / stamp
    safety.mkdir(parents=True, exist_ok=False)
    try:
        for name, original in snapshots.items():
            if original is not None:
                _write_atomic(safety / name, original)
    except Exception:
        raise OSError("现状备份未完成，未恢复任何数据。")
    completed = []
    try:
        for item in items:
            value = item["value"]
            if item["path"] == "settings.json" and snapshots["settings.json"]:
                try:
                    current = json.loads(snapshots["settings.json"])
                except (ValueError, UnicodeError):
                    current = None
                if isinstance(current, dict):
                    prefs, damaged = module_preferences(current)
                    if not damaged:
                        value = {**{k: v for k, v in prefs.items() if k in current}, **value}
            payload = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            _write_atomic(root / item["path"], payload)
            completed.append(item["path"])
        receipt = {"restored": completed, "safety_backup": str(safety), "created_at": datetime.now().astimezone().isoformat(timespec="seconds")}
        (safety / "restore-result.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        rollback_errors = []
        for name, original in snapshots.items():
            try:
                if original is None:
                    (root / name).unlink(missing_ok=True)
                else:
                    _write_atomic(root / name, original)
            except OSError as exc:
                rollback_errors.append(f"{name}: {exc}")
        if rollback_errors:
            raise OSError("恢复写入失败，部分文件未能回滚；现状备份仍在：" + "；".join(rollback_errors))
        raise OSError("恢复写入失败，已回滚所选文件；恢复前备份已保留。")
    return receipt
