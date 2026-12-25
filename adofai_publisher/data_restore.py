from __future__ import annotations

import hashlib
import json
import os
import stat
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from zipfile import ZipFile

from .config import base_dir, validate_settings
from .modules import module_preferences
from .data_backup import (
    BACKUP_FORMAT,
    BACKUP_VERSION,
    DATA_FILES,
    MAX_BACKUP_BYTES,
    MAX_BACKUP_MEMBERS,
    MAX_FILE_BYTES,
    SENSITIVE_FIELDS,
    DataBackupError,
    _is_archived_history_path,
    _normalize_download_queue_payload,
    _normalize_history_payload,
    _without_sensitive,
)

RESTORABLE_FILES = tuple(name for name, _description in DATA_FILES)
READ_CHUNK_BYTES = 64 * 1024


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
        if root.is_symlink() or (os.name == "nt" and info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise RestoreValidationError("数据目录包含重解析点，已停止恢复。")
    except OSError as exc:
        raise RestoreValidationError(f"数据目录不可用：{exc}") from exc


def _safe_member_name(name: Any) -> bool:
    if not isinstance(name, str) or not name or name.startswith(("/", "\\")):
        return False
    parts = name.split("/")
    return all(
        part not in ("", ".", "..")
        and ":" not in part
        and "\\" not in part
        and not any(ord(char) < 32 for char in part)
        for part in parts
    )


def _read_archive_member(archive: ZipFile, info: Any, prior_bytes: int) -> bytes:
    chunks = []
    size = 0
    try:
        with archive.open(info) as stream:
            while True:
                chunk = stream.read(READ_CHUNK_BYTES)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_FILE_BYTES or prior_bytes + size > MAX_BACKUP_BYTES:
                    raise RestoreValidationError("备份超过安全读取预算，已停止恢复。")
                if size > info.file_size:
                    raise RestoreValidationError(f"备份成员长度异常：{info.filename}")
                chunks.append(chunk)
    except RestoreValidationError:
        raise
    except Exception as exc:
        raise RestoreValidationError(f"备份成员无法读取：{info.filename}；{exc}") from exc
    if size != info.file_size:
        raise RestoreValidationError(f"备份成员长度异常：{info.filename}")
    return b"".join(chunks)


def _archive_entries(archive: ZipFile) -> dict[str, bytes]:
    infos = archive.infolist()
    names = [info.filename for info in infos]
    if len(names) != len(set(names)):
        raise RestoreValidationError("备份包含重复成员，已停止恢复。")
    if len(infos) > MAX_BACKUP_MEMBERS:
        raise RestoreValidationError("备份超过安全读取预算，已停止恢复。")
    total = 0
    for info in infos:
        name = info.filename
        if not _safe_member_name(name):
            raise RestoreValidationError("备份含不安全的成员路径，已停止恢复。")
        if name == "backup-manifest.json":
            allowed_name = True
        else:
            allowed_name = name in RESTORABLE_FILES or _is_archived_history_path(name)
        if not allowed_name:
            raise RestoreValidationError("备份含不支持的数据文件，已停止恢复。")
        if info.is_dir() or info.flag_bits & 1 or info.compress_type != 8 or info.create_system == 3 and info.external_attr >> 16 & 0o170000 != 0o100000:
            raise RestoreValidationError(f"不支持的备份成员：{name}")
        if info.file_size < 0 or info.file_size > MAX_FILE_BYTES or total + info.file_size > MAX_BACKUP_BYTES:
            raise RestoreValidationError("备份超过安全读取预算，已停止恢复。")
        total += info.file_size
    result = {}
    actual_total = 0
    for info in infos:
        payload = _read_archive_member(archive, info, actual_total)
        actual_total += len(payload)
        result[info.filename] = payload
    return result


def _validated_json(name: str, payload: bytes) -> Any:
    try:
        value = json.loads(payload.decode("utf-8"))
    except (UnicodeError, ValueError) as exc:
        raise RestoreValidationError(f"{name} 不是有效 JSON：{exc}") from exc
    if name == "settings.json":
        if not isinstance(value, dict):
            raise RestoreValidationError("设置文件应为 JSON 对象。")
        try:
            return validate_settings({k: v for k, v in value.items() if k not in SENSITIVE_FIELDS})
        except ValueError as exc:
            raise RestoreValidationError(f"设置格式异常：{exc}") from exc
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
        try:
            value = _normalize_download_queue_payload(value)
        except (ValueError, TypeError, AttributeError, OverflowError) as exc:
            raise RestoreValidationError(str(exc)) from exc
    elif _is_archived_history_path(name):
        try:
            value = _normalize_history_payload(value)
        except (ValueError, TypeError, AttributeError, OverflowError) as exc:
            raise RestoreValidationError(str(exc)) from exc
    return _without_sensitive(value)


def inspect_backup(path: Path | str) -> dict[str, Any]:
    archive_path = Path(path)
    if not _safe_regular_file(archive_path) or archive_path.stat().st_size > MAX_BACKUP_BYTES:
        raise RestoreValidationError("请选择普通 ZIP 备份文件。")
    try:
        with ZipFile(archive_path) as archive:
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
    archived = []
    for row in rows:
        name = row.get("path")
        if not isinstance(name, str):
            raise RestoreValidationError("备份清单格式异常。")
        restorable = name in RESTORABLE_FILES
        history = _is_archived_history_path(name)
        if (not restorable and not history) or name in expected or name not in entries:
            raise RestoreValidationError("备份清单包含不支持或缺失的数据文件。")
        payload = entries[name]
        if not isinstance(row.get("sha256"), str) or not hashlib.sha256(payload).hexdigest() == row["sha256"] or row.get("bytes") != len(payload):
            raise RestoreValidationError(f"{name} 与备份清单摘要不一致。")
        cleaned = _validated_json(name, payload)
        expected.add(name)
        if history:
            archived.append(
                {
                    "path": name,
                    "description": "整理历史（只读归档）",
                    "bytes": len(payload),
                    "sha256": row["sha256"],
                    "value": cleaned,
                }
            )
        else:
            items.append({"path": name, "description": next(description for candidate, description in DATA_FILES if candidate == name), "bytes": len(payload), "value": cleaned})
    if set(entries) != expected:
        raise RestoreValidationError("备份包含清单之外的文件，已停止恢复。")
    return {
        "created_at": str(manifest.get("created_at") or ""),
        "application_version": str(manifest.get("application_version") or ""),
        "items": items,
        "archived": archived,
    }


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


def restore_backup(
    plan: dict[str, Any], selected: set[str], root: Path | str | None = None, *,
    local_settings: dict[str, Any] | None = None,
    apply_runtime: Callable[[], None] | None = None,
    rollback_runtime: Callable[[], None] | None = None,
) -> dict[str, Any]:
    root = Path(root) if root is not None else base_dir()
    if not selected or not selected.issubset(RESTORABLE_FILES) or not selected.issubset({item["path"] for item in plan.get("items", [])}):
        raise RestoreValidationError("请选择备份中至少一项可恢复的数据。")
    _safe_root(root)
    items = [dict(item) for item in plan["items"] if item["path"] in selected]
    snapshots = {}
    for item in items:
        if item["path"] == "settings.json":
            # 在写入前再核对用户确认的计划，敏感字段只取本机当前值。
            value = _validated_json("settings.json", json.dumps(item["value"]).encode())
            if local_settings is not None:
                value.update({key: local_settings[key] for key in SENSITIVE_FIELDS if key in local_settings})
            item["value"] = value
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
    runtime_started = False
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
        if apply_runtime is not None:
            runtime_started = True
            apply_runtime()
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
        if runtime_started and rollback_runtime is not None:
            try:
                rollback_runtime()
            except Exception as exc:
                rollback_errors.append(f"界面重载失败，请重新启动程序：{exc}")
        if rollback_errors:
            raise OSError(f"恢复失败，部分操作未能回滚。现状备份保存在 {safety}。" + "；".join(rollback_errors))
        raise OSError(f"恢复失败，已回滚所选文件。恢复前备份保存在 {safety}。")
    return receipt
