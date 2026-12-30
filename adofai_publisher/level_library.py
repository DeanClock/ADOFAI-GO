from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import stat
import uuid
import threading
import time
import zipfile
from copy import deepcopy
from collections import Counter
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, Iterator

from .ard_parser import (
    ARDProfile,
    NO_CHART_CONTENT_ERROR,
    default_chart_member,
    parse_ard,
    parse_chart_member,
)
from .config import base_dir
from .scan_cache import ScanMetadataCache, scan_cache_path
from .archive_extract import (
    ARCHIVE_SUFFIXES, MAX_TOTAL_BYTES, ArchiveExtractionCancelled, ArchiveExtractionError,
    is_archive_candidate, is_package_file, open_chart_package,
)
from .level_paths import category_for_path, classify_difficulty, normalize_collection_name
from .models import LevelInfo

logger = logging.getLogger(__name__)

# 谱面库文件格式版本。
# 1 = 中旋按「非 0 角度」统计的旧数据；
# 2 = 中旋按 angleData 里的 999 统计；
# 3 = 条目带 parse_error（解析失败要能在界面上看见）；
# 4 = 本机条目带 auto_tile_count / playable_hits / variant / meta_missing。
LIBRARY_SCHEMA_VERSION = 4
# 这些来源的条目是本机解析出来的，可以重解析修正；download 等来源必须保留服务端数据。
_REPARSABLE_SOURCES = frozenset({"scan", "analyze"})

_COPY_CHUNK_SIZE = 1024 * 1024
_COPY_MAX_FILES = 10000
_COPY_MAX_BYTES = MAX_TOTAL_BYTES
_COPY_SCAN_BYTES = 2 * _COPY_MAX_BYTES + 1
CHART_SUFFIXES = (".ard", ".adofai", *ARCHIVE_SUFFIXES)
BACKUP_RE = re.compile(r"^backup\d*$", re.IGNORECASE)
AUXILIARY_RE = re.compile(
    r"^(credit|effects?|noeffects?|non-?effects?|camera.*|sub\d+|low[_ ]?effects?)$",
    re.IGNORECASE,
)

# 显式写了 tuf 的编号可以短（tuf #94），裸 # 编号和括号编号要求 4 位以上，
# 避免把 (2023) 这类年份误认成 TUF 编号。
_TUF_EXPLICIT_RE = re.compile(r"\btuf\s*#\s*(\d+)\b", re.IGNORECASE)
_TUF_HASH_RE = re.compile(r"(?<![\w#])#\s*(\d{4,})\b")
_TUF_PAREN_RE = re.compile(r"\((\d{4,})\)")

_GENERIC_CHART_STEMS = frozenset(
    {"level", "main", "chart", "backup", "sub", "credit", "effect", "effects", "camera"}
)

_META_SOURCE_FIELDS = (("song", "song"), ("artist", "artist"), ("author", "charter"))


def is_archive_source(path: Path | str) -> bool:
    return is_archive_candidate(path)

_LOCATION_FIELDS = (
    "key",
    "path",
    "filename",
    "folder",
    "category",
    "band",
    "collection",
    "game_difficulty",
    "source",
    "size",
    "added_at",
    "variant",
    "speed_bpms",
)

_TUF_ONLY_DEFAULTS: dict[str, Any] = {
    "difficulty_id": None,
    "difficulty_type": "",
    "difficulty_color": "",
    "difficulty_icon": "",
    "difficulty_sort_order": None,
    "base_score": None,
    "video_link": "",
    "dl_link": "",
    "workshop_link": "",
    "file_id": "",
    "tags": list,
    "curation_type_ids": list,
    "clears": 0,
    "unique_clears": 0,
    "likes": 0,
    "download_count": 0,
    "raw": dict,
}


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _normalize_location(value: Any) -> str:
    """把路径/目录折叠成可直接比较的形式（大小写、斜杠、相对路径差异）。"""
    if not value:
        return ""
    try:
        raw = os.path.abspath(os.path.expanduser(os.fspath(value)))
    except (TypeError, ValueError, OSError):
        raw = str(value)
    try:
        raw = os.path.realpath(raw)
    except (OSError, ValueError):
        pass
    return os.path.normcase(raw)


def _tuf_id(value: Any) -> int | None:
    try:
        raw = value.get("tuf_id") if isinstance(value, dict) else getattr(value, "tuf_id", None)
        tuf = int(raw)
    except (TypeError, ValueError):
        return None
    return tuf if tuf > 0 else None


def _tuf_compatible(first: int | None, second: int | None) -> bool:
    """TUF 编号相同、或其中一方为空时视为同一条谱面。"""
    if not first or not second:
        return True
    return int(first) == int(second)


def _merge_tags(first: Any, second: Any) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for tag in list(first or []) + list(second or []):
        if not isinstance(tag, dict):
            continue
        marker = (str(tag.get("id") or ""), str(tag.get("name") or "").casefold())
        if not any(marker) or marker in seen:
            continue
        seen.add(marker)
        merged.append(dict(tag))
    return merged


def _tuf_id_from_text(text: str) -> int | None:
    """从文件名/文件夹名里识别 TUF 编号。

    支持 ``tuf #1234``、``tuf#1234``、``#1234``、``(1234)``。显式带 ``tuf``
    前缀时允许编号少于 4 位（实测目录 ``tuf #94``、``tuf #512``）；裸 ``#``
    和括号编号仍要求 4 位以上，避免把年份、版本号当成 TUF 编号。
    """
    if not text:
        return None
    for pattern in (_TUF_EXPLICIT_RE, _TUF_HASH_RE, _TUF_PAREN_RE):
        match = pattern.search(str(text))
        if not match:
            continue
        try:
            value = int(match.group(1))
        except (TypeError, ValueError):
            continue
        if value > 0:
            return value
    return None


def _detect_tuf_id(path: Path, folder: Path, root: Path | None = None) -> int | None:
    """按「文件名 → 最近的文件夹 → 更外层文件夹」顺序识别 TUF 编号。"""
    candidates: list[str] = [path.stem]
    parts: list[str] = []
    if root is not None:
        try:
            parts = list(folder.relative_to(root).parts)
        except ValueError:
            parts = []
    if not parts and folder.name:
        parts = [folder.name]
    candidates.extend(reversed(parts))
    for text in candidates:
        value = _tuf_id_from_text(text)
        if value is not None:
            return value
    return None


def _tuf_bound_heuristic(entry: dict[str, Any]) -> bool:
    """旧条目没有 tuf_bound 标记时，按是否带服务端字段推断。"""
    if not _tuf_id(entry):
        return False
    if str(entry.get("source") or "").strip().lower() == "download":
        return True
    return bool(
        entry.get("difficulty_id") is not None
        or entry.get("base_score") is not None
        or entry.get("dl_link")
        or entry.get("raw")
    )


def is_tuf_bound(entry: dict[str, Any] | None) -> bool:
    """条目是否已经绑定过 TUF 数据（而不是只从文件名识别出编号）。"""
    if not isinstance(entry, dict):
        return False
    if "tuf_bound" in entry and entry.get("tuf_bound") is not None:
        return bool(entry.get("tuf_bound"))
    return _tuf_bound_heuristic(entry)


def variant_container(entry: dict[str, Any] | None) -> Path | None:
    """条目对应的「谱面容器」：压缩包本身，或包含 .adofai 的文件夹。"""
    if not isinstance(entry, dict):
        return None
    raw = str(entry.get("path") or "").strip()
    path = Path(raw) if raw else None
    if path is not None and is_archive_source(path):
        return path
    folder = str(entry.get("folder") or "").strip()
    if folder:
        folder_path = Path(folder)
        if folder_path.is_dir():
            return folder_path
    if path is not None and path.is_file():
        return path.parent
    return path


def entry_variant(entry: dict[str, Any] | None) -> str:
    """条目当前使用的变体名；没有记录时返回默认成员。"""
    if not isinstance(entry, dict):
        return ""
    stored = str(entry.get("variant") or "").strip()
    if stored:
        return stored
    container = variant_container(entry)
    if container is None:
        return ""
    if container.is_dir():
        raw = str(entry.get("path") or "").strip()
        if raw:
            try:
                return Path(raw).relative_to(container).as_posix()
            except ValueError:
                return Path(raw).name
        return ""
    return default_chart_member(container)


def _default_variant_name(container: Path, path: Path) -> str:
    if container.is_dir():
        try:
            return path.relative_to(container).as_posix()
        except ValueError:
            return path.name
    return default_chart_member(container) or path.name


def _missing_meta(profile: ARDProfile) -> list[str]:
    """谱面 settings 里缺失的曲名/曲师/谱师字段。"""
    missing: list[str] = []
    for source_field, label in _META_SOURCE_FIELDS:
        if not str(getattr(profile, source_field, "") or "").strip():
            missing.append(label)
    return missing


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _local_number_fields(entry: dict[str, Any] | None) -> dict[str, Any]:
    """条目里的本地数值；解析失败或没有可击物量时返回空字典。

    物量口径以本地文件为准：``tilecount`` 是本地总格，``playable_hits`` 已扣除
    中旋与自动砖。绑定 TUF 时只补元数据，不能用 TUF 的 tilecount 覆盖它们。
    """
    if not isinstance(entry, dict):
        return {}
    if str(entry.get("parse_error") or "").strip():
        return {}
    playable = _int_or_none(entry.get("playable_hits"))
    if playable is None:
        return {}
    fields: dict[str, Any] = {"playable_hits": max(playable, 0)}
    for field in ("tilecount", "midspin_count", "auto_tile_count"):
        value = _int_or_none(entry.get(field))
        if value is not None:
            fields[field] = value
    bpm = _float_or_none(entry.get("bpm"))
    if bpm:
        fields["bpm"] = bpm
    duration = _float_or_none(entry.get("duration_ms"))
    if duration:
        fields["duration_ms"] = duration
    return fields


def local_fields_from_profile(profile: ARDProfile) -> dict[str, Any]:
    """把本地解析结果转成谱面库里的数值；没有可用谱面时返回空字典。"""
    if profile.error or not profile.tile_count:
        return {}
    fields: dict[str, Any] = {
        "tilecount": int(profile.tile_count),
        "midspin_count": int(profile.midspin_count or 0),
        "auto_tile_count": int(profile.auto_tile_count or 0),
        "playable_hits": int(profile.playable_hits),
    }
    bpm = _float_or_none(profile.bpm)
    if bpm:
        fields["bpm"] = bpm
    if profile.speed_bpms:
        fields["speed_bpms"] = list(profile.speed_bpms)
    duration = _float_or_none(profile.song_duration_ms)
    if duration:
        fields["duration_ms"] = duration
    return fields


def parse_chart_source(path: Path | str) -> ARDProfile:
    """解析下载/导入得到的谱面：文件按自身，解压目录挑主谱面。"""
    target = Path(path)
    if not target.is_dir():
        return parse_ard(str(target))
    charts = sorted(
        item
        for item in target.rglob("*")
        if item.is_file() and item.suffix.lower() == ".adofai"
    )
    if not charts:
        return ARDProfile(path=str(target), error=NO_CHART_CONTENT_ERROR)
    main = _pick_main_chart(charts)
    try:
        member = main.relative_to(target).as_posix()
    except ValueError:
        member = main.name
    return parse_chart_member(target, member)


def _clean_name_part(text: Any) -> str:
    value = re.sub(r"\s*[\(\[（【]\d{4,}[\)\]）】]\s*$", "", str(text or "")).strip()
    return value.strip(" -_·")


def _split_title(name: str) -> tuple[str, str]:
    """把 ``曲名 - 曲师`` 拆开；没有分隔符时整段当曲名。"""
    cleaned = _clean_name_part(name)
    if " - " in cleaned:
        song, _, artist = cleaned.partition(" - ")
        return song.strip(), artist.strip()
    return cleaned, ""


def _fallback_meta(
    path: Path,
    folder: Path | None,
    member: str = "",
) -> tuple[str, str]:
    """从文件名/文件夹名推断 (曲名, 曲师)，只用于谱面 settings 缺失时兜底。"""
    names: list[str] = []
    if member and member.lower().endswith(".adofai"):
        names.append(PurePosixPath(member.replace("\\", "/")).stem)
    if is_archive_source(path):
        names.insert(0, path.stem)
    elif folder is not None and folder.name:
        names.append(folder.name)
    names.append(path.stem)
    seen: set[str] = set()
    for name in names:
        lowered = name.casefold()
        if not name or lowered in seen:
            continue
        seen.add(lowered)
        if lowered in _GENERIC_CHART_STEMS:
            continue
        song, artist = _split_title(name)
        if song:
            return song, artist
    return "", ""


