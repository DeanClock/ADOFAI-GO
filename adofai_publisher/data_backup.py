from __future__ import annotations

import hashlib
import json
import os
import stat
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any
from zipfile import ZIP_DEFLATED, ZipFile

from . import __version__
from .config import base_dir, validate_settings
from .download_tasks import DownloadTask, STATUS_CANCELLED, STATUS_CANCELLING
from .level_library import _validate_library_payload
from .models import Draft

BACKUP_FORMAT = "adofai-go-data-backup"
BACKUP_VERSION = 1
SENSITIVE_FIELDS = ("adofaitools_token", "obs_password", "pending_update")
SENSITIVE_KEY_PARTS = ("password", "passwd", "token", "cookie", "secret", "credential", "authorization", "session", "api_key", "apikey", "access_key")
MAX_BACKUP_BYTES = 32 * 1024 * 1024
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_BACKUP_MEMBERS = 64
DATA_FILES = (
    ("settings.json", "应用设置（已排除敏感字段）"),
    ("draft.json", "未完成投稿草稿"),
    ("records.json", "投稿历史"),
    ("level_library.json", "谱面库索引"),
    ("download_queue.json", "下载任务记录"),
)


class DataBackupError(Exception):
    pass


class UnsupportedBackupData(DataBackupError):
    pass


@dataclass(frozen=True)
class BackupItem:
    source: Path
    target: str
    description: str


