from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
import re
import shutil
import time
import uuid
import zipfile
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .ard_parser import parse_ard
from .level_library import LevelLibraryDB, is_archive_source
from .level_paths import entry_band, entry_category, target_chart_folder
from .models import LevelInfo

logger = logging.getLogger(__name__)

STATUS_LABELS = {
    "move": "可移动",
    "same": "已就位",
    "conflict": "冲突",
    "skip": "跳过",
}

_LAYOUT_FOLDER_NAMES = {
    "p",
    "g",
    "u",
    "unranked",
    "censored",
    "impossible",
    "未评级",
    "未匹配",
    "-2and未评级",
    "2and未评级",
}
_BAND_FOLDER_RE = re.compile(r"^[pgu]\d{1,2}$", re.IGNORECASE)


class OrganizeCancelled(RuntimeError):
    pass


def _check_cancel(cancel_event=None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise OrganizeCancelled("磁盘整理预览已取消")


@dataclass
class OrganizeItem:
    key: str
    song: str
    source_folder: str
    target_folder: str
    source_path: str
    target_path: str
    old_category: str
    old_band: str
    old_collection: str
    status: str
    message: str = ""
    new_key: str = ""
    unit_type: str = "directory"
    source_identity: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "song": self.song,
            "source_folder": self.source_folder,
            "target_folder": self.target_folder,
            "source_path": self.source_path,
            "target_path": self.target_path,
            "old_category": self.old_category,
            "old_band": self.old_band,
            "old_collection": self.old_collection,
            "status": self.status,
            "message": self.message,
            "new_key": self.new_key,
            "unit_type": self.unit_type,
            "source_identity": self.source_identity,
        }


@dataclass
class OrganizePlan:
    root: str
    items: list[OrganizeItem] = field(default_factory=list)

    @property
    def move_items(self) -> list[OrganizeItem]:
        return [item for item in self.items if item.status == "move"]

    def counts(self) -> dict[str, int]:
        result = {key: 0 for key in STATUS_LABELS}
        for item in self.items:
            result[item.status] = result.get(item.status, 0) + 1
        return result


@dataclass
class OrganizeResult:
    mode: str
    moved: int = 0
    failed: int = 0
    conflicts: int = 0
    skipped: int = 0
    manifest_path: str = ""
    backup_path: str = ""
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "moved": self.moved,
            "failed": self.failed,
            "conflicts": self.conflicts,
            "skipped": self.skipped,
            "manifest_path": self.manifest_path,
            "backup_path": self.backup_path,
            "errors": list(self.errors),
        }


def _within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


def _is_layout_folder(name: str) -> bool:
    text = (name or "").strip()
    return text.casefold() in _LAYOUT_FOLDER_NAMES or bool(
        _BAND_FOLDER_RE.match(text)
    )


def infer_organize_root(entries: list[dict[str, Any]]) -> Path | None:
    folders: list[str] = []
    for entry in entries:
        folder = str(entry.get("folder") or "").strip()
        if not folder:
            path = str(entry.get("path") or "").strip()
            folder = str(Path(path).parent) if path else ""
        if folder and Path(folder).is_dir():
            folders.append(str(Path(folder)))
    if len(folders) < 2:
        return None
    home = Path.home().resolve()
    counts: dict[Path, int] = {}
    for folder in folders:
        try:
            current = Path(folder).resolve()
        except OSError:
            continue
        while current != current.parent:
            if current == home:
                break
            if (
                current not in home.parents
                and not _is_layout_folder(current.name)
            ):
                counts[current] = counts.get(current, 0) + 1
            current = current.parent
    if not counts:
        return None
    highest = max(counts.values())
    if highest < 2:
        return None
    best = {path for path, count in counts.items() if count == highest}
    deepest = [
        path
        for path in best
        if not any(path != other and path in other.parents for other in best)
    ]
    if len(deepest) != 1:
        return None
    result = deepest[0]
    if result == home or result in home.parents:
        return None
    return result


def _journal_file_state(path: Path) -> tuple[int, ...] | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    # Windows 短时占用时只重试同一份记录的替换，不重复整理或撤销操作。
    before = _journal_file_state(temp), _journal_file_state(path)
    for delay in (0.02, 0.05, 0.1, None):
        try:
            temp.replace(path)
            return
        except PermissionError as exc:
            if delay is None or getattr(exc, "winerror", None) not in (5, 32, 33):
                raise
            time.sleep(delay)
            if before[0] is None or before != (_journal_file_state(temp), _journal_file_state(path)):
                raise


def _safe_chain(path: Path) -> None:
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("整理路径必须为不含上级跳转的绝对路径")
    for current in reversed((path, *path.parents)):
        try:
            info = current.lstat()
        except FileNotFoundError:
            continue
        if current.is_symlink() or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("整理路径不支持符号链接或目录联接")
        if current != path and not current.is_dir():
            raise ValueError("整理路径的父级不是普通目录")


def _entry_unit(entry: dict[str, Any]) -> tuple[str, Path]:
    path = Path(str(entry.get("path") or ""))
    if is_archive_source(path):
        return "archive", path
    return "directory", Path(str(entry.get("folder") or path.parent))


def _overlap(first: Path, second: Path) -> bool:
    return _resolved_overlap(first.resolve(), second.resolve())


def _resolved_overlap(first: Path, second: Path) -> bool:
    return first.is_relative_to(second) or second.is_relative_to(first)


def _location_entries(db: LevelLibraryDB, cancel_event=None) -> list[tuple[str, Path]]:
    entries = db.all()
    if db.path.is_file():
        payload = json.loads(db.path.read_text(encoding="utf-8"))
        disk_entries = payload.get("entries") if isinstance(payload, dict) else None
        if not isinstance(disk_entries, dict):
            raise ValueError("谱面库磁盘记录无法验证，请刷新后重试")
        entries.extend(dict(entry, key=str(other_key)) for other_key, entry in disk_entries.items()
                       if isinstance(entry, dict))
    locations: dict[tuple[str, str], Path] = {}
    for entry in entries:
        _check_cancel(cancel_event)
        if not entry.get("path") and not entry.get("folder"):
            continue
        if not entry.get("folder") and not Path(str(entry.get("path") or "")).exists():
            continue
        _, unit = _entry_unit(entry)
        token = (str(entry.get("key") or ""), str(unit).casefold())
        if token not in locations:
            locations[token] = unit.resolve()
    return [(key, value) for (key, _path), value in locations.items()]


