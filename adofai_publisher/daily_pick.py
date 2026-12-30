"""每日随机抽取与匿名计数持久化。"""

from __future__ import annotations

import hashlib
import json
import random
from datetime import date
from pathlib import Path

from PySide6.QtCore import QIODevice, QSaveFile

_WEIGHT_BASE = 0.35
_WEIGHT_CAP = 12
_ANONYMOUS_KEY_LENGTH = 64


def _anonymous_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _is_anonymous_key(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == _ANONYMOUS_KEY_LENGTH
        and all(char in "0123456789abcdef" for char in value)
    )


class DailyPick:
    """按本地日期重置、对当日高频键降权的随机抽取器。"""

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._loaded = False
        self._day = ""
        self._counts: dict[str, int] = {}
        self._last_key: str | None = None

    def pick(self, keys: list[str]) -> int:
        if not keys:
            raise ValueError("候选项不能为空。")
        self._load()
        today = date.today().isoformat()
        if self._day != today:
            self._day = today
            self._counts.clear()
            self._last_key = None
        tokens = [_anonymous_key(key) for key in keys]
        candidates = [
            index for index, token in enumerate(tokens) if token != self._last_key
        ]
        if not candidates:
            candidates = list(range(len(keys)))
        weights = [
            _WEIGHT_BASE
            ** min(self._counts.get(tokens[index], 0), _WEIGHT_CAP)
            for index in candidates
        ]
        selected = random.choices(candidates, weights=weights, k=1)[0]
        token = tokens[selected]
        self._counts[token] = self._counts.get(token, 0) + 1
        self._last_key = token
        self._save()
        return selected

    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            payload = json.loads(self._path.read_text(encoding="utf-8"))
        except Exception:
            return
        today = date.today().isoformat()
        if not isinstance(payload, dict) or payload.get("date") != today:
            return
        raw_counts = payload.get("counts")
        if isinstance(raw_counts, dict):
            self._counts = {
                key: value
                for key, value in raw_counts.items()
                if _is_anonymous_key(key)
                and isinstance(value, int)
                and not isinstance(value, bool)
                and value >= 0
            }
        self._day = today
        last_key = payload.get("last_key")
        if _is_anonymous_key(last_key):
            self._last_key = last_key

    def _save(self) -> None:
        try:
            payload = json.dumps(
                {
                    "date": self._day,
                    "counts": self._counts,
                    "last_key": self._last_key,
                },
                ensure_ascii=False,
                indent=2,
            ).encode("utf-8")
            self._path.parent.mkdir(parents=True, exist_ok=True)
            writer = QSaveFile(str(self._path))
            if not writer.open(QIODevice.OpenModeFlag.WriteOnly):
                return
            if writer.write(payload) != len(payload) or not writer.commit():
                writer.cancelWriting()
        except Exception:
            return