def library_path() -> Path:
    return base_dir() / "level_library.json"


# 同一进程中的 UI / worker 只在读取最新索引与原子提交期间互斥。
# 不覆盖独立应用进程的并发写入；解析、扫描和目录搬移不持有此锁。
_COMMIT_LOCKS: dict[str, Any] = {}
_COMMIT_LOCKS_GUARD = threading.Lock()


class LibraryConflictError(ValueError):
    """快照中的同一条目已被其他提交更新/删除，整次提交拒绝。"""


_PERSONAL = ("starred", "favorite_folders", "personal_note", "last_opened_ns")


def _merge_personal(target, other):
    if other.get("starred"):
        target["starred"] = True
    if other.get("favorite_folders"):
        target["favorite_folders"] = sorted(set(target.get("favorite_folders", []))
                                            | set(other["favorite_folders"]))
    if other.get("last_opened_ns"):
        target["last_opened_ns"] = max(target.get("last_opened_ns", 0), other["last_opened_ns"])
    notes = (target.get("personal_note"), other.get("personal_note"))
    if notes[1]:
        target["personal_note"] = "\n\n".join(dict.fromkeys(filter(None, notes)))


def _validate_library_payload(raw: Any) -> None:
    if not isinstance(raw, dict) or not isinstance(raw.get("entries"), dict):
        raise ValueError("谱面库格式不正确，已保护原文件")
    if any(not isinstance(entry, dict) for entry in raw["entries"].values()):
        raise ValueError("谱面库条目格式不正确，已保护原文件")
    names = raw.get("collections", [])
    if not isinstance(names, list) or any(not isinstance(name, str) for name in names):
        raise ValueError("谱面库合集格式不正确，已保护原文件")
    for obj in (raw, *raw["entries"].values()):
        folders = obj.get("favorite_folders", [])
        if not isinstance(folders, list) or any(not isinstance(n, str) or not n.strip() for n in folders):
            raise ValueError("收藏夹格式不正确，已保护原文件")
        if (type(obj.get("last_opened_ns", 0)) is not int or type(obj.get("starred", False)) is not bool
                or not isinstance(obj.get("personal_note", ""), str)):
            raise ValueError("个人谱面记录格式不正确，已保护原文件")