def _guard_locations(db: LevelLibraryDB, key: str, unit_type: str,
                     source: Path, target: Path, target_folder: Path,
                     include_wrapper: bool = True,
                     locations: list[tuple[str, Path]] | None = None,
                     cancel_event=None) -> None:
    source = source.resolve()
    destination = (target_folder if unit_type == "archive" and include_wrapper else target).resolve()
    for other_key, other_source in _location_entries(db) if locations is None else locations:
        _check_cancel(cancel_event)
        if other_key == key:
            continue
        if _resolved_overlap(source, other_source):
            raise ValueError("源位置与其他条目重叠，不能夹带谱面")
        if _resolved_overlap(destination, other_source):
            raise ValueError("目标位置与其他条目重叠")


def build_organize_plan(db: LevelLibraryDB, root: Path | str, *,
                        _verify_sources: bool = True, cancel_event=None) -> OrganizePlan:
    _check_cancel(cancel_event)
    root_path = Path(root).absolute()
    items: list[OrganizeItem] = []
    for entry in db.all():
        _check_cancel(cancel_event)
        key = str(entry.get("key") or "")
        category = entry_category(entry)
        band = entry_band(entry)
        collection = str(entry.get("collection") or "").strip()
        song = str(entry.get("song") or "").strip()
        path_text = str(entry.get("path") or "").strip()
        source_folder = Path(
            str(entry.get("folder") or (Path(path_text).parent if path_text else ""))
        )
        if not song:
            song = source_folder.name or "(未命名)"

        source_path = Path(path_text) if path_text else source_folder / "(未知谱面)"
        unit_type, _source_unit = _entry_unit(entry)
        source_identity: dict[str, Any] = {}
        target_folder = source_folder
        target_path = source_path
        status = "move"
        message = ""

        if not key:
            status = "skip"
            message = "条目缺少内部编号"
        elif not path_text:
            status = "skip"
            message = "条目缺少主谱面路径"
        elif not str(source_folder):
            status = "skip"
            message = "条目缺少所在目录"
        elif unit_type == "directory" and source_folder.resolve() == root_path.resolve():
            status = "skip"
            message = "不能移动谱面根目录"
        elif unit_type == "directory" and _within(root_path, source_folder):
            status = "skip"
            message = "源目录包含谱面根目录，不能移动"
        elif not source_folder.is_dir():
            status = "skip"
            message = "源目录不存在"
        else:
            level = LevelInfo.from_dict(entry)
            if level is None:
                status = "skip"
                message = "无法读取谱面信息"
            else:
                level.song = song
                try:
                    target_folder = target_chart_folder(
                        root_path,
                        level,
                        category,
                        band,
                        collection,
                    )
                    _safe_chain(root_path)
                    _safe_chain(source_folder)
                    _safe_chain(source_path)
                    _safe_chain(target_folder)
                    relative = source_path.resolve().relative_to(source_folder.resolve())
                    if unit_type == "archive" and source_path.parent.resolve() != source_folder.resolve():
                        raise ValueError("压缩包路径与所在目录不符")
                    target_path = target_folder / relative
                    if _verify_sources:
                        if unit_type == "archive":
                            source_identity = _archive_identity(source_path, cancel_event=cancel_event)
                        else:
                            source_identity = _folder_identity(source_folder, source_path, cancel_event=cancel_event)
                            _tree_paths(source_folder, cancel_event=cancel_event)
                    if target_folder.resolve() == source_folder.resolve():
                        status = "same"
                        message = "已在目标目录"
                    elif target_folder.exists():
                        status = "conflict"
                        message = "目标目录已存在"
                except (OSError, ValueError) as exc:
                    status = "conflict"
                    message = str(exc)

        items.append(
            OrganizeItem(
                key=key,
                song=song,
                source_folder=str(source_folder) if str(source_folder) else "",
                target_folder=str(target_folder) if str(target_folder) else "",
                source_path=str(source_path) if path_text else "",
                target_path=str(target_path) if path_text else "",
                old_category=category,
                old_band=band,
                old_collection=collection,
                status=status,
                message=message,
                unit_type=unit_type,
                source_identity=source_identity,
            )
        )

    eligible = [item for item in items if item.status in {"move", "same"}]
    try:
        locations = _location_entries(db, cancel_event=cancel_event)
        targets = {}
        for item in eligible:
            _check_cancel(cancel_event)
            targets[id(item)] = Path(item.target_folder).resolve()
    except (OSError, ValueError) as exc:
        for item in eligible:
            item.status, item.message = "conflict", str(exc)
        return OrganizePlan(root=str(root_path), items=items)
    for item in eligible:
        _check_cancel(cancel_event)
        if item.status not in {"move", "same"}:
            continue
        source = Path(item.source_path if item.unit_type == "archive" else item.source_folder)
        target = Path(item.target_path if item.unit_type == "archive" else item.target_folder)
        try:
            if item.status == "move":
                _row_paths(item.to_dict(), root_path)
            _guard_locations(db, item.key, item.unit_type, source, target,
                             Path(item.target_folder), locations=locations,
                             cancel_event=cancel_event)
            for other in eligible:
                _check_cancel(cancel_event)
                if other is item:
                    continue
                if _resolved_overlap(targets[id(item)], targets[id(other)]):
                    raise ValueError("多个条目的目标目录重叠")
        except (OSError, ValueError) as exc:
            item.status = "conflict"
            item.message = str(exc)

    return OrganizePlan(root=str(root_path), items=items)


def _manifest_stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S-%f")


# 意图状态必须在目录改名之前持久化，直到索引提交成功才结束。
_RECOVERABLE = {"moving", "moved", "undoing"}
# Recovery identifies the chart, not the entire mutable metadata record. In
# particular tags, review notes, difficulty and counters may change concurrently.
_ENTRY_IDENTITY_FIELDS = ("song", "artist", "charter", "tuf_id", "added_at", "variant")


