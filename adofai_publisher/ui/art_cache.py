"""线程安全的有界内存缓存，用于谱面资源声明与缩放后的本地曲绘。"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import os
from threading import RLock
from typing import Callable, Generic, Hashable, TypeVar

_K = TypeVar("_K", bound=Hashable)
_V = TypeVar("_V")
_MISSING = object()

DEFAULT_DECLARATION_CAPACITY = 128
DEFAULT_IMAGE_CAPACITY = 24
DEFAULT_IMAGE_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class FileStamp:
    """文件身份、大小和纳秒时间，用于判断缓存是否失效。"""

    device: int
    inode: int
    size: int
    mtime_ns: int
    ctime_ns: int

    @classmethod
    def from_stat(cls, meta: os.stat_result) -> "FileStamp":
        return cls(
            int(meta.st_dev),
            int(meta.st_ino),
            int(meta.st_size),
            int(meta.st_mtime_ns),
            int(meta.st_ctime_ns),
        )


class MemoryLRU(Generic[_K, _V]):
    """按条目数及可选权重限制容量的线程安全 LRU。"""

    def __init__(
        self,
        capacity: int,
        *,
        max_weight: int | None = None,
        weigher: Callable[[_V], int] | None = None,
    ):
        if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity <= 0:
            raise ValueError("capacity 必须是正整数")
        if max_weight is not None:
            if isinstance(max_weight, bool) or not isinstance(max_weight, int) or max_weight <= 0:
                raise ValueError("max_weight 必须是正整数")
            if weigher is None:
                raise ValueError("设置 max_weight 时必须提供 weigher")
        elif weigher is not None:
            raise ValueError("只有设置 max_weight 时才能提供 weigher")
        self._capacity = capacity
        self._max_weight = max_weight
        self._weigher = weigher
        self._entries: OrderedDict[_K, tuple[_V, int]] = OrderedDict()
        self._weight = 0
        self._lock = RLock()

    @property
    def capacity(self) -> int:
        return self._capacity

    @property
    def max_weight(self) -> int | None:
        return self._max_weight

    @property
    def weight(self) -> int:
        with self._lock:
            return self._weight

    def get(self, key: _K, default=None):
        with self._lock:
            try:
                value, weight = self._entries.pop(key)
            except KeyError:
                return default
            self._entries[key] = (value, weight)
            return value

    def put(self, key: _K, value: _V) -> bool:
        weight = 0
        if self._max_weight is not None:
            weight = self._weigher(value)
            if isinstance(weight, bool) or not isinstance(weight, int) or weight < 0:
                raise ValueError("weigher 必须返回非负整数")
        with self._lock:
            if self._max_weight is not None and weight > self._max_weight:
                self._discard_locked(key)
                return False
            self._discard_locked(key)
            while self._entries and (
                len(self._entries) >= self._capacity
                or (
                    self._max_weight is not None
                    and self._weight + weight > self._max_weight
                )
            ):
                _, (_, expired_weight) = self._entries.popitem(last=False)
                self._weight -= expired_weight
            self._entries[key] = (value, weight)
            self._weight += weight
            return True

    def discard(self, key: _K) -> bool:
        with self._lock:
            return self._discard_locked(key)

    def _discard_locked(self, key: _K) -> bool:
        entry = self._entries.pop(key, _MISSING)
        if entry is _MISSING:
            return False
        self._weight -= entry[1]
        return True

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._weight = 0

    def __contains__(self, key: object) -> bool:
        with self._lock:
            return key in self._entries

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


def _image_weight(image) -> int:
    return int(image.sizeInBytes())


def _stamped_image_weight(entry) -> int:
    return _image_weight(entry[1])


class ArtCache:
    """仅驻留内存的谱面声明与缩放曲绘缓存，按文件戳校验失效。"""

    def __init__(
        self,
        declaration_capacity: int = DEFAULT_DECLARATION_CAPACITY,
        image_capacity: int = DEFAULT_IMAGE_CAPACITY,
        image_bytes: int = DEFAULT_IMAGE_BYTES,
    ):
        self._declarations = MemoryLRU(declaration_capacity)
        self._images = MemoryLRU(
            image_capacity,
            max_weight=image_bytes,
            weigher=_stamped_image_weight,
        )

    @property
    def declaration_capacity(self) -> int:
        return self._declarations.capacity

    @property
    def image_capacity(self) -> int:
        return self._images.capacity

    @property
    def image_byte_limit(self) -> int:
        return self._images.max_weight

    @property
    def declaration_count(self) -> int:
        return len(self._declarations)

    @property
    def image_count(self) -> int:
        return len(self._images)

    @property
    def image_bytes(self) -> int:
        return self._images.weight

    def get_declaration(self, key, stamp: FileStamp):
        entry = self._declarations.get(key)
        if entry is None:
            return None
        cached_stamp, declaration = entry
        if cached_stamp != stamp:
            self._declarations.discard(key)
            return None
        return declaration

    def put_declaration(self, key, stamp: FileStamp, declaration) -> bool:
        return self._declarations.put(key, (stamp, declaration))

    def discard_declaration(self, key) -> bool:
        return self._declarations.discard(key)

    def get_image(self, key, stamp: FileStamp):
        entry = self._images.get(key)
        if entry is None:
            return None
        cached_stamp, image = entry
        if cached_stamp != stamp:
            self._images.discard(key)
            return None
        return image

    def put_image(self, key, stamp: FileStamp, image) -> bool:
        return self._images.put(key, (stamp, image))

    def discard_image(self, key) -> bool:
        return self._images.discard(key)

    def clear(self) -> None:
        self._declarations.clear()
        self._images.clear()
