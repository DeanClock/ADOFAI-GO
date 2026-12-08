from __future__ import annotations

import json
import os
import logging
import uuid
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import records_path

logger = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def preserve_recovery_bytes(path: Path, original: bytes) -> Path:
    """先持久保存原始字节；备份或原文件核对失败时禁止后续覆盖。"""
    if path.read_bytes() != original:
        raise OSError("恢复源文件已变化，请重新加载后重试")
    backup = path.with_name(path.name + ".recovery-" + uuid.uuid4().hex + ".bak")
    with backup.open("xb") as stream:
        stream.write(original)
        stream.flush()
        os.fsync(stream.fileno())
    if backup.read_bytes() != original or path.read_bytes() != original:
        raise OSError("恢复备份未通过核对，未覆盖原文件")
    return backup


class HistoryDB:
    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path else records_path()
        self._records: list[dict[str, Any]] = []
        self.recovery_error = ""
        self.recovery_backup_path = ""
        self._recovery_bytes: bytes | None = None
        self.load()

    def load(self) -> list[dict[str, Any]]:
        self._records = []
        self.recovery_error = ""
        self.recovery_backup_path = ""
        self._recovery_bytes = None
        try:
            original = self.path.read_bytes()
        except FileNotFoundError:
            return self._records
        except OSError as exc:
            self.recovery_error = f"历史文件读取失败，已保护原文件：{exc}"
            return self._records
        try:
            raw = json.loads(original.decode("utf-8"))
            if isinstance(raw, dict):
                if "records" in raw:
                    raw = raw["records"]
                elif "items" in raw:
                    raw = raw["items"]
                else:
                    raise ValueError("缺少历史记录字段")
            if isinstance(raw, dict):
                raw = [raw]
            if not isinstance(raw, list):
                raise ValueError("历史记录应为对象列表")
            invalid_rows = any(not isinstance(item, dict) for item in raw)
            raw = [item for item in raw if isinstance(item, dict)]
            invalid_times = any(
                not isinstance(item[key], str) for item in raw
                for key in ("created_at", "updated_at") if key in item
            )
            if invalid_rows or invalid_times:
                self._recovery_bytes = original
                self.recovery_error = "历史文件含异常记录或时间字段，新写入前将保全原文"
        except (ValueError, UnicodeError) as exc:
            self._recovery_bytes = original
            self.recovery_error = f"历史文件损坏，新写入前将保全原文：{exc}"
            return self._records
        if isinstance(raw, list):
            for item in raw:
                if isinstance(item, dict):
                    self._records.append(self._normalize(item))
        return self._records

    def _normalize(self, item: dict[str, Any]) -> dict[str, Any]:
        record = deepcopy(item)
        record.setdefault("id", uuid.uuid4().hex[:12])
        record.setdefault("created_at", record.get("updated_at") or _now())
        record.setdefault("updated_at", record.get("created_at"))
        for key in ("created_at", "updated_at"):
            if not isinstance(record[key], str):
                record[key] = ""
        record.setdefault("status", "draft")
        return record

    def save(self) -> None:
        if self.recovery_error:
            if self._recovery_bytes is None:
                raise OSError(self.recovery_error)
            backup = preserve_recovery_bytes(self.path, self._recovery_bytes)
            self.recovery_backup_path = str(backup)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + "." + uuid.uuid4().hex + ".tmp")
        payload = {"version": 2, "records": self._records}
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.path)
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                logger.warning("历史临时文件清理失败，保留待检查：%s", tmp, exc_info=True)
        self.recovery_error = ""
        self._recovery_bytes = None

    def _commit(self, records: list[dict[str, Any]]) -> None:
        previous = self._records
        self._records = records
        try:
            self.save()
        except Exception:
            self._records = previous
            raise

    def all(self) -> list[dict[str, Any]]:
        return sorted(self._records, key=lambda item: str(item.get("created_at") or ""), reverse=True)

    def get(self, record_id: str) -> dict[str, Any] | None:
        for record in self._records:
            if record.get("id") == record_id:
                return record
        return None

    def add(self, data: dict[str, Any]) -> dict[str, Any]:
        record = self._normalize(dict(data))
        record["id"] = record.get("id") or uuid.uuid4().hex[:12]
        record["created_at"] = _now()
        record["updated_at"] = record["created_at"]
        self._commit([*self._records, record])
        return record

    def update(self, record_id: str, values: dict[str, Any]) -> dict[str, Any] | None:
        record = self.get(record_id)
        if record is None:
            return None
        records = deepcopy(self._records)
        updated = records[self._records.index(record)]
        updated.update(deepcopy(values))
        updated["updated_at"] = _now()
        self._commit(records)
        return updated

    def upsert(self, data: dict[str, Any]) -> dict[str, Any]:
        record_id = data.get("id")
        if record_id and self.get(record_id):
            updated = self.update(record_id, data)
            return updated or data
        return self.add(data)

    def delete(self, record_id: str) -> bool:
        before = len(self._records)
        records = [item for item in self._records if item.get("id") != record_id]
        changed = len(records) != before
        if changed:
            self._commit(records)
        return changed

    def clear(self) -> None:
        self._commit([])