def _row_paths(row: dict[str, Any], root: Path) -> tuple[Path, Path, Path, Path]:
    if not root.is_absolute() or ".." in root.parts:
        raise ValueError("整理记录的谱面根目录不合法")
    paths = []
    for name in ("source_folder", "target_folder", "source_path", "target_path"):
        value = str(row.get(name) or "")
        path = Path(value)
        if not value or not path.is_absolute() or ".." in path.parts:
            raise ValueError("整理记录路径不合法")
        paths.append(path)
    source, target, source_path, target_path = paths
    unit_type = str(row.get("unit_type") or "directory")
    if unit_type not in {"archive", "directory"}:
        raise ValueError("整理记录的移动单元类型不合法")
    for path in (root, *paths):
        _safe_chain(path)
    if target.resolve() == root.resolve() or not _within(target, root):
        raise ValueError("目标目录超出谱面根目录")
    if unit_type == "archive":
        actual_path = source_path if source_path.exists() else target_path
        if (not is_archive_source(actual_path)
                or source_path.parent.resolve() != source.resolve()
                or target_path.parent.resolve() != target.resolve()
                or source_path.name != target_path.name):
            raise ValueError("压缩包移动单元路径不合法")
        if _overlap(source_path, target):
            raise ValueError("压缩包源位置与目标目录重叠")
    else:
        actual_path = source_path if source_path.exists() else target_path
        if row.get("unit_type") and is_archive_source(actual_path):
            raise ValueError("压缩包不能按目录移动")
        if _overlap(source, target):
            raise ValueError("源目录与目标目录不能互相包含")
        if source.resolve() == root.resolve() or _within(root, source):
            raise ValueError("源目录包含谱面根目录")
    if not _within(source_path, source) or not _within(target_path, target):
        raise ValueError("主谱面路径超出对应目录")
    if source_path.resolve().relative_to(source.resolve()) != target_path.resolve().relative_to(target.resolve()):
        raise ValueError("主谱面相对路径不一致")
    return source, target, source_path, target_path


def _folder_identity(folder: Path, chart: Path, cancel_event=None) -> dict[str, Any]:
    """原子同卷改名保持目录文件号；加主谱面摘要防止目录内容被替换。"""
    _safe_chain(folder)
    _safe_chain(chart)
    stat = folder.stat()
    # Windows 目录联接也是 reparse point，不能只用 is_symlink 判断。
    reparse = getattr(folder.lstat(), "st_file_attributes", 0) & 0x400
    if not stat.st_ino or reparse or folder.is_symlink() or chart.is_symlink() or not chart.is_file():
        raise ValueError("无法确认谱面目录身份")
    return {"device": stat.st_dev, "inode": stat.st_ino,
            "chart_sha256": _file_digest(chart, cancel_event=cancel_event)}


def _matching_entry(db: LevelLibraryDB, row: dict[str, Any], source: Path,
                    target: Path, source_path: Path, target_path: Path) -> tuple[str, dict[str, Any]]:
    snapshot = row.get("entry_before")
    keys = {str(row.get("key") or ""), str(row.get("new_key") or "")}
    candidates = []
    for key in keys - {""}:
        entry = db.get(key)
        if entry is None:
            continue
        location = (Path(str(entry.get("folder") or "")).resolve(),
                    Path(str(entry.get("path") or "")).resolve())
        if location not in ((source.resolve(), source_path.resolve()),
                            (target.resolve(), target_path.resolve())):
            raise ValueError("谱面库条目位置与整理记录不符")
        if isinstance(snapshot, dict):
            if any(entry.get(field) != snapshot.get(field) for field in _ENTRY_IDENTITY_FIELDS):
                raise ValueError("谱面库条目身份与整理记录不符")
        else:
            if str(entry.get("song") or "") != str(row.get("song") or ""):
                raise ValueError("旧整理记录的谱面身份不符")
            backup = Path(str(row.get("backup_path") or ""))
            if not backup.is_file():
                raise ValueError("旧整理记录缺少可验证的谱面库备份")
            try:
                payload = json.loads(backup.read_text(encoding="utf-8"))
                prior = payload.get("entries", {}).get(str(row.get("key") or ""))
            except (OSError, ValueError, AttributeError):
                prior = None
            if not isinstance(prior, dict):
                raise ValueError("旧整理记录的备份中没有源条目")
            for field in ("song", "tuf_id", "filename"):
                if prior.get(field) != entry.get(field):
                    raise ValueError("旧整理记录身份与谱面库备份不符")
            try:
                chart_path = source_path if source_path.is_file() else target_path
                profile = parse_ard(str(chart_path))
            except Exception as exc:
                raise ValueError("无法验证旧谱面身份") from exc
            if profile.error or (profile.song and profile.song != str(prior.get("song") or "")):
                raise ValueError("旧谱面内容与谱面库备份身份不符")
        if not db.matches_location_key(key, str(row.get("key") or ""), source, source_path):
            raise ValueError("源条目编号与整理记录不符")
        candidates.append((key, entry))
    if len(candidates) != 1:
        raise ValueError("谱面库中找不到唯一对应条目")
    key, entry = candidates[0]
    unit_type = str(row.get("unit_type") or "directory")
    _guard_locations(db, key, unit_type,
                     source_path if unit_type == "archive" else source,
                     target_path if unit_type == "archive" else target, target,
                     include_wrapper=False)
    return key, entry


def _directory_id(folder: Path) -> dict[str, int]:
    _safe_chain(folder)
    info = folder.lstat()
    if (not folder.is_dir() or folder.is_symlink()
            or getattr(info, "st_file_attributes", 0) & 0x400 or not info.st_ino):
        raise ValueError("暂存目录身份无法验证")
    return {"device": info.st_dev, "inode": info.st_ino}


def _file_id(path: Path) -> dict[str, int]:
    _safe_chain(path)
    info = path.lstat()
    if not path.is_file() or not info.st_ino:
        raise ValueError("压缩包不是可验证的普通文件")
    return {"device": info.st_dev, "inode": info.st_ino}


def _file_digest(path: Path, cancel_event=None) -> str:
    _check_cancel(cancel_event)
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            _check_cancel(cancel_event)
            digest.update(chunk)
    _check_cancel(cancel_event)
    return digest.hexdigest()