def _safe_source(root: Path, path: Path) -> bool:
    try:
        path.relative_to(root)
        info = path.lstat()
    except (OSError, ValueError):
        return False
    if not stat.S_ISREG(info.st_mode) or path.is_symlink():
        return False
    current = path.parent
    while current != root:
        try:
            info = current.stat(follow_symlinks=False)
            if current.is_symlink() or (os.name == "nt" and info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                return False
        except OSError:
            return False
        current = current.parent
    try:
        root_info = root.stat(follow_symlinks=False)
        return not root.is_symlink() and not (
            os.name == "nt" and root_info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
        )
    except OSError:
        return False


def _history_items(root: Path) -> list[BackupItem]:
    folder = root / "organize_history"
    if not folder.is_dir() or folder.is_symlink():
        return []
    items = []
    try:
        candidates = sorted(folder.rglob("*"))
        for path in candidates:
            if path.suffix.lower() == ".json" and _safe_source(root, path):
                target = PurePosixPath("organize_history", *path.relative_to(folder).parts).as_posix()
                items.append(BackupItem(path, target, "磁盘整理历史与撤销清单"))
    except OSError:
        return []
    return items


def backup_items(root: Path | str | None = None) -> list[BackupItem]:
    root = Path(root) if root is not None else base_dir()
    items = [BackupItem(root / name, name, description) for name, description in DATA_FILES]
    items.extend(_history_items(root))
    return [item for item in items if _safe_source(root, item.source)]


def preview_backup(root: Path | str | None = None) -> dict[str, Any]:
    items = backup_items(root)
    return {
        "count": len(items),
        "size": sum(item.source.stat().st_size for item in items),
        "names": [item.target for item in items],
        "description": "、".join(description for _, description in DATA_FILES) + "及整理撤销记录。",
    }


def _without_sensitive(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _without_sensitive(item)
            for key, item in value.items()
            if not any(part in str(key).lower() for part in SENSITIVE_KEY_PARTS)
        }
    if isinstance(value, list):
        return [_without_sensitive(item) for item in value]
    return value


def _is_archived_history_path(name: Any) -> bool:
    if not isinstance(name, str) or not name or name.startswith(("/", "\\")):
        return False
    parts = name.split("/")
    if len(parts) < 2 or parts[0] != "organize_history" or not parts[-1].lower().endswith(".json"):
        return False
    return all(
        part not in ("", ".", "..")
        and ":" not in part
        and "\\" not in part
        and not any(ord(char) < 32 for char in part)
        for part in parts
    )


def _normalize_history_payload(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict) or not isinstance(raw.get("items"), list) or raw.get("version") not in (1, 2, 3):
        raise ValueError("整理历史缺少 items 列表。")
    if raw.get("version") == 3 and raw.get("mode") not in ("organize", "undo"):
        raise ValueError("整理历史 mode 无法识别。")
    cleaned = _without_sensitive(raw)
    cleaned["status"] = "archived"
    for row in cleaned["items"]:
        if isinstance(row, dict) and row.get("status") == "pending":
            row["status"] = "archived"
    cleaned["backup_note"] = "这是个人备份中的历史记录，不是已确认可执行的撤销计划；恢复前必须重新核对当前路径与文件身份。"
    return cleaned


def _normalize_download_queue_payload(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict) or not isinstance(raw.get("tasks"), list):
        raise ValueError("下载任务记录缺少 tasks 列表。")
    normalized = dict(raw)
    tasks = []
    for row in raw["tasks"]:
        try:
            task = DownloadTask.from_dict(row)
        except (ValueError, TypeError, AttributeError, OverflowError) as exc:
            raise ValueError(f"下载任务格式异常：{exc}") from exc
        if task is None:
            raise ValueError("下载任务含无法识别的记录。")
        status = STATUS_CANCELLED if row.get("status") == STATUS_CANCELLING else task.status
        tasks.append({**row, "status": status})
    normalized["tasks"] = tasks
    return normalized


def _normalize_payload(item: BackupItem) -> Any:
    if item.target not in {name for name, _description in DATA_FILES} and not _is_archived_history_path(item.target):
        raise UnsupportedBackupData("不支持的数据文件路径。")
    try:
        raw = json.loads(item.source.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError, TypeError, AttributeError, OverflowError) as exc:
        raise UnsupportedBackupData(f"{item.target} 无法读取：{exc}") from exc
    if item.target == "settings.json":
        if not isinstance(raw, dict):
            raise UnsupportedBackupData("设置文件应为 JSON 对象。")
        try:
            public = validate_settings({k: v for k, v in raw.items() if k not in SENSITIVE_FIELDS})
        except ValueError as exc:
            raise UnsupportedBackupData(f"设置格式异常：{exc}") from exc
        cleaned = _without_sensitive(public)
        for key in SENSITIVE_FIELDS:
            if key in raw:
                cleaned[key] = {"backup_excluded": True}
        return cleaned
    if item.target == "draft.json":
        try:
            if not isinstance(raw, dict):
                raise ValueError("草稿应为 JSON 对象。")
            Draft.from_dict(raw, strict=True)
            return _without_sensitive(raw)
        except (ValueError, TypeError, AttributeError, OverflowError) as exc:
            raise UnsupportedBackupData(f"草稿格式异常：{exc}") from exc
    if item.target == "records.json":
        if isinstance(raw, dict) and "records" in raw:
            raw = raw["records"]
        if not isinstance(raw, list) or any(not isinstance(row, dict) for row in raw):
            raise UnsupportedBackupData("投稿历史应为对象列表。")
        return {"version": 2, "records": [_without_sensitive(row) for row in raw]}
    if item.target == "level_library.json":
        try:
            _validate_library_payload(raw)
        except ValueError as exc:
            raise UnsupportedBackupData(f"谱面索引格式异常：{exc}") from exc
        return _without_sensitive(raw)
    if item.target == "download_queue.json":
        try:
            return _without_sensitive(_normalize_download_queue_payload(raw))
        except (ValueError, TypeError, AttributeError, OverflowError) as exc:
            raise UnsupportedBackupData(str(exc)) from exc
    if not _is_archived_history_path(item.target):
        raise UnsupportedBackupData("不支持的数据文件路径。")
    try:
        return _normalize_history_payload(raw)
    except (ValueError, TypeError, AttributeError, OverflowError) as exc:
        raise UnsupportedBackupData(str(exc)) from exc


def _validate_backup_budget(entries: list[tuple[str, bytes]], manifest: bytes) -> None:
    if len(entries) + 1 > MAX_BACKUP_MEMBERS:
        raise DataBackupError("备份成员数量超过安全导出预算，已停止导出。")
    if len(manifest) > MAX_FILE_BYTES:
        raise DataBackupError("备份清单超过单项安全导出预算，已停止导出。")
    total = len(manifest)
    for name, payload in entries:
        if len(payload) > MAX_FILE_BYTES:
            raise DataBackupError(f"{name} 超过单项安全导出预算，已停止导出。")
        total += len(payload)
        if total > MAX_BACKUP_BYTES:
            raise DataBackupError("备份总大小超过安全导出预算，已停止导出。")


def _write_new_archive(path: Path, entries: list[tuple[str, bytes]], manifest: bytes) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(path, flags, 0o600)
    try:
        with os.fdopen(descriptor, "w+b") as stream:
            with ZipFile(stream, "w", compression=ZIP_DEFLATED) as archive:
                for name, payload in entries:
                    archive.writestr(name, payload)
                archive.writestr("backup-manifest.json", manifest)
    except Exception:
        try:
            path.unlink()
        except OSError:
            pass
        raise


def export_backup(destination: Path | str, root: Path | str | None = None) -> Path:
    path = Path(destination).expanduser()
    if path.suffix.lower() != ".zip":
        raise DataBackupError("备份文件名必须使用 .zip 扩展名。")
    if not path.is_absolute():
        path = Path.cwd() / path
    path = Path(os.path.abspath(path))
    if not path.parent.is_dir() or path.parent.is_symlink():
        raise DataBackupError("请选择已经存在的备份保存目录。")
    entries = []
    records = []
    skipped = []
    for item in backup_items(root):
        try:
            payload = (json.dumps(_normalize_payload(item), ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        except UnsupportedBackupData as exc:
            skipped.append({"path": item.target, "reason": str(exc)})
            continue
        entries.append((item.target, payload))
        records.append({"path": item.target, "description": item.description, "bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest()})
    manifest = {
        "format": BACKUP_FORMAT,
        "version": BACKUP_VERSION,
        "application_version": __version__,
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "files": records,
        "skipped": skipped,
        "complete": not skipped,
        "excluded": ["浏览器配置与 Cookie", "登录令牌", "OBS WebSocket 密码", "待安装更新包", "日志", "谱面、音频与视频文件", "图片缓存"],
        "restore": "本备份仅供人工核对与后续受控恢复；导入前须备份现状并验证格式，不会自动覆盖数据。",
    }
    encoded_manifest = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    _validate_backup_budget(entries, encoded_manifest)
    try:
        _write_new_archive(path, entries, encoded_manifest)
        if path.stat().st_size > MAX_BACKUP_BYTES:
            raise DataBackupError("备份 ZIP 超过安全读取预算，已停止导出。")
        if path.stat().st_size > MAX_BACKUP_BYTES:
            raise DataBackupError("备份文件超过安全导出预算，未保留该备份。")
        with ZipFile(path) as archive:
            if archive.testzip() is not None or archive.read("backup-manifest.json") != encoded_manifest:
                raise DataBackupError("备份完整性核对失败，未保留该备份。")
            for name, payload in entries:
                if archive.read(name) != payload:
                    raise DataBackupError("备份内容核对失败，未保留该备份。")
    except FileExistsError as exc:
        raise DataBackupError("目标文件已存在，请选择新的文件名；未覆盖原文件。") from exc
    except OSError as exc:
        raise DataBackupError(f"备份写入失败：{exc}") from exc
    except Exception:
        try:
            path.unlink()
        except OSError:
            pass
        raise
    return path