class LevelLibraryDB:
    def __init__(
        self, path: Path | str | None = None, *, migrate: bool = True,
        save_migration: bool = True, cancel_event: threading.Event | None = None,
    ) -> None:
        self.path = Path(path) if path else library_path()
        self._migrate_on_load = migrate
        self._entries: dict[str, dict[str, Any]] = {}
        self._collection_names: set[str] = set()
        self._baseline_entries: dict[str, dict[str, Any]] = {}
        self._baseline_collections: set[str] = set()
        self._rekey_sources: set[str] = set()
        self._path_index: dict[str, dict[str, None]] = {}
        self._folder_index: dict[str, dict[str, None]] = {}
        self._parent_index: dict[str, dict[str, None]] = {}
        self._location_index_ready = False
        self._location_index_count = 0
        self._scan_cancel_event: threading.Event | None = None
        self.recovery_error = ""
        with _COMMIT_LOCKS_GUARD:
            self._commit_lock = _COMMIT_LOCKS.setdefault(
                _normalize_location(self.path), threading.RLock()
            )
        self.load(save_migration=save_migration, cancel_event=cancel_event)

    def load(
        self, *, save_migration: bool = True,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, dict[str, Any]]:
        _check_scan_cancelled(cancel_event)
        self._entries = {}
        self._personal_folders: set[str] = set()
        self._collection_names = set()
        self._baseline_entries = {}
        self._baseline_collections = set()
        self._rekey_sources = set()
        self._invalidate_location_index()
        self.recovery_error = ""
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            _validate_library_payload(raw)
        except FileNotFoundError:
            return self._entries
        except (OSError, ValueError) as exc:
            self.recovery_error = f"谱面库读取失败，未覆盖原文件：{exc}"
            logger.warning(self.recovery_error)
            return self._entries
        _check_scan_cancelled(cancel_event)
        schema_version = _schema_version(raw)
        self._personal_folders.update(raw.get("favorite_folders", []))
        names = raw.get("collections")
        if isinstance(names, list):
            self._collection_names = {
                str(name).strip()
                for name in names
                if str(name).strip()
            }
        rows = raw.get("entries")
        if isinstance(rows, dict):
            for key, entry in rows.items():
                _check_scan_cancelled(cancel_event)
                if isinstance(entry, dict):
                    normalized = self._normalize(entry, fallback_key=str(key))
                    self._entries[key] = normalized
                    self._personal_folders.update(normalized.get("favorite_folders", []))
                    collection = str(normalized.get("collection") or "").strip()
                    if collection:
                        self._collection_names.add(collection)
        self._baseline_entries = deepcopy(self._entries)
        self._baseline_collections = set(self._collection_names)
        for key, entry in self._entries.items():
            if _tuf_id(entry) and key == self._local_key(entry):
                logger.warning("谱面库保留旧位置编号，绑定或移动时将规范化：%s", key)
        self.dedupe_locations()
        _check_scan_cancelled(cancel_event)
        if self._migrate_on_load and schema_version < LIBRARY_SCHEMA_VERSION:
            self._migrate_entries(
                schema_version,
                **({"cancel_event": cancel_event} if cancel_event is not None else {}),
            )
            _check_scan_cancelled(cancel_event)
            # 扫描 worker 将迁移和扫描结果一起提交；取消不能提前改写旧库。
            if save_migration:
                try:
                    self.save()
                except (OSError, ValueError):
                    logger.warning("谱面库迁移：写入失败或并发冲突，下次启动会重试", exc_info=True)
        return self._entries

    def _migrate_entries(
        self, from_version: int, *, cancel_event: threading.Event | None = None,
    ) -> int:
        """按当前规则重解析旧版谱面库里的本机条目。

        只处理本机解析出来的条目（scan/analyze）；下载 / TUF 条目保留服务端下发的数据。
        v1 → v2 需要修正全部条目的中旋/物量；v2 → v3 只补做「解析失败」相关修复；
        v3 → v4 要为所有本机条目补齐自动砖 / 可击物量 / 变体 / 缺失字段，
        所以 v3 及以后的旧库会逐条重解析，v2 及更早仍沿用「只修坏条目」的策略。
        谱面文件已不存在或解析失败时保留原值，只记日志。
        """
        fixed = 0
        for entry in self._entries.values():
            _check_scan_cancelled(cancel_event)
            source = str(entry.get("source") or "").strip().lower()
            if source not in _REPARSABLE_SOURCES:
                continue
            path = str(entry.get("path") or "")
            if not path:
                continue
            if from_version < 3 and from_version >= 2 and not _needs_parse_repair(entry):
                continue
            try:
                if not Path(path).is_file():
                    continue
                profile = self._parse_entry_chart(entry, Path(path))
                _check_scan_cancelled(cancel_event)
            except ScanCancelled:
                raise
            except Exception:
                _check_scan_cancelled(cancel_event)
                logger.warning("谱面库迁移：解析 %s 失败，保留原值", path, exc_info=True)
                entry["parse_error"] = "解析谱面时发生异常"
                continue
            if profile.error:
                logger.warning(
                    "谱面库迁移：%s 解析失败（%s），保留原值", path, profile.error
                )
                entry["parse_error"] = profile.error
                continue
            _apply_profile(entry, profile)
            container = variant_container(entry) or Path(path)
            if not str(entry.get("variant") or "").strip():
                entry["variant"] = _default_variant_name(container, Path(path))
            entry["auto_tile_count"] = int(profile.auto_tile_count or 0)
            entry["playable_hits"] = int(profile.playable_hits)
            entry["meta_missing"] = (
                [] if is_tuf_bound(entry) else _missing_meta(profile)
            )
            folder_text = str(entry.get("folder") or "").strip()
            folder = Path(folder_text) if folder_text else None
            _apply_name_fallbacks(entry, Path(path), folder, entry["variant"])
            _check_scan_cancelled(cancel_event)
            fixed += 1
        _check_scan_cancelled(cancel_event)
        if fixed:
            logger.info("谱面库迁移：已修正 %d 条条目", fixed)
        return fixed

    def _parse_entry_chart(self, entry: dict[str, Any], path: Path) -> ARDProfile:
        """按条目保存的 variant 重解析，没有变体时走默认选择。"""
        member = str(entry.get("variant") or "").strip()
        container = variant_container(entry)
        if member and container is not None:
            return parse_chart_member(container, member)
        return parse_ard(str(path))

    def _normalize(
        self, entry: dict[str, Any], *, fallback_key: str = ""
    ) -> dict[str, Any]:
        item = dict(entry)
        # Older indexes may omit these fields. Defaults must be deterministic across
        # separate loads, otherwise a harmless edit looks like a concurrent conflict.
        item.setdefault("key", fallback_key or uuid.uuid4().hex[:12])
        item.setdefault("added_at", item.get("updated_at") or "")
        item.setdefault("updated_at", item.get("added_at") or "")
        item.setdefault("tuf_id", None)
        item.setdefault("path", "")
        item.setdefault("size", 0)
        item.setdefault("tags", [])
        item.setdefault("curation_type_ids", [])
        item.setdefault("category", "")
        item.setdefault("band", "")
        item.setdefault("collection", "")
        item.setdefault("folder", "")
        item.setdefault("game_difficulty", "")
        item.setdefault("variant", "")
        item.setdefault("meta_missing", [])
        item.setdefault("playable_hits", None)
        if not isinstance(item.get("meta_missing"), list):
            item["meta_missing"] = []
        if "tuf_bound" not in item:
            item["tuf_bound"] = _tuf_bound_heuristic(item)
        error = item.get("parse_error")
        item["parse_error"] = error.strip() if isinstance(error, str) else ""
        return item

    def save(self, *, personal_folders: set[str] | None = None) -> None:
        """提交相对于 load/上次 save 的差异，不把旧快照当成整库覆盖。

        不相交的条目修改合并；同一条目的更新/删除冲突（含改 key）整批拒绝。
        未修改的旧条目既不会复活已删除项，也不会覆盖 worker 的新位置。
        """
        if self.recovery_error:
            raise ValueError(self.recovery_error)
        local = {
            key: self._normalize(entry, fallback_key=key)
            for key, entry in self._entries.items()
        }
        baseline = self._baseline_entries
        changed = {
            key for key in set(baseline) | set(local)
            if baseline.get(key) != local.get(key)
        }
        with self._commit_lock:
            current: dict[str, dict[str, Any]] = {}
            names: set[str] = set()
            folders: set[str] = set()
            if self.path.exists():
                # 读取失败不能按空库提交；保持磁盘原状并明确报错。
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                _validate_library_payload(raw)
                current = {
                    key: self._normalize(entry, fallback_key=key)
                    for key, entry in raw["entries"].items()
                    if isinstance(entry, dict)
                }
                names = set(raw.get("collections") or [])
                names.update(str(entry.get("collection") or "") for entry in current.values())
                names.discard("")
                folders.update(raw.get("favorite_folders", []))
                for entry in current.values():
                    folders.update(entry.get("favorite_folders", []))
            if personal_folders is not None:
                if folders != self._personal_folders:
                    raise LibraryConflictError("收藏夹已变化，请刷新后重试")
                folders = personal_folders
            conflicts = [
                key for key in changed
                if current.get(key) != baseline.get(key)
                and (key in self._rekey_sources or current.get(key) != local.get(key))
            ]
            if conflicts:
                raise LibraryConflictError("谱面库并发修改冲突，请刷新后重试：" + ", ".join(sorted(conflicts)))
            for key in changed:
                if key in local:
                    current[key] = local[key]
                else:
                    current.pop(key, None)
            names.difference_update(self._baseline_collections - self._collection_names)
            names.update(self._collection_names - self._baseline_collections)
            payload = {
                "version": 1,
                "schema_version": LIBRARY_SCHEMA_VERSION,
                "collections": sorted(names),
                "entries": current,
            }
            if any(not folders.issuperset(e.get("favorite_folders", [])) for e in current.values()):
                raise LibraryConflictError("收藏夹成员已变化，请刷新后重试")
            if folders:
                payload["favorite_folders"] = sorted(folders)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + "." + uuid.uuid4().hex + ".tmp")
            try:
                tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
                tmp.replace(self.path)
            finally:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    logger.warning("谱面库临时文件清理失败，保留待检查：%s", tmp, exc_info=True)
            self._entries = current
            self._personal_folders = folders
            self._collection_names = names
            self._baseline_entries = deepcopy(current)
            self._baseline_collections = set(names)
            self._rekey_sources = set()
            self._invalidate_location_index()

    def all(self) -> list[dict[str, Any]]:
        return sorted(
            self._entries.values(),
            key=lambda entry: str(entry.get("updated_at") or ""),
            reverse=True,
        )

    def get(self, key: str) -> dict[str, Any] | None:
        return self._entries.get(key)

    def personal_folders(self) -> list[str]:
        return sorted(self._personal_folders, key=str.casefold)

    def edit_personal(self, keys: list[str], action: str, value: str = "") -> None:
        """只改本地索引，整批提交。个人操作不改变最近入库时间。"""
        folders = self._personal_folders.copy()
        old = ""
        if action in {"create", "add", "remove", "rename", "delete"}:
            value = value.strip()
            if not value or not value.isprintable() or len(value) > 64:
                raise ValueError("收藏夹名称需为 1 至 64 个可见字符")
            if action in {"create", "rename"} and value in folders:
                raise ValueError("该收藏夹已存在")
            if action in {"remove", "delete"} and value not in folders:
                raise ValueError("找不到收藏夹")
            if action == "rename":
                if len(keys) != 1 or keys[0] not in folders:
                    raise ValueError("找不到原收藏夹")
                old = keys[0]
            elif action == "delete":
                old = value
            if old:
                folders.remove(old)
                keys = [k for k, e in self._entries.items() if old in e.get("favorite_folders", [])]
            elif action == "create":
                keys = []
            if action in {"create", "rename", "add"}:
                folders.add(value)
        elif action not in {"star", "unstar", "note", "opened"}:
            raise ValueError("未知的个人谱面操作")
        if action in {"note", "opened"} and len(keys) != 1:
            raise ValueError("请只选择一张谱面")
        if action not in {"create", "delete", "rename"} and not keys:
            raise ValueError("请先选择谱面")
        if any(k not in self._entries for k in keys):
            raise ValueError("谱面已变化，请刷新后重试")

        previous = self._entries
        self._entries = previous.copy()
        try:
            for key in keys:
                entry = self._entries[key] = previous[key].copy()
                if action == "star":
                    entry["starred"] = True
                elif action == "unstar":
                    entry.pop("starred", None)
                elif action == "opened":
                    entry["last_opened_ns"] = time.time_ns()
                elif action == "note":
                    if value.strip():
                        entry["personal_note"] = value
                    else:
                        entry.pop("personal_note", None)
                else:
                    members = set(entry.get("favorite_folders", []))
                    members.discard(old or value)
                    if action in {"add", "rename"}:
                        members.add(value)
                    if members:
                        entry["favorite_folders"] = sorted(members)
                    else:
                        entry.pop("favorite_folders", None)
            self.save(personal_folders=folders)
        except Exception:
            self._entries = previous
            raise

    def _collection_lookup(self) -> dict[str, str]:
        lookup: dict[str, str] = {}
        for name in self._collection_names:
            lookup.setdefault(name.casefold(), name)
        for entry in self._entries.values():
            name = str(entry.get("collection") or "").strip()
            if name:
                lookup.setdefault(name.casefold(), name)
        return lookup

    def _canonical_collection(self, name: str) -> str:
        normalized = normalize_collection_name(name)
        if not normalized:
            return ""
        return self._collection_lookup().get(normalized.casefold(), normalized)

    def collections(self) -> list[tuple[str, int]]:
        counts = Counter(
            str(entry.get("collection") or "").strip()
            for entry in self._entries.values()
            if str(entry.get("collection") or "").strip()
        )
        names = set(self._collection_names) | set(counts)
        return sorted((name, counts.get(name, 0)) for name in names)

    def create_collection(self, name: str) -> str:
        normalized = normalize_collection_name(name)
        if not normalized:
            raise ValueError("合集名称不能为空")
        existing = self._collection_lookup().get(normalized.casefold())
        if existing:
            raise ValueError(f"合集「{existing}」已存在")
        self._collection_names.add(normalized)
        return normalized

    @staticmethod
    def _restore_category(entry: dict[str, Any]) -> None:
        difficulty = str(entry.get("difficulty") or entry.get("band") or "")
        category, band = classify_difficulty(difficulty)
        entry["category"] = category
        if band:
            entry["band"] = band

    def assign_collection(self, key: str, name: str) -> dict[str, Any]:
        entry = self._entries.get(key)
        if entry is None:
            raise KeyError(key)
        normalized = self._canonical_collection(name)
        if normalized:
            self._collection_names.add(normalized)
            entry["collection"] = normalized
            entry["category"] = "Collection"
        else:
            entry["collection"] = ""
            if str(entry.get("category") or "") == "Collection":
                self._restore_category(entry)
        entry["updated_at"] = _now()
        return entry

    def rename_collection(self, old_name: str, new_name: str) -> int:
        old = normalize_collection_name(old_name)
        new = normalize_collection_name(new_name)
        if not old:
            raise ValueError("请选择要改名的合集")
        if not new:
            raise ValueError("新合集名称不能为空")
        if old.casefold() == new.casefold():
            return 0
        canonical_new = self._canonical_collection(new)
        changed = 0
        for entry in self._entries.values():
            current = str(entry.get("collection") or "").strip()
            if current.casefold() == old.casefold():
                entry["collection"] = canonical_new
                entry["category"] = "Collection"
                entry["updated_at"] = _now()
                changed += 1
        for name in list(self._collection_names):
            if name.casefold() == old.casefold():
                self._collection_names.discard(name)
        self._collection_names.add(canonical_new)
        return changed

    def dissolve_collection(self, name: str) -> int:
        wanted = normalize_collection_name(name)
        if not wanted:
            raise ValueError("请选择要解散的合集")
        changed = 0
        for entry in self._entries.values():
            current = str(entry.get("collection") or "").strip()
            if current.casefold() != wanted.casefold():
                continue
            entry["collection"] = ""
            self._restore_category(entry)
            entry["updated_at"] = _now()
            changed += 1
        for current in list(self._collection_names):
            if current.casefold() == wanted.casefold():
                self._collection_names.discard(current)
        return changed

    @staticmethod
    def _entry_key(level: Any, path: Path, folder: str | Path | None = None) -> str:
        tuf = _tuf_id(level)
        if tuf:
            return f"tuf:{tuf}"
        if is_archive_source(path):
            return f"file:{str(path).lower()}"
        if folder:
            return f"folder:{str(folder).lower()}"
        return f"file:{str(path).lower()}"

    def _invalidate_location_index(self) -> None:
        self._path_index = {}
        self._folder_index = {}
        self._parent_index = {}
        self._location_index_ready = False
        self._location_index_count = 0

    @staticmethod
    def _index_add_key(index: dict[str, dict[str, None]], location: str, key: str) -> None:
        if not location:
            return
        index.setdefault(location, {})[key] = None

    @staticmethod
    def _index_remove_key(index: dict[str, dict[str, None]], location: str, key: str) -> None:
        if not location:
            return
        bucket = index.get(location)
        if not bucket:
            return
        bucket.pop(key, None)
        if not bucket:
            index.pop(location, None)

    @staticmethod
    def _entry_parent_location(entry: dict[str, Any]) -> str:
        stored = str(entry.get("path") or "")
        if not stored:
            return ""
        return _normalize_location(Path(stored).parent)

    def _rebuild_location_index(
        self, *, cancel_event: threading.Event | None = None,
    ) -> None:
        _check_scan_cancelled(cancel_event)
        path_index: dict[str, dict[str, None]] = {}
        folder_index: dict[str, dict[str, None]] = {}
        parent_index: dict[str, dict[str, None]] = {}
        for key, entry in self._entries.items():
            _check_scan_cancelled(cancel_event)
            stored = str(entry.get("path") or "")
            archive = bool(stored and is_archive_source(stored))
            self._index_add_key(path_index, _normalize_location(entry.get("path")), key)
            if not archive:
                self._index_add_key(folder_index, _normalize_location(entry.get("folder")), key)
                if stored:
                    self._index_add_key(parent_index, self._entry_parent_location(entry), key)
        _check_scan_cancelled(cancel_event)
        self._path_index = path_index
        self._folder_index = folder_index
        self._parent_index = parent_index
        self._location_index_ready = True
        self._location_index_count = len(self._entries)

    def _ensure_location_index(self, cancel_event: threading.Event | None = None) -> None:
        if not self._location_index_ready or self._location_index_count != len(self._entries):
            self._rebuild_location_index(
                cancel_event=cancel_event if cancel_event is not None else self._scan_cancel_event
            )

    def _index_remove_entry(self, key: str, entry: dict[str, Any] | None) -> None:
        if not self._location_index_ready or entry is None:
            return
        stored = str(entry.get("path") or "")
        archive = bool(stored and is_archive_source(stored))
        self._index_remove_key(self._path_index, _normalize_location(entry.get("path")), key)
        if not archive:
            self._index_remove_key(self._folder_index, _normalize_location(entry.get("folder")), key)
            if stored:
                self._index_remove_key(self._parent_index, self._entry_parent_location(entry), key)

    def _index_add_entry(self, key: str, entry: dict[str, Any]) -> None:
        if not self._location_index_ready:
            return
        stored = str(entry.get("path") or "")
        archive = bool(stored and is_archive_source(stored))
        self._index_add_key(self._path_index, _normalize_location(entry.get("path")), key)
        if not archive:
            self._index_add_key(self._folder_index, _normalize_location(entry.get("folder")), key)
            if stored:
                self._index_add_key(self._parent_index, self._entry_parent_location(entry), key)

    def _finish_location_index_update(self) -> None:
        if self._location_index_ready:
            self._location_index_count = len(self._entries)

    def _update_location_index(
        self,
        old_key: str | None,
        old_entry: dict[str, Any] | None,
        new_key: str,
        new_entry: dict[str, Any],
        *,
        reinserted: bool = False,
    ) -> None:
        if not self._location_index_ready:
            return
        if old_key is not None and old_entry is not None:
            if old_key == new_key and not reinserted:
                if (
                    str(old_entry.get("path") or "") == str(new_entry.get("path") or "")
                    and str(old_entry.get("folder") or "") == str(new_entry.get("folder") or "")
                ):
                    self._finish_location_index_update()
                    return
                self._rebuild_location_index(cancel_event=self._scan_cancel_event)
                return
            self._index_remove_entry(old_key, old_entry)
        self._index_add_entry(new_key, new_entry)
        self._finish_location_index_update()

    def _locate_existing_key(
        self,
        level: Any,
        path: Path | str,
        folder: str | Path | None = None,
    ) -> str | None:
        """算出的 key 不存在时，按规范化位置找回已有条目。

        优先按文件路径匹配；路径对不上再按目录兜底。目录兜底只在不会误合并的
        情况下使用：候选条目的 path 为空，或它的父目录就是本次扫描的目录，且
        TUF 编号兼容（相同或一方为空）。
        """
        path = Path(path)
        tuf = _tuf_id(level)

        self._ensure_location_index()
        wanted_path = _normalize_location(path)
        if wanted_path:
            for attempt in range(2):
                stale = False
                for key in self._path_index.get(wanted_path, ()):
                    entry = self._entries.get(key)
                    if entry is None or _normalize_location(entry.get("path")) != wanted_path:
                        stale = True
                        continue
                    if not _tuf_compatible(tuf, _tuf_id(entry)):
                        continue
                    if stale:
                        break
                    return key
                if stale and attempt == 0:
                    self._rebuild_location_index(cancel_event=self._scan_cancel_event)
                    continue
                break

        folder_norm = _normalize_location(folder) if folder else ""
        if not folder_norm or is_archive_source(path):
            return None

        for attempt in range(2):
            candidates: list[str] = []
            stale = False
            for key in self._parent_index.get(folder_norm, ()):
                entry = self._entries.get(key)
                if entry is None:
                    stale = True
                    continue
                stored_path = str(entry.get("path") or "")
                if not stored_path:
                    stale = True
                    continue
                if is_archive_source(stored_path):
                    # 压缩包按文件区分，不并入同目录的谱面条目。
                    continue
                if _normalize_location(Path(stored_path).parent) != folder_norm:
                    stale = True
                    continue
                if _tuf_compatible(tuf, _tuf_id(entry)):
                    candidates.append(key)
            for key in self._folder_index.get(folder_norm, ()):
                entry = self._entries.get(key)
                if entry is None:
                    stale = True
                    continue
                if str(entry.get("path") or ""):
                    continue
                if _normalize_location(entry.get("folder")) != folder_norm:
                    stale = True
                    continue
                if _tuf_compatible(tuf, _tuf_id(entry)):
                    candidates.append(key)
            if stale and attempt == 0:
                self._rebuild_location_index(cancel_event=self._scan_cancel_event)
                continue
            if not candidates:
                return None
            return min(
                candidates,
                key=lambda item: (_tuf_id(self._entries[item]) is None, item),
            )
        return None

    def _existing_key_for(
        self,
        level: Any,
        path: Path | str,
        folder: str | Path | None = None,
    ) -> str | None:
        located = self._locate_existing_key(level, path, folder)
        if located is not None:
            return located
        key = self._entry_key(level, Path(path), folder)
        if key in self._entries:
            return key
        return None

    def dedupe_locations(self) -> list[tuple[str, str]]:
        """合并落在同一规范化路径上的重复条目，返回 (保留 key, 删除 key)。"""
        groups: dict[str, list[str]] = {}
        for key, entry in self._entries.items():
            location = _normalize_location(entry.get("path"))
            if location:
                groups.setdefault(location, []).append(key)
        merged: list[tuple[str, str]] = []
        for keys in groups.values():
            if len(keys) < 2:
                continue
            ordered = sorted(
                keys,
                key=lambda item: (_tuf_id(self._entries[item]) is None, item),
            )
            keep_key = ordered[0]
            for drop_key in ordered[1:]:
                keep = self._entries.get(keep_key)
                drop = self._entries.get(drop_key)
                if keep is None or drop is None:
                    continue
                if not _tuf_compatible(_tuf_id(keep), _tuf_id(drop)):
                    continue
                self._absorb_entry(keep_key, drop_key)
                merged.append((keep_key, drop_key))
        return merged

    def _absorb_entry(self, keep_key: str, drop_key: str) -> dict[str, Any]:
        keep = self._entries[keep_key]
        drop = self._entries[drop_key]
        old_keep = dict(keep)
        _merge_personal(keep, drop)
        for field, value in drop.items():
            # 解析状态与变速记录只属于保留的本地文件。
            if field in ("key", "added_at", "updated_at", "tags", "tuf_id", "parse_error", "speed_bpms"):
                continue
            current = keep.get(field)
            if current is None or current == "" or current == 0 or current == [] or current == {}:
                keep[field] = value
        keep["tuf_id"] = keep.get("tuf_id") or drop.get("tuf_id")
        keep["tags"] = _merge_tags(keep.get("tags"), drop.get("tags"))
        added = sorted(
            value
            for value in (str(keep.get("added_at") or ""), str(drop.get("added_at") or ""))
            if value
        )
        if added:
            keep["added_at"] = added[0]
        updated = sorted(
            value
            for value in (str(keep.get("updated_at") or ""), str(drop.get("updated_at") or ""))
            if value
        )
        keep["updated_at"] = updated[-1] if updated else _now()
        self._entries[keep_key] = keep
        self._entries.pop(drop_key, None)
        if self._location_index_ready:
            self._index_remove_entry(drop_key, drop)
            if (
                str(old_keep.get("path") or "") != str(keep.get("path") or "")
                or str(old_keep.get("folder") or "") != str(keep.get("folder") or "")
            ):
                self._rebuild_location_index(cancel_event=self._scan_cancel_event)
            else:
                self._finish_location_index_update()
        return keep

    @staticmethod
    def _local_key(
        entry: dict[str, Any], folder: Path | str | None = None,
        path: Path | str | None = None,
    ) -> str:
        chart = Path(path if path is not None else str(entry.get("path") or ""))
        location = folder if folder is not None else entry.get("folder")
        stored = Path(str(entry.get("path") or ""))
        if path is not None and stored.suffix.lower() == chart.suffix.lower() and is_archive_source(stored):
            return f"file:{str(chart).lower()}"
        return LevelLibraryDB._entry_key({}, chart, location)

    def _replacement_key(
        self, entry: dict[str, Any], old_key: str, *, duplicate: bool = False,
        removed_keys: tuple[str, ...] = (),
    ) -> str:
        canonical = self._entry_key(
            entry, Path(str(entry.get("path") or "")), entry.get("folder")
        )
        new_key = (
            f"{canonical}:{self._local_key(entry)}"
            if duplicate and _tuf_id(entry) else canonical
        )
        if new_key not in (old_key, *removed_keys) and new_key in self._entries:
            raise ValueError(f"目标编号已被条目 {new_key} 占用，未修改谱面库")
        return new_key

    def _record_rekey(self, old_key: str, new_key: str) -> None:
        if old_key != new_key and old_key in self._baseline_entries:
            self._rekey_sources.add(old_key)

    def matches_location_key(
        self, key: str, expected: str, folder: Path | str, path: Path | str,
    ) -> bool:
        entry = self._entries.get(key)
        if entry is None or entry.get("key") != key:
            return False
        local = self._local_key(entry, folder, path)
        tuf = _tuf_id(entry)
        allowed = {local}
        current_local = self._local_key(entry)
        if not tuf and key != current_local:
            return False
        if tuf:
            if key not in (current_local, f"tuf:{tuf}", f"tuf:{tuf}:{current_local}"):
                return False
            allowed.update((f"tuf:{tuf}", f"tuf:{tuf}:{local}"))
        return expected in allowed

    def location_key(self, key: str, folder: Path | str, path: Path | str) -> str:
        entry = self._entries.get(key)
        if entry is None:
            raise KeyError(key)
        updated = dict(entry, path=str(path), folder=str(folder))
        tuf = _tuf_id(entry)
        duplicate = bool(tuf and key.startswith(f"tuf:{tuf}:"))
        if key == self._local_key(entry) and key == self._local_key(updated):
            return key
        local = self._local_key(entry, folder, path)
        canonical = f"tuf:{tuf}" if tuf else local
        if canonical != key and canonical in self._entries:
            duplicate = bool(tuf)
        new_key = f"{canonical}:{local}" if duplicate and tuf else canonical
        if new_key != key and new_key in self._entries:
            raise ValueError(f"目标编号已被条目 {new_key} 占用，未修改谱面库")
        return new_key

    def find_by_folder(self, folder: Path | str) -> tuple[str, dict[str, Any]] | None:
        wanted = str(folder).casefold()
        for key, entry in self._entries.items():
            if str(entry.get("folder") or "").casefold() == wanted:
                return key, entry
        return None

    def move_entry(
        self,
        key: str,
        folder: Path | str,
        path: Path | str,
        *,
        category: str | None = None,
        band: str | None = None,
        collection: str | None = None,
    ) -> dict[str, Any]:
        entry = self._entries.get(key)
        if entry is None:
            raise KeyError(key)
        folder_path = Path(folder)
        chart_path = Path(path)
        new_key = self.location_key(key, folder_path, chart_path)
        if new_key != key and new_key in self._entries:
            raise ValueError(f"目标位置已被条目 {new_key} 占用")
        old_entry = dict(entry)
        self._record_rekey(key, new_key)
        self._entries.pop(key, None)
        entry["key"] = new_key
        entry["folder"] = str(folder_path)
        entry["path"] = str(chart_path)
        entry["filename"] = chart_path.name
        if category is not None:
            entry["category"] = category
        if band is not None:
            entry["band"] = band
        if collection is not None:
            entry["collection"] = collection
            if collection:
                entry["category"] = "Collection"
                self._collection_names.add(collection)
        try:
            entry["size"] = chart_path.stat().st_size
        except OSError:
            pass
        entry["updated_at"] = _now()
        self._entries[new_key] = entry
        self._update_location_index(key, old_entry, new_key, entry, reinserted=True)
        return entry

    def apply_archive_extraction(self, key: str, result: Any) -> dict[str, Any]:
        previous = deepcopy(self._entries), set(self._rekey_sources)
        original = deepcopy(self._entries[key])
        try:
            target = self._entry_at_path(Path(result.main_path))
            if target is not None and target.get("key") != key:
                entry = self.merge_entries(key, str(target["key"]))
                key = str(entry["key"])
            entry = self.move_entry(key, result.folder, result.main_path)
            entry = self.set_variant(entry["key"], result.member)
            if is_tuf_bound(original):
                for field in ("song", "artist", "charter"):
                    if field in original:
                        entry[field] = deepcopy(original[field])
            return entry
        except Exception:
            self._entries, self._rekey_sources = previous
            self._invalidate_location_index()
            raise

    def _upsert_bound_entry(
        self,
        existing: dict[str, Any],
        key: str,
        data: dict[str, Any],
        path: Path,
        extra: dict[str, Any],
    ) -> dict[str, Any]:
        """已绑定条目重新导入/重扫：只刷新文件信息与本地数值。

        TUF 元数据（曲名、曲师、谱师、难度、VFX、链接、统计等）和未知字段
        （review_*、collection 等）全部保留，避免重扫把已绑定信息覆盖成空。
        """
        entry = dict(existing)
        entry["key"] = key
        entry["path"] = str(path)
        entry["filename"] = path.name
        folder = extra.get("folder")
        if folder:
            entry["folder"] = str(folder)
        try:
            entry["size"] = path.stat().st_size
        except OSError:
            entry["size"] = int(existing.get("size") or 0)
        variant = extra.get("variant")
        if variant is not None:
            entry["variant"] = str(variant)
        parse_error = extra.get("parse_error")
        if parse_error is None:
            parse_error = existing.get("parse_error", "")
        entry["parse_error"] = str(parse_error or "")
        if "speed_bpms" in extra:
            entry["speed_bpms"] = list(extra["speed_bpms"])
        game_difficulty = extra.get("game_difficulty")
        if game_difficulty is not None:
            entry["game_difficulty"] = str(game_difficulty or "")
        # 分类/难度段/合集按路径刷新，语义沿用未绑定条目的 upsert：
        # 非空覆盖，空值保留原值；合集仍归到 Collection 分类。
        category = extra.get("category")
        if category:
            entry["category"] = str(category)
        band = extra.get("band")
        if band:
            entry["band"] = str(band)
        collection = extra.get("collection")
        if collection:
            entry["collection"] = str(collection)
        final_collection = str(entry.get("collection") or "").strip()
        if final_collection:
            self._collection_names.add(final_collection)
            entry["category"] = "Collection"
        if not entry["parse_error"].strip():
            entry.update(_local_number_fields(data))
        entry["meta_missing"] = []
        # 扫描时识别出的编号不能改绑已有 TUF；绑定状态保持为真。
        entry["tuf_id"] = existing.get("tuf_id") or data.get("tuf_id")
        entry["tuf_bound"] = True
        entry["added_at"] = existing.get("added_at") or _now()
        entry["updated_at"] = _now()
        canonical = self._entry_key(entry, path, entry.get("folder"))
        tuf = _tuf_id(entry)
        duplicate = bool(tuf and key.startswith(f"tuf:{tuf}:"))
        if canonical != key and canonical in self._entries:
            duplicate = bool(tuf)
        new_key = self._replacement_key(entry, key, duplicate=duplicate)
        entry["key"] = new_key
        self._record_rekey(key, new_key)
        self._entries.pop(key, None)
        self._entries[new_key] = entry
        self._update_location_index(key, existing, new_key, entry, reinserted=True)
        return entry

    def upsert(self, level: Any, path: Path | str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        path = Path(path)
        extra = dict(extra or {})
        data = level.to_dict() if level is not None else {}
        if not isinstance(data, dict):
            data = {}
        key = self._existing_key_for(level, path, extra.get("folder")) or self._entry_key(
            level, path, extra.get("folder")
        )
        existing = self._entries.get(key, {})
        scan_duplicate = bool(
            extra.get("source") == "scan"
            and is_tuf_bound(existing)
            and self._locate_existing_key(level, path, extra.get("folder")) is None
            and existing.get("path")
            and Path(existing["path"]).exists()
        )
        if scan_duplicate:
            key = self._replacement_key(
                dict(data, path=str(path), folder=extra.get("folder")), key,
                duplicate=True,
            )
            existing = {}
        if existing and is_tuf_bound(existing):
            return self._upsert_bound_entry(existing, key, data, path, extra)
        old_entry = existing if existing else None

        def keep(field: str, default: Any = None) -> Any:
            value = data.get(field)
            if value is None or value == "" or value == 0 or value == [] or value == {}:
                return existing.get(field, default)
            return value

        tuf_id = data.get("tuf_id")
        entry = {
            "key": key,
            "song": data.get("song") or "",
            "artist": data.get("artist") or "",
            "charter": data.get("charter") or "",
            "vfxers": data.get("vfxers") or [],
            "difficulty": data.get("difficulty") or "",
            "difficulty_id": keep("difficulty_id"),
            "difficulty_type": keep("difficulty_type", ""),
            "difficulty_color": keep("difficulty_color", ""),
            "difficulty_icon": keep("difficulty_icon", ""),
            "difficulty_sort_order": keep("difficulty_sort_order"),
            "base_score": keep("base_score"),
            "bpm": data.get("bpm"),
            "duration_ms": data.get("duration_ms"),
            "tilecount": data.get("tilecount"),
            "auto_tile_count": (
                int(data.get("auto_tile_count") or 0)
                if data.get("tuf_id")
                else keep("auto_tile_count", 0)
            ),
            "midspin_count": data.get("midspin_count") or 0,
            # 扫描/绑定都会重新给出这个值；服务端条目没有时保持为空，
            # 让 expected_hits 回到 tilecount - auto_tile_count。
            "playable_hits": data.get("playable_hits"),
            "variant": existing.get("variant", ""),
            "meta_missing": existing.get("meta_missing", []),
            "tuf_id": tuf_id if tuf_id else existing.get("tuf_id"),
            "dl_link": data.get("dl_link") or existing.get("dl_link", ""),
            "workshop_link": data.get("workshop_link") or existing.get("workshop_link", ""),
            "video_link": data.get("video_link") or existing.get("video_link", ""),
            "file_id": data.get("file_id") or existing.get("file_id", ""),
            "tags": data.get("tags") or existing.get("tags", []),
            "curation_type_ids": keep("curation_type_ids", []),
            "clears": keep("clears", 0),
            "unique_clears": keep("unique_clears", 0),
            "likes": keep("likes", 0),
            "download_count": keep("download_count", 0),
            "raw": keep("raw", {}),
            "filename": path.name,
            "path": str(path),
            "folder": extra.get("folder") or existing.get("folder", ""),
            "category": extra.get("category") or existing.get("category", ""),
            "band": extra.get("band") or existing.get("band", ""),
            "collection": extra.get("collection") or existing.get("collection", ""),
            "game_difficulty": extra.get("game_difficulty")
            if extra.get("game_difficulty") is not None
            else existing.get("game_difficulty", ""),
            "parse_error": extra.get("parse_error")
            if extra.get("parse_error") is not None
            else existing.get("parse_error", ""),
        }
        try:
            entry["size"] = path.stat().st_size
        except OSError:
            entry["size"] = int(existing.get("size") or 0)
        merged = {
            k: v
            for k, v in extra.items()
            if v is not None
            and k not in ("folder", "category", "band", "collection", "game_difficulty")
        }
        entry.update(merged)
        entry.update({k: existing[k] for k in _PERSONAL if k in existing})
        if scan_duplicate:
            entry["tuf_bound"] = False
        elif "tuf_bound" in existing:
            entry["tuf_bound"] = bool(existing["tuf_bound"])
        else:
            entry["tuf_bound"] = _tuf_bound_heuristic(entry)
        collection = str(entry.get("collection") or "").strip()
        if collection:
            self._collection_names.add(collection)
            entry["category"] = "Collection"
        entry["added_at"] = existing.get("added_at") or _now()
        entry["updated_at"] = _now()
        self._entries[key] = entry
        self._update_location_index(
            key if old_entry is not None else None,
            old_entry,
            key,
            entry,
        )
        return entry

    def delete(self, key: str, delete_file: bool = False) -> bool:
        entry = self._entries.pop(key, None)
        if entry is None:
            return False
        self._index_remove_entry(key, entry)
        self._finish_location_index_update()
        if delete_file and entry.get("path"):
            try:
                Path(entry["path"]).unlink()
            except OSError:
                pass
        return True

    def find_by_tuf(self, tuf_id: int, exclude_key: str = "") -> list[tuple[str, dict[str, Any]]]:
        try:
            wanted = int(tuf_id)
        except (TypeError, ValueError):
            return []
        matches: list[tuple[str, dict[str, Any]]] = []
        for key, entry in self._entries.items():
            if key == exclude_key:
                continue
            try:
                current = int(entry.get("tuf_id") or 0)
            except (TypeError, ValueError):
                current = 0
            if current == wanted:
                matches.append((key, entry))
        return matches

    def bind_tuf(
        self, key: str, level: LevelInfo, *, duplicate_mode: str = "error",
    ) -> dict[str, Any]:
        entry = self._entries.get(key)
        if entry is None:
            raise KeyError(key)
        if duplicate_mode not in ("error", "keep", "merge"):
            raise ValueError("未知的重复条目处理方式")
        data = dict(entry)
        data.update(level.to_dict())
        for field in _LOCATION_FIELDS:
            if field == "key":
                continue
            if entry.get(field) not in (None, "", [], {}):
                data[field] = entry.get(field)
        data["tuf_id"] = int(level.tuf_id) if level.tuf_id else None
        duplicates = self.find_by_tuf(data["tuf_id"], exclude_key=key)
        if duplicates and duplicate_mode == "error":
            raise ValueError("该 TUF 编号已存在，请明确选择合并或保留双份")
        # 本地文件本身是否解析失败与 TUF 元数据无关，绑定后仍要保留提示。
        data["parse_error"] = entry.get("parse_error") or ""
        # 本地优先：物量/可击物量/BPM/时长来自本地解析，TUF 只补元数据。
        # 本地文件解析失败时才退回 TUF 的 tilecount / auto / midspin。
        local = _local_number_fields(entry)
        if local:
            data.update(local)
        data["tuf_bound"] = True
        data["meta_missing"] = []
        data["tags"] = _merge_tags(entry.get("tags"), data.get("tags"))
        data["added_at"] = entry.get("added_at") or _now()
        data["updated_at"] = _now()
        removed = (
            tuple(dup_key for dup_key, _entry in duplicates)
            if duplicate_mode == "merge" else ()
        )
        if removed:
            for _dup_key, duplicate_entry in duplicates:
                data = self._merged_entry(data, duplicate_entry)
        new_key = self._replacement_key(
            data, key, duplicate=bool(duplicates and duplicate_mode == "keep"),
            removed_keys=removed,
        )
        data["key"] = new_key
        self._record_rekey(key, new_key)
        self._entries.pop(key, None)
        for removed_key in removed:
            self._record_rekey(removed_key, new_key)
            self._entries.pop(removed_key, None)
        self._entries[new_key] = data
        self._index_remove_entry(key, entry)
        if duplicate_mode == "merge":
            for dup_key, duplicate_entry in duplicates:
                self._index_remove_entry(dup_key, duplicate_entry)
        self._index_add_entry(new_key, data)
        self._finish_location_index_update()
        return data

    def set_variant(self, key: str, member: str, *, cancel_event=None) -> dict[str, Any]:
        """把条目切换到容器里的指定谱面变体，并按该成员重解析。

        只改索引里的解析结果，不移动或重命名磁盘文件。变体不存在/解析失败时
        抛 ``ValueError``，条目保持原样，由详情页展示错误。
        """
        entry = self._entries.get(key)
        if entry is None:
            raise KeyError(key)
        container = variant_container(entry)
        if container is None:
            raise ValueError("找不到谱面容器")
        profile = parse_chart_member(container, member, cancel_event=cancel_event)
        _check_scan_cancelled(cancel_event)
        if profile.error:
            # 解析失败的成员不写入条目，避免把索引指向一个用不了的变体。
            raise ValueError(profile.error)
        entry["variant"] = member
        entry["updated_at"] = _now()
        path = Path(str(entry.get("path") or ""))
        folder_text = str(entry.get("folder") or "").strip()
        folder = Path(folder_text) if folder_text else path.parent
        _apply_profile(entry, profile)
        entry["meta_missing"] = (
            [] if is_tuf_bound(entry) else _missing_meta(profile)
        )
        if profile.tile_count:
            entry["tilecount"] = int(profile.tile_count)
        bpm = _float_or_none(profile.bpm)
        if bpm:
            entry["bpm"] = bpm
        duration = _float_or_none(profile.song_duration_ms)
        if duration:
            entry["duration_ms"] = duration
        if str(profile.difficulty or "").strip():
            entry["game_difficulty"] = str(profile.difficulty).strip()
        _apply_name_fallbacks(entry, path, folder, member)
        return entry

    @staticmethod
    def _merged_entry(keep: dict[str, Any], drop: dict[str, Any]) -> dict[str, Any]:
        merged = dict(keep)
        _merge_personal(merged, drop)
        for field, value in drop.items():
            if field in _LOCATION_FIELDS or field in ("updated_at", "tags", "parse_error"):
                continue
            current = merged.get(field)
            if current is None or current == "" or current == 0 or current == [] or current == {}:
                merged[field] = value
        merged["tuf_id"] = keep.get("tuf_id") or drop.get("tuf_id")
        merged["tags"] = _merge_tags(keep.get("tags"), drop.get("tags"))
        added = sorted(
            value
            for value in (str(keep.get("added_at") or ""), str(drop.get("added_at") or ""))
            if value
        )
        merged["added_at"] = added[0] if added else _now()
        merged["updated_at"] = _now()
        return merged

    def merge_entries(self, keep_key: str, drop_key: str) -> dict[str, Any]:
        keep = self._entries.get(keep_key)
        drop = self._entries.get(drop_key)
        if keep is None or drop is None:
            raise KeyError(keep_key if keep is None else drop_key)
        if keep_key == drop_key:
            raise ValueError("不能将条目与自身合并")
        if not _tuf_compatible(_tuf_id(keep), _tuf_id(drop)):
            raise ValueError("不同 TUF 编号的条目不能合并")
        merged = self._merged_entry(keep, drop)
        canonical = self._entry_key(
            merged, Path(str(merged.get("path") or "")), merged.get("folder")
        )
        duplicate = canonical not in (keep_key, drop_key) and canonical in self._entries
        new_key = self._replacement_key(
            merged, keep_key, duplicate=duplicate, removed_keys=(drop_key,)
        )
        merged["key"] = new_key
        self._record_rekey(keep_key, new_key)
        self._record_rekey(drop_key, new_key)
        self._entries.pop(keep_key, None)
        self._entries.pop(drop_key, None)
        self._entries[new_key] = merged
        self._index_remove_entry(keep_key, keep)
        self._index_remove_entry(drop_key, drop)
        self._index_add_entry(new_key, merged)
        self._finish_location_index_update()
        return merged

    def unbind_tuf(self, key: str) -> dict[str, Any]:
        original = self._entries.get(key)
        if original is None:
            raise KeyError(key)
        entry = dict(original)
        entry["tuf_id"] = None
        entry["tuf_bound"] = False
        entry["meta_missing"] = []
        for field, default in _TUF_ONLY_DEFAULTS.items():
            entry[field] = default() if callable(default) else default
        band = str(entry.get("band") or "")
        if band:
            entry["difficulty"] = band
        elif str(entry.get("category") or "") in ("Unranked", "Censored", "Impossible"):
            entry["difficulty"] = str(entry["category"])
        entry["updated_at"] = _now()
        new_key = self._replacement_key(entry, key)
        entry["key"] = new_key
        self._record_rekey(key, new_key)
        self._entries.pop(key, None)
        self._entries[new_key] = entry
        self._update_location_index(key, original, new_key, entry, reinserted=True)
        return entry

    def scan(
        self,
        directory: Path | str,
        *,
        cancel_event: threading.Event | None = None,
        archive_prepare: Any = None,
        retry_paths: list[str] | None = None,
        force_rescan: bool = False,
    ) -> ScanResult:
        _check_scan_cancelled(cancel_event)
        # 普通扫描保持旧行为；可取消扫描失败后不能留下可被误保存的半库。
        previous = (
            deepcopy(self._entries), set(self._collection_names), set(self._rekey_sources)
        ) if cancel_event is not None else None
        previous_cancel_event = self._scan_cancel_event
        self._scan_cancel_event = cancel_event
        try:
            result = self._scan(
                directory,
                cancel_event=cancel_event,
                archive_prepare=archive_prepare,
                retry_paths=retry_paths,
                force_rescan=force_rescan,
            )
            _check_scan_cancelled(cancel_event)
            return result
        except (ScanCancelled, ArchiveExtractionCancelled):
            if previous is not None:
                self._entries, self._collection_names, self._rekey_sources = previous
            self._invalidate_location_index()
            raise
        finally:
            self._scan_cancel_event = previous_cancel_event

    def _scan(
        self, directory: Path | str, *, cancel_event: threading.Event | None = None,
        archive_prepare: Any = None, retry_paths: list[str] | None = None,
        force_rescan: bool = False,
    ) -> ScanResult:
        # 不先 resolve：联接根或祖先必须在跟随目标前被拒绝。
        _check_scan_cancelled(cancel_event)
        root = Path(os.path.abspath(directory))
        result = ScanResult()
        try:
            _copy_check_ancestors(root)
            _copy_snapshot(root, directory=True)
        except (OSError, ValueError) as exc:
            result.scan_errors.append(f"扫描根目录不可用：{exc}")
            result.failed_count += 1
            result.add_issue(
                root, "根目录扫描失败",
                f"根目录不可用，目录不能按勾选源文件重试：{exc}", retryable=False,
            )
            return result
        _check_scan_cancelled(cancel_event)
        self.dedupe_locations()
        self._ensure_location_index()
        scan_cache: ScanMetadataCache | None = None
        try:
            scan_cache = ScanMetadataCache(
                scan_cache_path(self.path), schema_version=LIBRARY_SCHEMA_VERSION
            )
        except (OSError, ValueError) as exc:
            logger.warning("谱面扫描缓存读取失败，已忽略：%s", exc)
        reuse_cache = bool(
            scan_cache is not None and not force_rescan and retry_paths is None
        )
        files: list[Path] = []
        retry_mode = retry_paths is not None
        if retry_mode:
            files = self._collect_retry_files(root, retry_paths, result, cancel_event)
        else:
            pending = [root]
            while pending:
                _check_scan_cancelled(cancel_event)
                folder = pending.pop()
                try:
                    _copy_check_ancestors(folder)
                    _copy_snapshot(folder, directory=True)
                    with os.scandir(folder) as entries:
                        for child in entries:
                            _check_scan_cancelled(cancel_event)
                            child_path = Path(child.path)
                            try:
                                info = child.stat(follow_symlinks=False)
                                if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                                    result.skipped_count += 1
                                    result.add_issue(
                                        child_path, "联接跳过",
                                        "符号链接或重解析点不会跟随扫描", retryable=False,
                                    )
                                    continue
                                if stat.S_ISDIR(info.st_mode):
                                    pending.append(child_path)
                                elif stat.S_ISREG(info.st_mode) and child_path.suffix.lower() in CHART_SUFFIXES:
                                    files.append(child_path)
                            except OSError as exc:
                                result.scan_errors.append(f"扫描条目失败：{child.path}：{exc}")
                                result.failed_count += 1
                                retryable = child_path.suffix.lower() in CHART_SUFFIXES
                                explanation = (
                                    f"无法读取条目信息：{exc}"
                                    if retryable
                                    else f"无法读取条目信息且不是可重试的谱面源文件：{exc}"
                                )
                                result.add_issue(
                                    child_path, "条目扫描失败", explanation, retryable=retryable,
                                )
                except (OSError, ValueError) as exc:
                    result.scan_errors.append(f"扫描目录失败：{folder}：{exc}")
                    result.failed_count += 1
                    result.add_issue(
                        folder, "目录扫描失败",
                        f"目录无法读取或无法安全检查，不能按勾选源文件重试：{exc}",
                        retryable=False,
                    )
        charts_by_folder: dict[Path, list[Path]] = {}
        for path in files:
            _check_scan_cancelled(cancel_event)
            if not is_archive_source(path):
                charts_by_folder.setdefault(path.parent, []).append(path)
        folders = set(charts_by_folder)
        for folder in sorted(folders):
            _check_scan_cancelled(cancel_event)
            charts = charts_by_folder[folder]
            if not charts:
                continue
            path = folder
            try:
                path = _pick_main_chart(charts)
                if retry_mode and not is_archive_source(path):
                    existing = self._entry_at_path(path) or self._entry_at_folder(folder)
                    saved_variant = str((existing or {}).get("variant") or "").strip()
                    if existing is not None and saved_variant:
                        saved_folder = Path(str(existing.get("folder") or folder))
                        saved_path = saved_folder / saved_variant
                        primary_path = Path(str(existing.get("path") or path))
                        if (
                            ".." in Path(saved_variant).parts
                            or saved_path != path
                            or primary_path != saved_path
                        ):
                            reason = (
                                f"已保存的变体「{saved_variant}」与目录主谱面不同，"
                                "无法单独重试；请重新导入整个目录"
                            )
                            result.scan_errors.append(f"扫描谱面失败：{folder}：{reason}")
                            result.failed_count += 1
                            result.add_issue(
                                path, "谱面变体需重新导入", reason, retryable=False,
                            )
                            continue
                _copy_check_ancestors(path)
                _copy_snapshot(path)
                self._scan_chart(
                    path=path, folder=folder, root=root, result=result,
                    **({"cancel_event": cancel_event} if cancel_event is not None else {}),
                    scan_cache=scan_cache, use_scan_cache=reuse_cache,
                )
            except (OSError, ValueError) as exc:
                result.scan_errors.append(f"扫描谱面失败：{folder}：{exc}")
                result.failed_count += 1
                retryable = isinstance(exc, OSError)
                explanation = (
                    f"谱面无法读取或检查：{exc}"
                    if retryable
                    else f"谱面路径或变体未通过安全校验：{exc}"
                )
                result.add_issue(path, "谱面扫描失败", explanation, retryable=retryable)
        copy_budget = _CopyReadBudget(_COPY_SCAN_BYTES)
        for archive in sorted(
            path for path in files if is_archive_source(path)
        ):
            _check_scan_cancelled(cancel_event)
            try:
                _copy_check_ancestors(archive)
                _copy_snapshot(archive)
                prepared = None
                if archive_prepare is not None:
                    if scan_cache is not None:
                        scan_cache.invalidate(_normalize_location(archive))
                    try:
                        prepared = archive_prepare(archive)
                    except ArchiveExtractionCancelled:
                        raise
                    except ArchiveExtractionError as exc:
                        message = f"自动解压失败：{archive}：{exc}"
                        result.extract_errors.append(message)
                        result.scan_errors.append(message)
                        no_chart = "没有找到 .adofai" in str(exc)
                        unsafe = any(
                            marker in str(exc)
                            for marker in (
                                "符号链接", "重解析", "不安全", "特殊文件",
                                "重名", "文件与目录冲突", "DOS 目录属性",
                            )
                        )
                        result.add_issue(
                            archive,
                            "无谱面跳过" if no_chart else "压缩包解压失败",
                            f"自动解压失败：{exc}"
                            + ("；压缩包内容未通过安全校验，不能自动重试" if unsafe else ""),
                            retryable=not (no_chart or unsafe),
                        )
                        continue
                    if (
                        _archive_has_extracted_copy(
                            archive, folders, copy_budget, cancel_event=cancel_event,
                        )
                        and self._entry_at_path(archive) is None
                    ):
                        continue
                elif _archive_has_extracted_copy(
                    archive, folders, copy_budget, cancel_event=cancel_event,
                ):
                    continue
                self._scan_chart(
                    path=archive, folder=archive.parent, root=root, result=result,
                    **({"cancel_event": cancel_event} if cancel_event is not None else {}),
                    **({"prepared_archive": prepared} if prepared is not None else {}),
                    scan_cache=scan_cache if archive_prepare is None else None,
                    use_scan_cache=reuse_cache and archive_prepare is None,
                )
            except (OSError, ValueError) as exc:
                result.scan_errors.append(f"扫描压缩包失败：{archive}：{exc}")
                result.failed_count += 1
                retryable = isinstance(exc, OSError)
                explanation = (
                    f"压缩包无法读取或检查：{exc}"
                    if retryable
                    else f"压缩包路径或状态未通过安全校验：{exc}"
                )
                result.add_issue(archive, "压缩包扫描失败", explanation, retryable=retryable)
        _check_scan_cancelled(cancel_event)
        self._ensure_location_index()
        if scan_cache is not None:
            scan_cache.save()
        return result

    def _collect_retry_files(
        self,
        root: Path,
        retry_paths: list[str],
        result: "ScanResult",
        cancel_event: threading.Event | None,
    ) -> list[Path]:
        files: list[Path] = []
        seen: set[str] = set()
        root_key = os.path.normcase(str(root))

        def reject(
            path: Path,
            kind: str,
            reason: str,
            *,
            retryable: bool = False,
            skipped: bool = False,
        ) -> None:
            result.add_issue(path, kind, reason, retryable=retryable)
            if skipped:
                result.skipped_count += 1
                return
            result.failed_count += 1
            result.scan_errors.append(f"{kind}：{path}：{reason}")

        for raw in retry_paths:
            _check_scan_cancelled(cancel_event)
            try:
                text = os.fsdecode(os.fspath(raw))
            except TypeError:
                text = str(raw)
            candidate = Path(os.path.abspath(text))
            if not os.path.isabs(text):
                reject(
                    candidate, "重试路径无效",
                    "重试路径必须是绝对路径，未扫描该目标", retryable=False,
                )
                continue
            key = os.path.normcase(os.path.normpath(str(candidate)))
            if key in seen:
                continue
            seen.add(key)
            try:
                inside = os.path.commonpath([root_key, key]) == root_key and key != root_key
            except ValueError:
                inside = False
            if not inside:
                reject(
                    candidate, "重试路径无效",
                    "路径不在本次扫描根目录内，未遍历父目录或其他文件", retryable=False,
                )
                continue
            try:
                _copy_check_ancestors(candidate)
            except (OSError, ValueError) as exc:
                reject(
                    candidate, "重试路径无效",
                    f"父目录无法读取或无法安全检查，不能安全重试：{exc}",
                    retryable=False,
                )
                continue
            try:
                info = candidate.lstat()
            except OSError as exc:
                reject(
                    candidate, "重试路径失效",
                    f"源文件不存在或无法访问，未遍历父目录：{exc}", retryable=False,
                )
                continue
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                reject(
                    candidate, "联接跳过",
                    "重试目标是符号链接或重解析点，未跟随扫描",
                    retryable=False, skipped=True,
                )
                continue
            if stat.S_ISDIR(info.st_mode):
                reject(
                    candidate, "重试路径无效",
                    "重试目标为目录，仅扫描勾选源文件，不遍历目录", retryable=False,
                )
                continue
            if (
                not stat.S_ISREG(info.st_mode)
                or candidate.suffix.lower() not in CHART_SUFFIXES
            ):
                reject(
                    candidate, "重试路径无效",
                    "重试目标不是受支持的普通谱面或压缩包源文件", retryable=False,
                )
                continue
            files.append(candidate)
        return files

    def _entry_at_path(self, path: Path) -> dict[str, Any] | None:
        """按规范化路径找已有条目，用于读取用户保存的变体选择。"""
        wanted = _normalize_location(path)
        if not wanted:
            return None
        self._ensure_location_index()
        for attempt in range(2):
            stale = False
            for key in self._path_index.get(wanted, ()):
                entry = self._entries.get(key)
                if entry is None or _normalize_location(entry.get("path")) != wanted:
                    stale = True
                    continue
                if stale:
                    break
                return entry
            if stale and attempt == 0:
                self._rebuild_location_index(cancel_event=self._scan_cancel_event)
                continue
            return None
        return None

    def _entry_at_folder(self, folder: Path) -> dict[str, Any] | None:
        """按文件夹找本机谱面条目（压缩包条目按文件区分，不参与）。"""
        wanted = _normalize_location(folder)
        if not wanted:
            return None
        self._ensure_location_index()
        for attempt in range(2):
            stale = False
            for key in self._folder_index.get(wanted, ()):
                entry = self._entries.get(key)
                if entry is None or _normalize_location(entry.get("folder")) != wanted:
                    stale = True
                    continue
                stored = str(entry.get("path") or "")
                if stored and is_archive_source(stored):
                    stale = True
                    continue
                if stale:
                    break
                return entry
            if stale and attempt == 0:
                self._rebuild_location_index(cancel_event=self._scan_cancel_event)
                continue
            return None
        return None

    def _level_from_profile(
        self,
        profile: ARDProfile,
        path: Path,
        folder: Path,
        tuf_id: int | None,
        variant: str,
        difficulty: str = "",
    ) -> tuple[LevelInfo, list[str]]:
        """把解析结果转成 LevelInfo，并为缺失字段套用文件名/文件夹名兜底。"""
        song = (profile.song or "").strip()
        artist = (profile.artist or "").strip()
        charter = (profile.author or "").strip()
        fallback_song, fallback_artist = _fallback_meta(path, folder, variant)
        song = song or fallback_song
        artist = artist or fallback_artist
        missing = [] if profile.error else _missing_meta(profile)
        return (
            LevelInfo(
                tuf_id=tuf_id,
                song=song,
                artist=artist,
                charter=charter,
                difficulty=difficulty,
                bpm=_float_or_none(profile.bpm),
                duration_ms=_float_or_none(profile.song_duration_ms),
                tilecount=profile.tile_count or None,
                auto_tile_count=int(profile.auto_tile_count or 0),
                midspin_count=int(profile.midspin_count or 0),
                playable_hits=(
                    int(profile.playable_hits)
                    if profile.tile_count and not profile.error
                    else None
                ),
            ),
            missing,
        )

    def _scan_chart(
        self,
        path: Path,
        folder: Path,
        root: Path,
        result: "ScanResult",
        cancel_event: threading.Event | None = None,
        prepared_archive: Any = None,
        scan_cache: ScanMetadataCache | None = None,
        use_scan_cache: bool = False,
    ) -> None:
        _check_scan_cancelled(cancel_event)
        archive_source = is_archive_source(path)
        existing = self._entry_at_path(path)
        if existing is None and not archive_source:
            # 同一个文件夹换主谱面（文件大小变化）时仍能认出旧条目。
            existing = self._entry_at_folder(folder)
        variant = str((existing or {}).get("variant") or "").strip()
        # 旧库在坏包无法列出成员时用包名占位。修复后应重新识别主谱面。
        if archive_source and variant == path.name and existing and existing.get("parse_error"):
            variant = ""
        variant_differs = False
        if existing is not None and variant and not archive_source:
            saved_folder = Path(str(existing.get("folder") or folder))
            if ".." not in Path(variant).parts and saved_folder / variant == path:
                folder = saved_folder
            else:
                variant_differs = True
        container = path if archive_source else folder
        parse_issue_retryable = True
        parse_issue_reason = ""
        cache_key = ""
        cache_identity: tuple[int, ...] | None = None
        cache_member = ""
        cache_default = False
        cache_hit = False
        try:
            if prepared_archive is not None:
                cache_key = _normalize_location(path)
                if scan_cache is not None:
                    scan_cache.invalidate(cache_key)
                profile = parse_ard(str(prepared_archive.main_path))
                variant = prepared_archive.member
            elif archive_source:
                cache_identity = _copy_snapshot(path)
                cache_key = _normalize_location(path)
                requested_variant = variant
                cache_member = variant
                if scan_cache is not None and use_scan_cache:
                    hit = scan_cache.lookup(
                        cache_key,
                        cache_identity,
                        variant,
                        allow_default=not variant,
                    )
                    if hit is not None:
                        cache_member, metadata = hit
                        profile = _profile_from_scan_cache(metadata, cache_member)
                        variant = cache_member
                        cache_hit = True
                if not cache_hit:
                    if not is_package_file(path):
                        profile = ARDProfile(path=str(path), error="压缩包损坏或无法验证")
                    else:
                        # 默认成员名和谱面信息取自同一次解码，失败时不重开容器。
                        profile = parse_chart_member(
                            path, variant, cancel_event=cancel_event
                        )
                        if not variant and profile.path != str(path):
                            variant = profile.path
                    cache_member = variant or (
                        profile.path if profile.path != str(path) else ""
                    )
                    cache_default = not requested_variant
            elif variant:
                member = folder / variant
                if not member.is_relative_to(folder) or ".." in Path(variant).parts:
                    raise ValueError("已保存变体超出谱面目录")
                _copy_check_ancestors(member)
                cache_identity = _copy_snapshot(member)
                cache_key = _normalize_location(member)
                cache_member = variant
                if scan_cache is not None and use_scan_cache:
                    hit = scan_cache.lookup(cache_key, cache_identity, cache_member)
                    if hit is not None:
                        _cached_member, metadata = hit
                        profile = _profile_from_scan_cache(metadata, str(member))
                        cache_hit = True
                if not cache_hit:
                    profile = parse_chart_member(container, variant)
            else:
                cache_identity = _copy_snapshot(path)
                cache_key = _normalize_location(path)
                cache_member = _default_variant_name(container, path)
                if scan_cache is not None and use_scan_cache:
                    hit = scan_cache.lookup(cache_key, cache_identity, cache_member)
                    if hit is not None:
                        _cached_member, metadata = hit
                        profile = _profile_from_scan_cache(metadata, str(path))
                        variant = cache_member
                        cache_hit = True
                if not cache_hit:
                    profile = parse_ard(str(path))
            _check_scan_cancelled(cancel_event)
            parse_error = profile.error
        except ScanCancelled:
            raise
        except Exception as exc:  # 解析器自身出错也要留下痕迹，不能静默
            _check_scan_cancelled(cancel_event)
            if scan_cache is not None and cache_key:
                scan_cache.invalidate(cache_key)
            profile = ARDProfile(path=str(path))
            parse_error = f"解析谱面时发生异常：{exc.__class__.__name__}"
            profile.error = parse_error
            parse_issue_retryable = not isinstance(exc, ValueError)
            parse_issue_reason = (
                f"解析谱面时发生异常：{exc}"
                if parse_issue_retryable
                else f"谱面路径或变体未通过安全校验：{exc}"
            )
        if (
            scan_cache is not None
            and cache_key
            and not cache_hit
            and parse_error
        ):
            scan_cache.invalidate(cache_key)
        if parse_error == NO_CHART_CONTENT_ERROR:
            # 误导入的安装包/发布包：不入库，并清掉同一路径上以前生成的垃圾条目。
            if existing is not None:
                for existing_key, current in list(self._entries.items()):
                    if current is existing:
                        self._entries.pop(existing_key, None)
                        self._index_remove_entry(existing_key, existing)
                        self._finish_location_index_update()
                        break
            result.skipped_count += 1
            result.add_issue(
                path, "无谱面跳过", parse_error or "没有找到可扫描的谱面内容",
                retryable=False,
            )
            return
        if parse_error and any(
            marker in parse_error
            for marker in ("符号链接", "重解析", "不安全", "变体", "越界", "特殊文件", "重名")
        ):
            parse_issue_retryable = False
        if variant_differs and parse_error:
            parse_issue_retryable = False
            parse_issue_reason = (
                f"已保存的变体「{variant}」与目录主谱面不同，无法单独重试；"
                f"请重新导入整个目录：{parse_issue_reason or parse_error}"
            )
        if not variant and not archive_source:
            variant = _default_variant_name(container, path)
        if (
            scan_cache is not None
            and cache_key
            and cache_identity is not None
            and not parse_error
            and not cache_hit
        ):
            metadata = _scan_cache_metadata(profile)
            if metadata is None or not cache_member:
                scan_cache.invalidate(cache_key)
            else:
                scan_cache.store(
                    cache_key,
                    cache_identity,
                    cache_member,
                    metadata,
                    default=cache_default,
                )
        _check_scan_cancelled(cancel_event)
        try:
            relative = folder.relative_to(root).parts
        except ValueError:
            relative = ()
        category, band, collection = category_for_path(list(relative))
        # 已绑定的 TUF 编号优先：后续扫描不能因为文件名/文件夹名而改绑。
        tuf_id = _tuf_id(existing) if existing else None
        if tuf_id is None:
            tuf_id = _detect_tuf_id(path, folder, root)
        difficulty = band or (
            category if category in ("Unranked", "Censored", "Impossible") else ""
        )
        level, missing = self._level_from_profile(
            profile, path, folder, tuf_id, variant, difficulty
        )
        if existing is not None and is_tuf_bound(existing):
            # 已绑定的条目以 TUF 数据补齐字段，本地谱面没写不算缺失。
            missing = []
        previous_count = len(self._entries)
        extra: dict[str, Any] = {
            "source": "scan",
            "category": category,
            "band": band,
            "collection": collection,
            "folder": str(folder),
            "game_difficulty": getattr(profile, "difficulty", "") or "",
            "parse_error": parse_error or "",
            "speed_bpms": [] if parse_error else list(profile.speed_bpms),
            "variant": variant,
            "meta_missing": missing,
        }
        if not parse_error:
            extra["auto_tile_count"] = int(profile.auto_tile_count or 0)
            extra["playable_hits"] = int(profile.playable_hits)
        _check_scan_cancelled(cancel_event)
        entry = self.upsert(level, path, extra)
        _check_scan_cancelled(cancel_event)
        if parse_error:
            result.failed_count += 1
            result.add_issue(
                path,
                "谱面解析失败",
                parse_issue_reason or parse_error,
                retryable=parse_issue_retryable,
            )
        result[entry["key"]] = entry
        if cache_hit:
            result.cached_count += 1
        if len(self._entries) == previous_count:
            result.updated_count += 1
        else:
            result.created_count += 1

    def prune_missing(self) -> list[str]:
        removed: list[str] = []
        for key, entry in list(self._entries.items()):
            folder = entry.get("folder")
            if folder and not Path(folder).is_dir():
                del self._entries[key]
                self._index_remove_entry(key, entry)
                removed.append(key)
                continue
            if entry.get("path") and not Path(entry["path"]).is_file():
                del self._entries[key]
                self._index_remove_entry(key, entry)
                removed.append(key)
        self._finish_location_index_update()
        return removed


class ScanResult(dict):
    """扫描结果：沿用 key -> entry 的字典契约，另带新增/更新计数。"""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.created_count = 0
        self.updated_count = 0
        self.failed_count = 0
        self.cached_count = 0
        # 没有 .adofai 内容的压缩包/目录，扫描时跳过（并清理旧条目）。
        self.skipped_count = 0
        self.scan_errors: list[str] = []
        self.extracted_count = 0
        self.extract_errors: list[str] = []
        self.issues: list[dict[str, Any]] = []

    def add_issue(
        self,
        path: Path | str,
        kind: str,
        reason: Any,
        *,
        retryable: bool = False,
    ) -> None:
        self.issues.append(
            {
                "path": os.path.abspath(os.fsdecode(os.fspath(path))),
                "kind": str(kind),
                "reason": str(reason),
                "retryable": bool(retryable),
            }
        )


def _pick_main_chart(files: list[Path]) -> Path:
    return min(files, key=lambda item: (_chart_rank(item), -_safe_size(item)))


class ScanCancelled(Exception):
    """A cooperative scan cancellation; callers must not commit partial state."""


def _check_scan_cancelled(cancel_event=None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise ScanCancelled("谱面扫描已取消")


class _UnconfirmedCopy(ValueError):
    pass


class _CopyReadBudget:
    def __init__(self, remaining: int) -> None:
        self.remaining = remaining


def _copy_path_key(name: str) -> str:
    parts = name.replace("\\", "/").split("/")
    reserved = {"con", "prn", "aux", "nul", "conin$", "conout$"}
    reserved.update(f"{prefix}{number}" for prefix in ("com", "lpt") for number in "123456789¹²³")
    for part in parts:
        if (
            not part
            or part in (".", "..")
            or part.endswith((" ", "."))
            or part.split(".")[0].rstrip(" ").casefold() in reserved
            or any(character in '<>:"|?*' or ord(character) < 32 for character in part)
        ):
            raise _UnconfirmedCopy("压缩包路径无法唯一映射")
    return "/".join(parts).casefold()


def _copy_snapshot(path: Path, directory: bool = False) -> tuple[int, ...]:
    info = path.lstat()
    expected_type = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected_type(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise _UnconfirmedCopy("无法确认普通文件或目录")
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _copy_check_ancestors(path: Path) -> None:
    # 从盘根向内检查，不能先经祖先联接取得其内部节点的元数据。
    for parent in reversed(path.parents):
        _copy_snapshot(parent, directory=True)


def _copy_archive_manifest(
    package: zipfile.ZipFile,
    cancel_event: threading.Event | None = None,
) -> dict[str, zipfile.ZipInfo]:
    _check_scan_cancelled(cancel_event)
    manifest: dict[str, zipfile.ZipInfo] = {}
    seen: set[str] = set()
    file_count = 0
    total_size = 0
    members = package.infolist()
    if len(members) > _COPY_MAX_FILES:
        raise _UnconfirmedCopy("压缩包成员过多")
    for member in members:
        _check_scan_cancelled(cancel_event)
        key = _copy_path_key(member.filename[:-1] if member.is_dir() else member.filename)
        member_type = stat.S_IFMT(member.external_attr >> 16)
        if (
            key in seen
            or member.orig_filename != member.filename
            or member.external_attr & 0x400
            or member_type not in (0, stat.S_IFREG, stat.S_IFDIR)
        ):
            raise _UnconfirmedCopy("压缩包成员重复或类型不明")
        seen.add(key)
        if member.is_dir():
            if member_type == stat.S_IFREG:
                raise _UnconfirmedCopy("目录类型不一致")
            continue
        if member_type == stat.S_IFDIR or member.external_attr & 0x10:
            raise _UnconfirmedCopy("文件类型不一致")
        file_count += 1
        total_size += member.file_size
        if member.file_size < 0 or file_count > _COPY_MAX_FILES or total_size > _COPY_MAX_BYTES:
            raise _UnconfirmedCopy("压缩包超出比对限制")
        if "__macosx" not in key.split("/"):
            manifest[key] = member
    _check_scan_cancelled(cancel_event)
    if not any(key.endswith(".adofai") for key in manifest):
        raise _UnconfirmedCopy("没有可确认的谱面成员")
    return manifest


def _copy_directory_manifest(
    folder: Path,
    cancel_event: threading.Event | None = None,
) -> tuple[dict[str, tuple[Path, int]], dict[Path, tuple[bool, tuple[int, ...]]]]:
    _check_scan_cancelled(cancel_event)
    manifest: dict[str, tuple[Path, int]] = {}
    snapshots: dict[Path, tuple[bool, tuple[int, ...]]] = {}
    seen: set[str] = set()
    pending = [folder]
    snapshots[folder] = (True, _copy_snapshot(folder, directory=True))
    total_size = 0
    entry_count = 0
    while pending:
        _check_scan_cancelled(cancel_event)
        current = pending.pop()
        with os.scandir(current) as children:
            for child in children:
                _check_scan_cancelled(cancel_event)
                entry_count += 1
                if entry_count > _COPY_MAX_FILES:
                    raise _UnconfirmedCopy("目录成员过多")
                path = Path(child.path)
                key = _copy_path_key(path.relative_to(folder).as_posix())
                if key in seen:
                    raise _UnconfirmedCopy("目录路径冲突")
                seen.add(key)
                directory = child.is_dir(follow_symlinks=False)
                snapshot = _copy_snapshot(path, directory=directory)
                snapshots[path] = (directory, snapshot)
                if directory:
                    pending.append(path)
                elif (
                    "__macosx" not in key.split("/")
                    and not is_archive_source(path)
                ):
                    total_size += snapshot[2]
                    if total_size > _COPY_MAX_BYTES:
                        raise _UnconfirmedCopy("目录超出比对限制")
                    manifest[key] = (path, snapshot[2])
    _check_scan_cancelled(cancel_event)
    return manifest, snapshots


def _copy_archive_views(
    manifest: dict[str, zipfile.ZipInfo],
    cancel_event: threading.Event | None = None,
) -> Iterator[dict[str, zipfile.ZipInfo]]:
    _check_scan_cancelled(cancel_event)
    yield manifest
    current = manifest
    while current:
        _check_scan_cancelled(cancel_event)
        first_parts = {key.split("/", 1)[0] for key in current}
        if len(first_parts) != 1 or any("/" not in key for key in current):
            return
        current = {key.split("/", 1)[1]: member for key, member in current.items()}
        yield current


def _copy_stream_digest(
    stream: Any,
    expected_size: int,
    budget: _CopyReadBudget,
    cancel_event: threading.Event | None = None,
) -> bytes:
    digest = hashlib.sha256()
    size = 0
    while True:
        _check_scan_cancelled(cancel_event)
        if budget.remaining <= 0:
            raise _UnconfirmedCopy("本轮比对读取预算已用完")
        payload = stream.read(min(_COPY_CHUNK_SIZE, budget.remaining, expected_size - size + 1))
        _check_scan_cancelled(cancel_event)
        if not payload:
            break
        budget.remaining -= len(payload)
        size += len(payload)
        if size > expected_size:
            raise _UnconfirmedCopy("文件大小发生变化")
        digest.update(payload)
    if size != expected_size:
        raise _UnconfirmedCopy("文件大小不符")
    return digest.digest()


def _archive_has_extracted_copy(
    archive: Path,
    chart_folders: set[Path],
    budget: _CopyReadBudget | None = None,
    *, cancel_event: threading.Event | None = None,
) -> bool:
    """只在成员和资源内容均可确认为同一解压副本时跳过压缩包。"""
    _check_scan_cancelled(cancel_event)
    cancel_kwargs = {"cancel_event": cancel_event} if cancel_event is not None else {}
    budget = budget if budget is not None else _CopyReadBudget(_COPY_SCAN_BYTES)
    if budget.remaining <= 0:
        return False
    extracted = archive.with_name(archive.stem)
    candidates = []
    if any(folder == extracted or extracted in folder.parents for folder in chart_folders):
        candidates.append(extracted)
    if archive.parent in chart_folders and archive.parent not in candidates:
        candidates.append(archive.parent)
    for folder in sorted(chart_folders):
        try:
            relative = folder.relative_to(archive.parent)
        except ValueError:
            continue
        if relative.parts:
            candidate = archive.parent / relative.parts[0]
            if candidate not in candidates:
                candidates.append(candidate)
    if not candidates:
        return False
    try:
        _copy_check_ancestors(archive)
        archive_snapshot = _copy_snapshot(archive)
        with open_chart_package(archive, cancel_event) as (package, _members):
            manifest = _copy_archive_manifest(package, **cancel_kwargs)
            for folder in candidates:
                _check_scan_cancelled(cancel_event)
                try:
                    _copy_check_ancestors(folder)
                    local, snapshots = _copy_directory_manifest(folder, **cancel_kwargs)
                    for view in _copy_archive_views(manifest, **cancel_kwargs):
                        _check_scan_cancelled(cancel_event)
                        if view.keys() != local.keys():
                            continue
                        if any(member.file_size != local[key][1] for key, member in view.items()):
                            continue
                        if 2 * sum(member.file_size for member in view.values()) >= budget.remaining:
                            return False
                        matched = True
                        for key, member in sorted(view.items()):
                            _check_scan_cancelled(cancel_event)
                            with package.open(member) as source:
                                source_digest = _copy_stream_digest(source, member.file_size, budget, **cancel_kwargs)
                            with local[key][0].open("rb") as target:
                                target_digest = _copy_stream_digest(target, member.file_size, budget, **cancel_kwargs)
                            if source_digest != target_digest:
                                matched = False
                                break
                        if matched:
                            _copy_check_ancestors(archive)
                            _copy_check_ancestors(folder)
                            if _copy_snapshot(archive) != archive_snapshot:
                                return False
                            # 目录元数据不能可靠证明期间没有新增/删除子项。
                            # 末尾重新枚举，避免漏掉比较开始后出现的同级资源。
                            current_local, _ = _copy_directory_manifest(folder, **cancel_kwargs)
                            if current_local != local:
                                return False
                            for path, (directory, snapshot) in snapshots.items():
                                _check_scan_cancelled(cancel_event)
                                if _copy_snapshot(path, directory) != snapshot:
                                    return False
                            _check_scan_cancelled(cancel_event)
                            return True
                except ScanCancelled:
                    raise
                except Exception:
                    _check_scan_cancelled(cancel_event)
                    continue
    except ScanCancelled:
        raise
    except Exception:
        _check_scan_cancelled(cancel_event)
        return False
    _check_scan_cancelled(cancel_event)
    return False


def _chart_rank(path: Path) -> int:
    stem = path.stem
    if BACKUP_RE.match(stem):
        return 3
    lowered = stem.lower()
    if lowered.startswith("level") or lowered.startswith("main"):
        return 0
    if AUXILIARY_RE.match(stem):
        return 2
    return 1


def _safe_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _float_or_none(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _scan_cache_metadata(profile: ARDProfile) -> dict[str, Any] | None:
    if profile.error:
        return None
    difficulty = profile.difficulty
    if isinstance(difficulty, float):
        if not math.isfinite(difficulty):
            return None
    elif isinstance(difficulty, int) and not isinstance(difficulty, bool):
        try:
            if not math.isfinite(float(difficulty)):
                return None
        except (OverflowError, ValueError):
            return None
    elif difficulty is not None and not isinstance(difficulty, (str, bool)):
        return None
    speeds: list[float] = []
    for value in profile.speed_bpms:
        if isinstance(value, bool):
            return None
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(number):
            return None
        speeds.append(number)
    return {
        "song": str(profile.song or ""),
        "artist": str(profile.artist or ""),
        "author": str(profile.author or ""),
        "difficulty": difficulty,
        "bpm": _float_or_none(profile.bpm),
        "duration_ms": _float_or_none(profile.song_duration_ms),
        "tile_count": max(int(profile.tile_count or 0), 0),
        "midspin_count": max(int(profile.midspin_count or 0), 0),
        "auto_tile_count": max(int(profile.auto_tile_count or 0), 0),
        "speed_bpms": speeds,
    }


def _profile_from_scan_cache(metadata: dict[str, Any], profile_path: str) -> ARDProfile:
    profile = ARDProfile(path=profile_path)
    profile.song = metadata["song"]
    profile.artist = metadata["artist"]
    profile.author = metadata["author"]
    profile.difficulty = metadata["difficulty"]
    profile.bpm = metadata["bpm"]
    profile.song_duration_ms = metadata["duration_ms"]
    profile.tile_count = int(metadata["tile_count"])
    profile.midspin_count = int(metadata["midspin_count"])
    profile.auto_tile_count = int(metadata["auto_tile_count"])
    profile.speed_bpms = [float(value) for value in metadata["speed_bpms"]]
    profile.error = ""
    return profile


def _schema_version(raw: dict[str, Any]) -> int:
    """旧库文件没有 schema_version，按 1 处理。"""
    try:
        version = int(raw.get("schema_version") or 1)
    except (TypeError, ValueError):
        return 1
    return version if version > 0 else 1


def _needs_parse_repair(entry: dict[str, Any]) -> bool:
    """v2 → v3 迁移只挑「可能解析失败」的条目重解析，避免整库重扫。

    旧版本解析失败时不写 parse_error，而是把曲名回退成文件夹名、物量留空，
    所以物量缺失也要算作需要修复（解析成功的空谱面重扫一次无害）。
    """
    if str(entry.get("parse_error") or "").strip():
        return True
    if not str(entry.get("song") or "").strip():
        return True
    try:
        tilecount = int(entry.get("tilecount") or 0)
    except (TypeError, ValueError):
        return True
    return tilecount <= 0


def _apply_profile(entry: dict[str, Any], profile: ARDProfile) -> None:
    """用重解析结果刷新条目的中旋、物量和基础元数据；解析不出的字段保持原值。"""
    entry["parse_error"] = profile.error or ""
    entry["speed_bpms"] = list(profile.speed_bpms)
    entry["midspin_count"] = int(profile.midspin_count or 0)
    entry["auto_tile_count"] = int(profile.auto_tile_count or 0)
    entry["playable_hits"] = int(profile.playable_hits)
    if profile.tile_count:
        entry["tilecount"] = int(profile.tile_count)
    for field, value in (
        ("song", profile.song),
        ("artist", profile.artist),
        ("charter", profile.author),
        ("game_difficulty", profile.difficulty),
    ):
        text = str(value or "").strip()
        if text:
            entry[field] = text
    bpm = _float_or_none(profile.bpm)
    if bpm:
        entry["bpm"] = bpm
    duration = _float_or_none(profile.song_duration_ms)
    if duration:
        entry["duration_ms"] = duration


def _apply_name_fallbacks(
    entry: dict[str, Any],
    path: Path,
    folder: Path | None,
    member: str = "",
) -> None:
    """曲名/曲师为空时用文件名、文件夹名兜底（不会覆盖已有值）。"""
    if not str(entry.get("song") or "").strip():
        song, _artist = _fallback_meta(path, folder, member)
        if song:
            entry["song"] = song
    if not str(entry.get("artist") or "").strip():
        _song, artist = _fallback_meta(path, folder, member)
        if artist:
            entry["artist"] = artist