def _archive_identity(path: Path, cancel_event=None) -> dict[str, Any]:
    _check_cancel(cancel_event)
    identity = _file_id(path)
    if path.suffix.lower() == ".ard" and not zipfile.is_zipfile(path):
        raise ValueError("压缩包损坏或无法验证，不能整理")
    before = path.stat()
    digest = _file_digest(path, cancel_event=cancel_event)
    after = path.stat()
    if (_file_id(path) != identity
            or (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns)):
        raise ValueError("压缩包在校验期间发生变化")
    return {**identity, "size": after.st_size, "sha256": digest}


def _verify_archive(path: Path, identity: dict[str, Any]) -> None:
    if _archive_identity(path) != identity:
        raise ValueError("压缩包身份或内容与整理记录不符")


def _remove_archive(path: Path, identity: dict[str, Any]) -> None:
    if path.exists():
        _verify_archive(path, identity)
        path.unlink()


def _archive_wrapper(target: Path, row: dict[str, Any], persist) -> None:
    _safe_chain(target)
    if target.exists():
        raise ValueError("目标目录已存在")
    target.parent.mkdir(parents=True, exist_ok=True)
    _safe_chain(target.parent)
    target.mkdir()
    row["wrapper_identity"] = _directory_id(target)
    persist()


def _clean_archive_wrapper(target: Path, row: dict[str, Any], persist) -> None:
    if not target.exists():
        return
    identity = row.get("wrapper_identity")
    if not isinstance(identity, dict) or _directory_id(target) != identity:
        row["recovery_note"] = "身份未确认的目标目录已保留：" + str(target)
        persist()
        return
    if any(target.iterdir()):
        row["recovery_note"] = "含其他文件的目标目录已保留：" + str(target)
        persist()
        return
    target.rmdir()


def _retain_archive_stage(row: dict[str, Any], stage: Path, persist) -> None:
    retained = row.setdefault("retained_stages", [])
    if str(stage) not in retained:
        retained.append(str(stage))
    row["recovery_note"] = "未完整确认的压缩包暂存文件已保留：" + str(stage)
    persist()


def _relocate_archive(source: Path, target: Path, row: dict[str, Any], persist,
                      mode: str) -> None:
    _safe_chain(source)
    _safe_chain(target)
    transfer = row.get("transfer")
    resuming = (isinstance(transfer, dict) and transfer.get("mode") == mode
                and transfer.get("phase") != "complete")
    if not resuming:
        if target.exists():
            raise ValueError("目标压缩包已存在")
        _verify_archive(source, row["archive_identity"])
        try:
            source.rename(target)
            _verify_archive(target, row["archive_identity"])
            return
        except OSError as exc:
            if exc.errno != errno.EXDEV and getattr(exc, "winerror", None) != 17:
                raise
        transfer = {"mode": mode, "phase": "copying", "token": uuid.uuid4().hex,
                    "source_identity": deepcopy(row["archive_identity"])}
        row["transfer"] = transfer
        persist()
    stage, _retired = _copy_paths(transfer, source, target)
    identity = transfer.get("copy_identity")
    if target.exists():
        if not isinstance(identity, dict):
            raise ValueError("目标压缩包已存在，无法确认其副本身份")
        _verify_archive(target, identity)
    else:
        _verify_archive(source, transfer["source_identity"])
        ready = stage.exists() and isinstance(identity, dict)
        if ready:
            _verify_archive(stage, identity)
        else:
            if stage.exists():
                _retain_archive_stage(row, stage, persist)
                transfer["token"] = uuid.uuid4().hex
                stage, _retired = _copy_paths(transfer, source, target)
            transfer.pop("copy_identity", None)
            transfer.pop("stage_id", None)
            transfer["phase"] = "copying"
            persist()
            with stage.open("xb") as destination:
                transfer["stage_id"] = _file_id(stage)
                persist()
                with source.open("rb") as stream:
                    shutil.copyfileobj(stream, destination, 1024 * 1024)
                destination.flush()
                os.fsync(destination.fileno())
            copied = _archive_identity(stage)
            if ({name: copied[name] for name in ("device", "inode")} != transfer["stage_id"]
                    or any(copied[name] != transfer["source_identity"][name]
                           for name in ("size", "sha256"))):
                raise ValueError("跨卷压缩包复制校验失败，源文件已保留")
            _verify_archive(source, transfer["source_identity"])
            transfer["copy_identity"] = copied
            transfer["phase"] = "ready"
            persist()
        _safe_chain(target)
        if target.exists():
            raise ValueError("目标压缩包已存在")
        stage.rename(target)
    row["archive_identity"] = transfer["copy_identity"]
    transfer["phase"] = "published"
    persist()


def _finish_archive_copy(source: Path, target: Path, row: dict[str, Any], persist,
                         mode: str) -> None:
    transfer = row.get("transfer")
    if (not isinstance(transfer, dict) or transfer.get("mode") != mode
            or transfer.get("phase") == "complete"):
        return
    stage, retired = _copy_paths(transfer, source, target)
    _verify_archive(target, transfer["copy_identity"])
    if stage.exists():
        raise ValueError("发布后的压缩包暂存位置被重新占用，已保留")
    if source.exists():
        _verify_archive(source, transfer["source_identity"])
        if retired.exists():
            raise ValueError("压缩包清理暂存位置已被占用")
        source.rename(retired)
    _remove_archive(retired, transfer["source_identity"])
    transfer["phase"] = "complete"
    persist()


def _rollback_archive_copy(source: Path, target: Path, row: dict[str, Any], persist) -> bool:
    transfer = row.get("transfer")
    if (not isinstance(transfer, dict) or transfer.get("mode") != "apply"
            or transfer.get("phase") == "complete" or not source.is_file()):
        return False
    _verify_archive(source, transfer["source_identity"])
    if target.exists():
        if not isinstance(transfer.get("copy_identity"), dict):
            raise ValueError("目标压缩包无法确认为跨卷副本")
        _verify_archive(target, transfer["copy_identity"])
    stage, _retired = _copy_paths(transfer, source, target)
    if stage.exists():
        if isinstance(transfer.get("copy_identity"), dict):
            _verify_archive(stage, transfer["copy_identity"])
        else:
            _retain_archive_stage(row, stage, persist)
    return True


