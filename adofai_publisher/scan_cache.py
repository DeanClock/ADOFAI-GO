from __future__ import annotations

import json
import logging
import math
import os
import stat
import uuid
from copy import deepcopy
from pathlib import Path
from typing import Any


logger = logging.getLogger(__name__)

SCAN_CACHE_FORMAT_VERSION = 1
SCAN_CACHE_PARSER_VERSION = 2
MAX_SCAN_CACHE_BYTES = 32 * 1024 * 1024
_CACHE_SUFFIX = ".scan-cache.json"


def scan_cache_path(library_path: Path | str) -> Path:
    """谱面扫描缓存的默认位置，与谱面库同目录且可随时重建。"""
    path = Path(library_path)
    return path.with_name(path.name + _CACHE_SUFFIX)


def _identity_tuple(value: Any) -> tuple[int, ...] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 5:
        return None
    if any(type(item) is not int for item in value):
        return None
    if value[2] < 0:
        return None
    return tuple(value)


def _finite_number(value: Any) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(float(value))
    except (OverflowError, ValueError, TypeError):
        return False


def _clean_metadata(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    texts = ("song", "artist", "author")
    if any(not isinstance(value.get(field), str) for field in texts):
        return None
    difficulty = value.get("difficulty")
    if difficulty is not None:
        if isinstance(difficulty, bool) or isinstance(difficulty, str):
            pass
        elif isinstance(difficulty, (int, float)):
            if not _finite_number(difficulty):
                return None
        else:
            return None
    for field in ("bpm", "duration_ms"):
        number = value.get(field)
        if number is not None and (not _finite_number(number) or number <= 0):
            return None
    counts: dict[str, int] = {}
    for field in ("tile_count", "midspin_count", "auto_tile_count"):
        number = value.get(field)
        if type(number) is not int or number < 0:
            return None
        counts[field] = number
    speeds = value.get("speed_bpms")
    if not isinstance(speeds, list) or any(not _finite_number(item) for item in speeds):
        return None
    bpm = value.get("bpm")
    duration = value.get("duration_ms")
    return {
        "song": value["song"],
        "artist": value["artist"],
        "author": value["author"],
        "difficulty": difficulty,
        "bpm": None if bpm is None else float(bpm),
        "duration_ms": None if duration is None else float(duration),
        **counts,
        "speed_bpms": [float(item) for item in speeds],
    }


_INVALID_JSON = object()


def _decode_cache_json(payload: bytes) -> Any:
    try:
        return json.loads(payload.decode("utf-8"))
    except (
        UnicodeDecodeError,
        ValueError,
        RecursionError,
        OverflowError,
        MemoryError,
    ):
        return _INVALID_JSON


def _is_cache_payload(raw: Any) -> bool:
    return (
        isinstance(raw, dict)
        and type(raw.get("format_version")) is int
        and type(raw.get("parser_version")) is int
        and type(raw.get("schema_version")) is int
        and isinstance(raw.get("entries"), dict)
    )


class ScanMetadataCache:
    """只保存成功解析的精简元数据；路径和身份由当前扫描重新核对。"""

    def __init__(self, path: Path | str, *, schema_version: int) -> None:
        self.path = Path(path)
        self.schema_version = int(schema_version)
        self._entries: dict[str, dict[str, Any]] = {}
        self._dirty = False
        self._writable = False
        self._file_identity: tuple[int, ...] | None = None
        self._load()

    def _load(self) -> None:
        try:
            info = self.path.lstat()
        except FileNotFoundError:
            self._writable = True
            return
        except OSError:
            return
        if (
            stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & 0x400
            or not stat.S_ISREG(info.st_mode)
            or info.st_size > MAX_SCAN_CACHE_BYTES
        ):
            return
        file_identity = (
            info.st_dev,
            info.st_ino,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        )
        try:
            with self.path.open("rb") as handle:
                payload = handle.read(MAX_SCAN_CACHE_BYTES + 1)
        except OSError:
            return
        if len(payload) > MAX_SCAN_CACHE_BYTES:
            return
        try:
            current = self.path.lstat()
        except OSError:
            return
        if (
            current.st_dev,
            current.st_ino,
            current.st_size,
            current.st_mtime_ns,
            current.st_ctime_ns,
        ) != file_identity:
            return
        raw = _decode_cache_json(payload)
        if raw is _INVALID_JSON or not _is_cache_payload(raw):
            return
        self._writable = True
        self._file_identity = file_identity
        if (
            raw.get("format_version") != SCAN_CACHE_FORMAT_VERSION
            or raw.get("parser_version") != SCAN_CACHE_PARSER_VERSION
            or raw.get("schema_version") != self.schema_version
        ):
            return
        entries = raw.get("entries")
        if not isinstance(entries, dict):
            return
        cleaned: dict[str, dict[str, Any]] = {}
        for source_key, entry in entries.items():
            if not isinstance(source_key, str) or not source_key or len(source_key) > 4096:
                continue
            if "\x00" in source_key or not isinstance(entry, dict):
                continue
            identity = _identity_tuple(entry.get("identity"))
            members = entry.get("members")
            if identity is None or not isinstance(members, dict):
                continue
            clean_members: dict[str, dict[str, Any]] = {}
            for member, record in members.items():
                if (
                    not isinstance(member, str)
                    or not member
                    or len(member) > 4096
                    or "\x00" in member
                    or not isinstance(record, dict)
                    or type(record.get("default")) is not bool
                ):
                    continue
                metadata = _clean_metadata(record.get("metadata"))
                if metadata is None:
                    continue
                clean_members[member] = {
                    "default": record["default"],
                    "metadata": metadata,
                }
            if clean_members:
                cleaned[source_key] = {
                    "identity": list(identity),
                    "members": clean_members,
                }
        self._entries = cleaned

    def lookup(
        self,
        source_key: str,
        identity: tuple[int, ...] | list[int],
        member: str = "",
        *,
        allow_default: bool = False,
    ) -> tuple[str, dict[str, Any]] | None:
        current_identity = _identity_tuple(identity)
        entry = self._entries.get(source_key)
        if current_identity is None or entry is None:
            return None
        if tuple(entry["identity"]) != current_identity:
            return None
        members = entry["members"]
        matched = member
        record = members.get(matched) if matched else None
        if record is None and not matched and allow_default:
            for candidate_member, candidate in members.items():
                if candidate["default"]:
                    matched = candidate_member
                    record = candidate
                    break
        if record is None:
            return None
        return matched, deepcopy(record["metadata"])

    def store(
        self,
        source_key: str,
        identity: tuple[int, ...] | list[int],
        member: str,
        metadata: dict[str, Any],
        *,
        default: bool = False,
    ) -> bool:
        current_identity = _identity_tuple(identity)
        clean_metadata = _clean_metadata(metadata)
        if (
            current_identity is None
            or clean_metadata is None
            or not isinstance(source_key, str)
            or not source_key
            or not isinstance(member, str)
            or not member
        ):
            return False
        entry = self._entries.get(source_key)
        if entry is None or tuple(entry["identity"]) != current_identity:
            entry = {"identity": list(current_identity), "members": {}}
            self._entries[source_key] = entry
        members = entry["members"]
        previous = members.get(member)
        is_default = bool(default) or bool(previous and previous.get("default"))
        if is_default:
            for other_member, other_record in members.items():
                if other_member != member:
                    other_record["default"] = False
        members[member] = {
            "default": is_default,
            "metadata": clean_metadata,
        }
        self._dirty = True
        return True

    def invalidate(self, source_key: str) -> bool:
        if self._entries.pop(source_key, None) is None:
            return False
        self._dirty = True
        return True

    def save(self) -> bool:
        if not self._dirty:
            return True
        payload = {
            "format_version": SCAN_CACHE_FORMAT_VERSION,
            "parser_version": SCAN_CACHE_PARSER_VERSION,
            "schema_version": self.schema_version,
            "entries": self._entries,
        }
        try:
            serialized = json.dumps(
                payload,
                ensure_ascii=False,
                separators=(",", ":"),
                allow_nan=False,
            )
            encoded = serialized.encode("utf-8")
        except (TypeError, ValueError, OverflowError, UnicodeEncodeError) as exc:
            logger.warning("谱面扫描缓存序列化失败，已忽略：%s", exc)
            return False
        if len(encoded) > MAX_SCAN_CACHE_BYTES:
            logger.warning("谱面扫描缓存超过大小上限，本次未写入")
            return False
        if not self._can_replace_cache_path():
            self._writable = False
            logger.warning("谱面扫描缓存目标不是可识别的缓存文件，已保留原文件")
            return False
        temporary: Path | None = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_name(
                f"{self.path.name}.{uuid.uuid4().hex}.tmp"
            )
            with temporary.open("xb") as handle:
                handle.write(encoded)
            if not self._can_replace_cache_path():
                self._writable = False
                logger.warning("谱面扫描缓存目标已变化，已保留原文件")
                try:
                    temporary.unlink()
                except OSError:
                    logger.warning("谱面扫描缓存临时文件保留待检查：%s", temporary)
                return False
            os.replace(temporary, self.path)
            try:
                current = self.path.lstat()
                self._file_identity = (
                    current.st_dev,
                    current.st_ino,
                    current.st_size,
                    current.st_mtime_ns,
                    current.st_ctime_ns,
                )
            except OSError:
                self._file_identity = None
            self._dirty = False
            return True
        except OSError as exc:
            logger.warning("谱面扫描缓存写入失败，不影响本次扫描：%s", exc)
            if temporary is not None:
                try:
                    temporary.unlink()
                except OSError:
                    logger.warning("谱面扫描缓存临时文件保留待检查：%s", temporary)
            return False

    def _can_replace_cache_path(self) -> bool:
        if not self._writable:
            return False
        try:
            info = self.path.lstat()
        except FileNotFoundError:
            return True
        except OSError:
            return False
        if (
            stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & 0x400
            or not stat.S_ISREG(info.st_mode)
            or info.st_size > MAX_SCAN_CACHE_BYTES
        ):
            return False
        current = (
            info.st_dev,
            info.st_ino,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        )
        if self._file_identity is not None and current == self._file_identity:
            return True
        try:
            with self.path.open("rb") as handle:
                payload = handle.read(MAX_SCAN_CACHE_BYTES + 1)
        except OSError:
            return False
        if len(payload) > MAX_SCAN_CACHE_BYTES:
            return False
        raw = _decode_cache_json(payload)
        if raw is _INVALID_JSON or not _is_cache_payload(raw):
            return False
        self._file_identity = current
        return True
