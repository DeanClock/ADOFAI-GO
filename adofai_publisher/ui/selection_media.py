"""沉浸选曲只读取本地谱面目录内的资源，过期请求不更新界面。"""
from __future__ import annotations

from dataclasses import dataclass
import math
import os
from pathlib import Path
import stat
from threading import Event, local as thread_local

from PySide6.QtCore import QCoreApplication, QObject, QRunnable, QSize, QThreadPool, QTimer, Qt, Signal
from PySide6.QtGui import QImage, QImageReader

from ..archive_extract import _check_ancestors, _validate_parts, ArchiveExtractionError
from ..ard_parser import load_adofai_data
from .art_cache import ArtCache, FileStamp

_IMAGES = {".png", ".jpg", ".jpeg", ".webp"}
_AUDIO = {".wav", ".mp3", ".ogg", ".flac", ".m4a", ".opus"}
_MAX_IMAGE_BYTES = 20 * 1024 * 1024
_MAX_IMAGE_PIXELS = 32_000_000
_MAX_IMAGE_SIDE = 1280
_MEDIA_CACHE = ArtCache()
_CANCEL_STATE = thread_local()


class _MediaCancelled(Exception):
    pass


@dataclass(frozen=True, slots=True)
class _ChartDeclaration:
    audio: str | None
    images: tuple[str, ...]
    start: float
    length: float


def _check_cancelled(cancelled):
    if cancelled is not None and cancelled():
        raise _MediaCancelled


def _path_key(path):
    return os.path.normcase(str(path))


def _candidate_path(folder, name, extensions):
    if not isinstance(name, str) or not name:
        return None
    try:
        path = folder.joinpath(*_validate_parts(name, False))
    except (ValueError, ArchiveExtractionError):
        return None
    if path.suffix.lower() not in extensions:
        return None
    return path


def _checked_file_info(path):
    try:
        _check_ancestors(path)
        meta = path.stat()
        if stat.S_ISREG(meta.st_mode) and meta.st_size > 0 and meta.st_nlink == 1:
            return meta
    except (OSError, ValueError, ArchiveExtractionError):
        pass
    return None


def _file_info(folder, name, extensions):
    path = _candidate_path(folder, name, extensions)
    if path is None:
        return None
    meta = _checked_file_info(path)
    return (path, meta) if meta is not None else None


def _seconds(value, fallback):
    try:
        value = float(value)
        if math.isfinite(value) and value >= 0:
            return value
    except (ValueError, TypeError, OverflowError):
        pass
    return fallback


def _declaration(settings):
    audio = settings.get("songFilename")
    if not isinstance(audio, str) or not audio:
        audio = None
    images = []
    for name in (
        settings.get("previewImage"),
        settings.get("bgImage"),
        "cover.png",
        "cover.jpg",
    ):
        if isinstance(name, str) and name:
            images.append(name)
    start = min(86400, _seconds(settings.get("previewSongStart"), 0))
    length = min(60, _seconds(settings.get("previewSongDuration"), 15) or 15)
    return _ChartDeclaration(audio, tuple(images), start, length)