def _tree_inventory(folder: Path) -> dict[str, list[Any]]:
    """Fingerprint ordinary files/directories; refuse links and reparse points."""
    _directory_id(folder)
    inventory = {}
    for item in sorted(folder.rglob("*")):
        info = item.lstat()
        if item.is_symlink() or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("跨卷整理不支持符号链接或目录联接")
        relative = item.relative_to(folder).as_posix()
        if item.is_dir():
            value = [relative, "directory"]
        elif item.is_file():
            file_hash = hashlib.sha256()
            with item.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    file_hash.update(chunk)
            value = [relative, "file", info.st_size, file_hash.hexdigest()]
        else:
            raise ValueError("跨卷整理只支持普通文件和目录")
        inventory[relative] = value
    return inventory


def _tree_paths(folder: Path, cancel_event=None) -> None:
    _check_cancel(cancel_event)
    _directory_id(folder)
    for item in folder.rglob("*"):
        _check_cancel(cancel_event)
        info = item.lstat()
        if (item.is_symlink() or getattr(info, "st_file_attributes", 0) & 0x400
                or not (item.is_file() or item.is_dir())):
            raise ValueError("整理目录只支持普通文件和目录")
    _check_cancel(cancel_event)


def _tree_digest(folder: Path) -> str:
    digest = hashlib.sha256()
    for relative, value in _tree_inventory(folder).items():
        digest.update(json.dumps([relative, value], ensure_ascii=False).encode("utf-8") + b"\n")
    return digest.hexdigest()


def _copy_paths(transfer: dict[str, Any], source: Path, target: Path) -> tuple[Path, Path]:
    token = str(transfer.get("token") or "")
    if not re.fullmatch(r"[0-9a-f]{32}", token):
        raise ValueError("跨卷暂存标识无效")
    # Never trust arbitrary cleanup paths read from a manifest.
    stage = target.with_name(f".{target.name}.adofai-copy-{token}")
    retired = source.with_name(f".{source.name}.adofai-retired-{token}")
    for path in (source, target, stage, retired):
        _safe_chain(path)
    return stage, retired


def _verified_tree(folder: Path, identity: dict[str, Any], digest: str,
                   relative: Path) -> None:
    if (_folder_identity(folder, folder / relative) != identity
            or _tree_digest(folder) != digest):
        raise ValueError("跨卷谱面目录身份或文件内容已改变")


def _verify_owned(
    folder: Path, identity: dict[str, Any], inventory: dict[str, Any] | None = None
) -> None:
    expected = {name: identity.get(name) for name in ("device", "inode")}
    if _directory_id(folder) != expected:
        raise ValueError("暂存或清理目录已被其他目录占用")
    if inventory is not None:
        # A stop in rmtree can remove any subset. Surviving files must still
        # match the verified source; never delete new or edited user data.
        remaining = _tree_inventory(folder)
        if any(inventory.get(name) != value for name, value in remaining.items()):
            raise ValueError("待清理目录包含新增或修改的文件，已保留")


def _remove_owned(
    folder: Path, identity: dict[str, Any], inventory: dict[str, Any] | None = None
) -> None:
    if folder.exists():
        _verify_owned(folder, identity, inventory)
        shutil.rmtree(folder)


def _retain_unowned_stage(row: dict[str, Any], stage: Path, persist) -> None:
    # mkdir and its identity journal cannot commit atomically. An interrupted
    # unjournaled directory (even if empty) might now belong to someone else.
    # Keep it untouched, record its exact location, and use a new token on retry.
    retained = row.setdefault("retained_stages", [])
    if str(stage) not in retained:
        retained.append(str(stage))
    row["recovery_note"] = "身份未提交的暂存目录已保留，未删除：" + str(stage)
    persist()


def _relocate_folder(source: Path, target: Path, relative: Path,
                     row: dict[str, Any], persist, mode: str) -> None:
    """Fast same-volume rename; EXDEV uses an owned, verified destination stage.

    The source remains intact until the caller commits the index. Every directory
    created/retired by a copy has a journaled file ID; retries never guess ownership.
    """
    _safe_chain(source)
    _safe_chain(target)
    transfer = row.get("transfer")
    resuming = isinstance(transfer, dict) and transfer.get("mode") == mode and transfer.get("phase") != "complete"
    if not resuming:
        if target.exists():
            raise ValueError("目标目录已存在")
        _tree_paths(source)
        if _folder_identity(source, source / relative) != row["folder_identity"]:
            raise ValueError("谱面目录身份或主谱面内容已改变")
        try:
            source.rename(target)
            return
        except OSError as exc:
            if exc.errno != errno.EXDEV and getattr(exc, "winerror", None) != 17:
                raise
        transfer = {
            "mode": mode, "phase": "copying", "token": uuid.uuid4().hex,
            "source_identity": _folder_identity(source, source / relative),
            "tree_digest": _tree_digest(source),
            "source_inventory": _tree_inventory(source),
        }
        row["transfer"] = transfer
        persist()
    stage, _retired = _copy_paths(transfer, source, target)
    identity = transfer.get("copy_identity")
    if target.exists():
        if not isinstance(identity, dict):
            raise ValueError("目标目录已存在，无法确认其跨卷副本身份")
        _verified_tree(target, identity, transfer["tree_digest"], relative)
    else:
        _verified_tree(source, transfer["source_identity"], transfer["tree_digest"], relative)
        if stage.exists():
            if not isinstance(transfer.get("stage_id"), dict):
                _retain_unowned_stage(row, stage, persist)
                transfer["token"] = uuid.uuid4().hex
                transfer.pop("copy_identity", None)
                transfer["phase"] = "copying"
                persist()
                stage, _retired = _copy_paths(transfer, source, target)
                if stage.exists():
                    raise ValueError("新的暂存目录已被占用")
            else:
                _remove_owned(
                    stage, transfer["stage_id"],
                    transfer["source_inventory"] if transfer.get("copy_identity") else None,
                )
        # A fresh attempt must not inherit the prior verified stage's identity.
        # Journal this before mkdir/copy so another stop remains retryable.
        transfer.pop("copy_identity", None)
        transfer.pop("stage_id", None)
        transfer["phase"] = "copying"
        persist()
        stage.mkdir()
        transfer["stage_id"] = _directory_id(stage)
        persist()
        shutil.copytree(source, stage, dirs_exist_ok=True)
        if _tree_digest(stage) != transfer["tree_digest"]:
            raise ValueError("跨卷复制校验失败，原目录已保留")
        _verified_tree(source, transfer["source_identity"], transfer["tree_digest"], relative)
        transfer["copy_identity"] = _folder_identity(stage, stage / relative)
        transfer["phase"] = "ready"
        persist()
        if target.exists():
            raise ValueError("目标目录已存在")
        stage.rename(target)
    row["folder_identity"] = transfer["copy_identity"]
    transfer["phase"] = "published"
    persist()


def _finish_copy(source: Path, target: Path, relative: Path,
                 row: dict[str, Any], persist, mode: str) -> None:
    transfer = row.get("transfer")
    if not isinstance(transfer, dict) or transfer.get("mode") != mode or transfer.get("phase") == "complete":
        return
    stage, retired = _copy_paths(transfer, source, target)
    _verified_tree(target, transfer["copy_identity"], transfer["tree_digest"], relative)
    if stage.exists():
        raise ValueError("发布后的暂存目录被重新占用，已保留")
    if source.exists():
        _verified_tree(source, transfer["source_identity"], transfer["tree_digest"], relative)
        if retired.exists():
            raise ValueError("清理暂存目录已被占用")
        # Retire by a same-volume atomic rename before recursive cleanup. A stop
        # halfway through deletion therefore never leaves a partial original path.
        source.rename(retired)
    _remove_owned(retired, transfer["source_identity"], transfer["source_inventory"])
    transfer["phase"] = "complete"
    persist()


def _rollback_copy(source: Path, target: Path, relative: Path,
                   row: dict[str, Any], persist) -> bool:
    """Return true when an unfinished apply-copy left its original intact."""
    transfer = row.get("transfer")
    if (not isinstance(transfer, dict) or transfer.get("mode") != "apply"
            or transfer.get("phase") == "complete" or not source.is_dir()):
        return False
    _verified_tree(source, transfer["source_identity"], transfer["tree_digest"], relative)
    stage, _retired = _copy_paths(transfer, source, target)
    if target.exists():
        identity = transfer.get("copy_identity")
        if not isinstance(identity, dict):
            raise ValueError("目标目录被占用，不能认作跨卷副本")
        _verified_tree(target, identity, transfer["tree_digest"], relative)
    if stage.exists():
        if not isinstance(transfer.get("stage_id"), dict):
            _retain_unowned_stage(row, stage, persist)
        else:
            _verify_owned(
                stage, transfer["stage_id"],
                transfer["source_inventory"] if transfer.get("copy_identity") else None,
            )
    # Deletion happens only after the caller saves the restored index.
    return True


def apply_organize_plan(
    db: LevelLibraryDB,
    plan: OrganizePlan,
    history_dir: Path | str,
    selected_keys: set[str] | None = None,
) -> OrganizeResult:
    root = Path(plan.root)
    history = Path(history_dir)
    history.mkdir(parents=True, exist_ok=True)
    stamp = _manifest_stamp()
    manifest_path = history / f"organize-{stamp}.json"
    backup_path = history / f"level_library-{stamp}.json"
    if db.path.is_file():
        shutil.copy2(db.path, backup_path)

    moves = plan.move_items
    if selected_keys is not None:
        moves = [item for item in moves if item.key in selected_keys]
    manifest: dict[str, Any] = {
        "version": 3,
        "mode": "organize",
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "root": str(root),
        "backup_path": str(backup_path) if backup_path.is_file() else "",
        "status": "started",
        "items": [
            {
                **item.to_dict(),
                "status": "pending",
                "error": "",
                "backup_path": str(backup_path) if backup_path.is_file() else "",
            }
            for item in moves
        ],
    }
    _write_json(manifest_path, manifest)

    result = OrganizeResult(mode="organize")
    counts = plan.counts()
    result.conflicts = counts.get("conflict", 0)
    result.skipped = counts.get("skip", 0)
    result.manifest_path = str(manifest_path)
    result.backup_path = manifest["backup_path"]
    current_items = {candidate.key: candidate for candidate in
                     build_organize_plan(db, root, _verify_sources=False).items}

    for index, item in enumerate(moves):
        row = manifest["items"][index]
        try:
            current = current_items.get(item.key)
            fields = ("source_folder", "target_folder", "source_path", "target_path",
                      "old_category", "old_band", "old_collection", "song", "unit_type")
            if (current is None or current.status != "move"
                    or any(getattr(current, name) != getattr(item, name) for name in fields)):
                raise ValueError("整理预览已过期或与当前谱面库不符，请重新预览")
            source, target, source_path, target_path = _row_paths(row, root)
            archive = item.unit_type == "archive"
            if not (source_path.is_file() if archive else source.is_dir()):
                raise ValueError("源目录已不存在")
            if target.exists():
                raise ValueError("目标目录已存在")
            row["new_key"] = db.location_key(item.key, target, target_path)
            row["entry_before"] = deepcopy(db.get(item.key))
            _matching_entry(db, row, source, target, source_path, target_path)
            if archive:
                row["archive_identity"] = _archive_identity(source_path)
                identity = row["archive_identity"]
            else:
                row["folder_identity"] = _folder_identity(source, source_path)
                identity = row["folder_identity"]
            if identity != item.source_identity:
                raise ValueError("源文件身份或内容已变化，请重新预览")
            row["status"] = "moving"
            _write_json(manifest_path, manifest)
            target.parent.mkdir(parents=True, exist_ok=True)
            _safe_chain(target.parent)
            persist = lambda: _write_json(manifest_path, manifest)
            relative = source_path.relative_to(source)
            if archive:
                _archive_wrapper(target, row, persist)
                _relocate_archive(source_path, target_path, row, persist, "apply")
            else:
                _relocate_folder(source, target, relative, row, persist, "apply")
            db.move_entry(
                item.key, target, target_path,
                category=item.old_category, band=item.old_band,
                collection=item.old_collection,
            )
            db.save()
            if archive:
                _finish_archive_copy(source_path, target_path, row, persist, "apply")
            else:
                _finish_copy(source, target, relative, row, persist, "apply")
            row["status"] = "moved"
            result.moved += 1
        except Exception as exc:
            # 已落盘的意图保留，可在下次启动恢复；不得伪装成不可撤销的 failed。
            if row["status"] != "moving":
                row["status"] = "failed"
            db.load()
            row["error"] = str(exc)
            result.failed += 1
            result.errors.append(f"{item.song}: {exc}")
        _write_json(manifest_path, manifest)

    manifest["status"] = (
        "completed"
        if result.failed == 0
        else ("partial" if result.moved else "failed")
    )
    manifest["finished_at"] = datetime.now().isoformat(timespec="seconds")
    _write_json(manifest_path, manifest)
    return result