def _local_media(source, cancelled=None):
    _check_cancelled(cancelled)
    empty = QImage(), None, 0, 15
    path = Path(source)
    if not path.is_absolute() or str(path).startswith(("\\\\", "//")) or ".." in path.parts:
        return empty
    chart = _file_info(path.parent, path.name, {".adofai"})
    if chart is None:
        _MEDIA_CACHE.discard_declaration(_path_key(path))
        return empty
    chart_path, chart_meta = chart
    chart_key = _path_key(chart_path)
    chart_stamp = FileStamp.from_stat(chart_meta)
    declaration = _MEDIA_CACHE.get_declaration(chart_key, chart_stamp)
    if declaration is None:
        _check_cancelled(cancelled)
        data, _error = load_adofai_data(str(chart_path))
        _check_cancelled(cancelled)
        if not data or not isinstance(data.get("settings"), dict):
            return empty
        declaration = _declaration(data["settings"])
        current = _file_info(path.parent, path.name, {".adofai"})
        _check_cancelled(cancelled)
        if (
            current is None
            or chart_key != _path_key(current[0])
            or chart_stamp != FileStamp.from_stat(current[1])
        ):
            return empty
        _MEDIA_CACHE.put_declaration(chart_key, chart_stamp, declaration)
    _check_cancelled(cancelled)
    audio_info = _file_info(path.parent, declaration.audio, _AUDIO)
    audio = audio_info[0] if audio_info else None
    image = QImage()
    for name in declaration.images:
        _check_cancelled(cancelled)
        art = _candidate_path(path.parent, name, _IMAGES)
        if art is None:
            continue
        art_key = (_path_key(art), _MAX_IMAGE_SIDE)
        art_meta = _checked_file_info(art)
        if art_meta is None:
            _MEDIA_CACHE.discard_image(art_key)
            continue
        art_stamp = FileStamp.from_stat(art_meta)
        if art_meta.st_size > _MAX_IMAGE_BYTES:
            _MEDIA_CACHE.discard_image(art_key)
            continue
        cached = _MEDIA_CACHE.get_image(art_key, art_stamp)
        if cached is not None:
            image = cached
            break
        _check_cancelled(cancelled)
        reader = QImageReader(str(art))
        reader.setAutoDetectImageFormat(False)
        reader.setFormat(art.suffix[1:].lower().replace("jpg", "jpeg").encode("ascii"))
        _check_cancelled(cancelled)
        size = reader.size()
        _check_cancelled(cancelled)
        if not size.isValid() or size.isEmpty() or size.width() * size.height() > _MAX_IMAGE_PIXELS:
            continue
        if max(size.width(), size.height()) > _MAX_IMAGE_SIDE:
            reader.setScaledSize(
                size.scaled(QSize(_MAX_IMAGE_SIDE, _MAX_IMAGE_SIDE), Qt.KeepAspectRatio)
            )
        _check_cancelled(cancelled)
        decoded = reader.read()
        _check_cancelled(cancelled)
        if decoded.isNull():
            continue
        current = _file_info(path.parent, name, _IMAGES)
        _check_cancelled(cancelled)
        if (
            current is None
            or _path_key(current[0]) != _path_key(art)
            or art_stamp != FileStamp.from_stat(current[1])
        ):
            continue
        _MEDIA_CACHE.put_image(art_key, art_stamp, decoded)
        image = decoded
        break
    _check_cancelled(cancelled)
    return image, audio, declaration.start, declaration.length


def local_media(source):
    """返回缩放后的本地图片、可试听路径、起点和时长（秒）。"""
    return _local_media(source, getattr(_CANCEL_STATE, "cancelled", None))


class _Result(QObject):
    ready = Signal(int, object)


class _ReadMedia(QRunnable):
    def __init__(self, result, generation, source, cancelled=None):
        super().__init__()
        self.result = result
        self.generation = generation
        self.source = source
        self.cancelled = cancelled or Event()

    def run(self):
        if self.cancelled.is_set():
            return
        _CANCEL_STATE.cancelled = self.cancelled.is_set
        try:
            try:
                media = local_media(self.source)
            except _MediaCancelled:
                return
            except (ValueError, OSError, RuntimeError, RecursionError, ArchiveExtractionError):
                media = QImage(), None, 0, 15
        finally:
            _CANCEL_STATE.cancelled = None
        if not self.cancelled.is_set():
            self.result.ready.emit(self.generation, media)


class SelectionMedia(QObject):
    loaded = Signal(object)

    def __init__(self, parent):
        super().__init__(parent)
        self.generation = 0
        self.result = _Result()
        self.result.ready.connect(self._accept)
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)
        self._cancelled = Event()
        QCoreApplication.instance().aboutToQuit.connect(self.shutdown)
        self.delay = QTimer(self)
        self.delay.setSingleShot(True)
        self.delay.timeout.connect(self._read)

    def cancel(self):
        self.delay.stop()
        self._cancelled.set()
        self._cancelled = Event()
        self.pool.clear()
        self.generation += 1

    def shutdown(self):
        self.cancel()
        self.pool.waitForDone()

    def request(self, source):
        self.cancel()
        self.source = source
        if source:
            self.delay.start(120)

    def _read(self):
        self.pool.start(_ReadMedia(self.result, self.generation, self.source, self._cancelled))

    def _accept(self, generation, media):
        if self.generation == generation:
            self.loaded.emit(media)