def latest_manifest(history_dir: Path | str) -> Path | None:
    history = Path(history_dir)
    if not history.is_dir():
        return None
    manifests = sorted(history.glob("organize-*.json"), reverse=True)
    for path in manifests:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            logger.warning("整理记录读取失败，原文件保留：%s", path)
            continue
        if not isinstance(payload, dict):
            logger.warning("忽略格式异常的整理记录，原文件保留：%s", path)
            continue
        items = payload.get("items")
        if isinstance(items, list) and any(
            isinstance(item, dict) and isinstance(item.get("status"), str)
            and item["status"] in _RECOVERABLE
            for item in items
        ):
            return path
    return None


def list_organize_manifests(history_dir: Path | str) -> list[dict[str, Any]]:
    history = Path(history_dir)
    if not history.is_dir():
        return []
    records: list[dict[str, Any]] = []
    for path in sorted(history.glob("organize-*.json"), reverse=True):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            logger.warning("整理记录读取失败，原文件保留：%s", path)
            continue
        if not isinstance(payload, dict):
            logger.warning("忽略格式异常的整理记录，原文件保留：%s", path)
            continue
        items = payload.get("items")
        if not isinstance(items, list):
            logger.warning("忽略条目格式异常的整理记录，原文件保留：%s", path)
            continue
        valid_items = [row for row in items if isinstance(row, dict)
                       and isinstance(row.get("status", "pending"), str)]
        if len(valid_items) != len(items):
            logger.warning("整理记录含异常条目，保留原文件并读取其余记录：%s", path)
        items = valid_items
        counts: dict[str, int] = {}
        for row in items:
            if not isinstance(row, dict):
                continue
            status = str(row.get("status") or "pending")
            counts[status] = counts.get(status, 0) + 1
        records.append(
            {
                "path": str(path),
                "created_at": str(payload.get("created_at") or ""),
                "finished_at": str(payload.get("finished_at") or ""),
                "undo_finished_at": str(payload.get("undo_finished_at") or ""),
                "status": str(payload.get("status") or ""),
                "root": str(payload.get("root") or ""),
                "backup_path": str(payload.get("backup_path") or ""),
                "total": len(items),
                "moved": sum(counts.get(state, 0) for state in _RECOVERABLE),
                "failed": counts.get("failed", 0),
                "undone": counts.get("undone", 0),
                "pending": counts.get("pending", 0),
                "counts": counts,
                "can_undo": any(counts.get(state, 0) for state in _RECOVERABLE),
                "items": [
                    {**row, "journal_status": row.get("status"),
                     "status": "moved" if row.get("status") in _RECOVERABLE else row.get("status")}
                    for row in items if isinstance(row, dict)
                ],
            }
        )
    return records


def _undo_archive(db: LevelLibraryDB, row: dict[str, Any], root: Path, persist) -> None:
    original, current, original_path, current_path = _row_paths(row, root)
    current_key, _entry = _matching_entry(db, row, original, current,
                                         original_path, current_path)
    if current_path.exists() and not isinstance(row.get("wrapper_identity"), dict):
        raise ValueError("压缩包整理记录缺少目标目录身份")
    if current.exists() and isinstance(row.get("wrapper_identity"), dict):
        if _directory_id(current) != row["wrapper_identity"]:
            raise ValueError("压缩包目标目录身份与整理记录不符")
    rollback = _rollback_archive_copy(original_path, current_path, row, persist)
    transfer = row.get("transfer") or {}
    resuming = transfer.get("mode") == "undo" and transfer.get("phase") != "complete"
    at_original = original_path.is_file() and not current_path.exists()
    if not rollback and not resuming:
        if original_path.exists() and current_path.exists():
            raise ValueError("原压缩包位置已被占用")
        if at_original and row["status"] not in {"moving", "undoing"}:
            raise ValueError("原压缩包位置已被占用")
        actual = original_path if at_original else current_path
        identity = row.get("archive_identity")
        if not isinstance(identity, dict):
            raise ValueError("压缩包整理记录缺少文件身份")
        _verify_archive(actual, identity)
        if transfer.get("mode") == "apply" and transfer.get("phase") != "complete":
            _finish_archive_copy(original_path, current_path, row, persist, "apply")
    row["status"] = "undoing"
    persist()
    if resuming or (not at_original and not rollback):
        _safe_chain(original)
        original.mkdir(parents=True, exist_ok=True)
        _safe_chain(original)
        _relocate_archive(current_path, original_path, row, persist, "undo")
    db.move_entry(current_key, original, original_path,
                  category=str(row.get("old_category") or ""),
                  band=str(row.get("old_band") or ""),
                  collection=str(row.get("old_collection") or ""))
    db.save()
    if rollback:
        _verify_archive(original_path, transfer["source_identity"])
        stage, _retired = _copy_paths(transfer, original_path, current_path)
        rollback_retired = current_path.with_name(
            f".{current_path.name}.adofai-rollback-{transfer['token']}"
        )
        if current_path.exists():
            _verify_archive(current_path, transfer["copy_identity"])
            if rollback_retired.exists():
                raise ValueError("压缩包回滚清理位置已被占用")
            current_path.rename(rollback_retired)
        if rollback_retired.exists():
            _remove_archive(rollback_retired, transfer["copy_identity"])
        if stage.exists() and isinstance(transfer.get("copy_identity"), dict):
            _remove_archive(stage, transfer["copy_identity"])
        row["archive_identity"] = transfer["source_identity"]
        transfer["phase"] = "complete"
        persist()
    else:
        _finish_archive_copy(current_path, original_path, row, persist, "undo")
    _clean_archive_wrapper(current, row, persist)
    row["status"] = "undone"
    row["undo_error"] = ""


def undo_manifest(
    db: LevelLibraryDB,
    manifest_path: Path | str,
    history_dir: Path | str,
    selected_keys: set[str] | None = None,
) -> OrganizeResult:
    history = Path(history_dir)
    path = Path(manifest_path)
    try:
        path.resolve().relative_to(history.resolve())
    except (OSError, ValueError) as exc:
        raise ValueError("整理记录不在历史目录内") from exc
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"无法读取整理清单：{exc}") from exc
    items = manifest.get("items")
    if not isinstance(items, list):
        raise ValueError("整理清单格式不正确")
    def selected(row: dict[str, Any]) -> bool:
        return selected_keys is None or str(row.get("key") or "") in selected_keys

    # Older v1 manifests stored the backup path only at the top level.
    for row in items:
        if isinstance(row, dict):
            row.setdefault("backup_path", manifest.get("backup_path", ""))

    if not any(
        isinstance(row, dict)
        and row.get("status") in _RECOVERABLE
        and selected(row)
        for row in items
    ):
        if any(isinstance(row, dict) and row.get("status") == "undone" and selected(row)
               for row in items):
            return OrganizeResult(mode="undo", manifest_path=str(path))
        raise ValueError(
            "没有可撤销的勾选条目"
            if selected_keys is not None
            else "该记录没有可撤销的条目"
        )

    history.mkdir(parents=True, exist_ok=True)
    stamp = _manifest_stamp()
    backup_path = history / f"level_library-undo-{stamp}.json"
    if db.path.is_file():
        shutil.copy2(db.path, backup_path)
    result = OrganizeResult(
        mode="undo",
        manifest_path=str(path),
        backup_path=str(backup_path) if backup_path.is_file() else "",
    )
    root = Path(str(manifest.get("root") or ""))
    for index in range(len(items) - 1, -1, -1):
        row = items[index]
        if (
            not isinstance(row, dict)
            or row.get("status") not in _RECOVERABLE
            or not selected(row)
        ):
            continue
        try:
            if (manifest.get("version") == 3
                    and row.get("unit_type") not in {"archive", "directory"}):
                raise ValueError("整理记录缺少移动单元类型")
            if (row.get("archive_identity") or row.get("wrapper_identity")) and row.get("unit_type") != "archive":
                raise ValueError("压缩包整理记录的移动单元类型不符")
            if row.get("unit_type") == "archive":
                _undo_archive(db, row, root, lambda: _write_json(path, manifest))
                result.moved += 1
                _write_json(path, manifest)
                continue
            original, current, original_path, current_path = _row_paths(row, root)
            current_key, entry = _matching_entry(
                db, row, original, current, original_path, current_path
            )
            persist = lambda: _write_json(path, manifest)
            relative = original_path.relative_to(original)
            rollback_copy = _rollback_copy(original, current, relative, row, persist)
            transfer = row.get("transfer") or {}
            resume_undo_copy = transfer.get("mode") == "undo" and transfer.get("phase") != "complete"
            at_original = original.is_dir() and not current.exists()
            if not rollback_copy and not resume_undo_copy:
                if original.exists() and current.exists():
                    raise ValueError("原目录位置已被占用")
                if at_original and row["status"] not in {"moving", "undoing"}:
                    raise ValueError("原目录位置已被占用")
                actual, chart = (original, original_path) if at_original else (current, current_path)
                if not actual.is_dir():
                    raise ValueError("谱面目录已不存在")
                identity = row.get("folder_identity")
                if identity:
                    if _folder_identity(actual, chart) != identity:
                        raise ValueError("谱面目录身份与整理记录不符")
                else:
                    # v1 cannot prove an interrupted old-source index's identity.
                    if at_original or Path(str(entry.get("folder") or "")).resolve() != current.resolve():
                        raise ValueError("旧整理记录缺少目录身份，不能安全恢复旧源索引")
                    row["folder_identity"] = _folder_identity(actual, chart)
                    row["entry_before"] = deepcopy(entry)
                # An apply-copy may have been stopped during retired-source cleanup.
                if transfer.get("mode") == "apply" and transfer.get("phase") != "complete":
                    _finish_copy(original, current, relative, row, persist, "apply")
            row["status"] = "undoing"
            persist()
            if resume_undo_copy or (not at_original and not rollback_copy):
                original.parent.mkdir(parents=True, exist_ok=True)
                _safe_chain(original.parent)
                _relocate_folder(current, original, relative, row, persist, "undo")
            db.move_entry(
                current_key, original, original_path,
                category=str(row.get("old_category") or ""),
                band=str(row.get("old_band") or ""),
                collection=str(row.get("old_collection") or ""),
            )
            db.save()
            if rollback_copy:
                # Original remains verified and intact; retire only our published
                # duplicate, after index recovery has committed successfully.
                _verified_tree(original, transfer["source_identity"], transfer["tree_digest"], relative)
                stage, _retired = _copy_paths(transfer, original, current)
                rollback_retired = current.with_name(
                    f".{current.name}.adofai-rollback-{transfer['token']}"
                )
                if current.exists():
                    _verified_tree(current, transfer["copy_identity"], transfer["tree_digest"], relative)
                    if rollback_retired.exists():
                        raise ValueError("回滚清理暂存目录已被占用")
                    current.rename(rollback_retired)
                if rollback_retired.exists():
                    _remove_owned(rollback_retired, transfer["copy_identity"], transfer["source_inventory"])
                if stage.exists() and isinstance(transfer.get("stage_id"), dict):
                    _remove_owned(
                        stage, transfer["stage_id"],
                        transfer["source_inventory"] if transfer.get("copy_identity") else None,
                    )
                row["folder_identity"] = transfer["source_identity"]
                transfer["phase"] = "complete"
            else:
                _finish_copy(current, original, relative, row, persist, "undo")
            row["status"] = "undone"
            row["undo_error"] = ""
            result.moved += 1
        except Exception as exc:
            db.load()
            row["undo_error"] = str(exc)
            result.failed += 1
            result.errors.append(f"{row.get('song') or '谱面'}: {exc}")
        _write_json(path, manifest)

    manifest["undo_finished_at"] = datetime.now().isoformat(timespec="seconds")
    _write_json(path, manifest)
    return result


def undo_last_organize(
    db: LevelLibraryDB,
    history_dir: Path | str,
) -> OrganizeResult:
    manifest_path = latest_manifest(history_dir)
    if manifest_path is None:
        raise FileNotFoundError("没有可撤销的整理记录")
    return undo_manifest(db, manifest_path, history_dir)
