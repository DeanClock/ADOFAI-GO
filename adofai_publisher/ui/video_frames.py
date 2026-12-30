"""使用 Qt 自带解码器从一个本地文件取静帧，无音频输出。"""
from __future__ import annotations

from pathlib import Path
from PySide6.QtCore import QFile, QIODevice, QObject, QTimer, QUrl, Signal, Qt
from PySide6.QtGui import QImage

from ..archive_extract import _check_ancestors, ArchiveExtractionError

VIDEO_TYPES = {".mp4", ".flv", ".mov", ".mkv", ".avi", ".wmv", ".webm", ".m4v"}


def local_video(source):
    path = Path(source)
    if (not path.is_absolute() or str(path).startswith(("//", "\\\\")) or ".." in path.parts
            or path.suffix.lower() not in VIDEO_TYPES):
        return None
    try:
        _check_ancestors(path)
        if path.is_file() and path.stat().st_size:
            return path
    except (OSError, ValueError, ArchiveExtractionError):
        pass
    return None


def sample_points(duration):
    """避开片头片尾，短片不反复跳到同一帧。"""
    count = min(12, max(1, duration // 400))
    return [round((i + .5) * duration / count) for i in range(count)]


def fingerprint(image):
    """用小图的 RGB 均值识别明显黑屏和近似重复画面。"""
    if image.isNull():
        return None
    tiny = image.scaled(16, 9, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    rgb = tiny.convertToFormat(QImage.Format_RGB888)
    data = bytes(rgb.constBits())
    if sum(data) < 9 * len(data) and sum(v > 40 for v in data) < len(data) // 20:
        return None
    return data


def distinct(signature, previous):
    return signature is not None and all(
        sum(abs(a-b) for a, b in zip(signature, old)) > len(signature)*7 for old in previous
    )


class FrameReader(QObject):
    ready = Signal(int)
    frame = Signal(int, QImage)
    skipped = Signal()
    failed = Signal(str)

    def __init__(self, parent):
        super().__init__(parent)
        self.player = self.sink = None
        self.file = QFile(self)
        self.duration = 0
        self.target = None
        self.closed = False
        self.timeout = QTimer(self)
        self.timeout.setSingleShot(True)
        self.timeout.timeout.connect(self._timeout)

    def open(self, source):
        path = local_video(source)
        if not path:
            self._fail("请先选择可读取的本地视频文件。")
            return
        try:
            from PySide6.QtMultimedia import QMediaPlayer, QVideoSink
        except (ImportError, OSError):
            self._fail("当前环境缺少视频解码组件，仍可手动选择封面。")
            return
        self.file.setFileName(str(path))
        if not self.file.open(QIODevice.ReadOnly):
            self._fail("无法打开视频，请检查文件权限。")
            return
        self.player = QMediaPlayer(self)
        self.sink = QVideoSink(self)
        self.player.setVideoSink(self.sink)
        self.sink.videoFrameChanged.connect(self._frame)
        self.player.mediaStatusChanged.connect(self._status)
        self.player.errorOccurred.connect(self._error)
        self.timeout.start(10000)
        self.player.setSourceDevice(self.file, QUrl.fromLocalFile(str(path)))

    def _status(self, status):
        if self.closed or self.duration:
            return
        if status == self.player.MediaStatus.LoadedMedia:
            self.duration = self.player.duration()
            if self.duration <= 0 or not self.player.hasVideo() or not self.player.isSeekable():
                self._fail("视频没有可定位的画面，请检查格式或更换视频。")
                return
            self.timeout.stop()
            self.player.setActiveAudioTrack(-1)
            self.ready.emit(self.duration)

    def _error(self, *_):
        self._fail("无法解码视频，请检查文件是否完整或更换格式。")

    def _fail(self, message):
        if not self.closed:
            self.stop()
            self.failed.emit(message)

    def cancel_seek(self):
        self.timeout.stop()
        self.target = None
        if self.player and not self.closed:
            self.player.pause()

    def stop(self):
        self.closed = True
        self.timeout.stop()
        self.target = None
        if self.player:
            self.player.stop()
            self.player.setVideoSink(None)
            self.player.setSource(QUrl())
        self.file.close()

    def seek(self, position):
        if self.closed or not self.duration:
            return
        self.target = min(max(0, position), max(0, self.duration-1))
        self.timeout.start(2400)
        self.player.setPosition(self.target)
        self.player.play()

    def _timeout(self):
        if not self.duration:
            self._fail("打开视频超时，可重新选择视频后再试。")
        elif self.target is not None:
            self.target = None
            self.player.pause()
            self.skipped.emit()

    def _frame(self, frame):
        if self.closed or self.target is None or not frame.isValid():
            return
        stamp = frame.startTime() // 1000
        if stamp < 0:
            stamp = self.player.position()
        # seek 返回的第一帧可能还属于上一次请求。
        end = frame.endTime() // 1000
        if not (stamp <= self.target < end or self.target - 100 <= stamp <= self.target + 250):
            return
        if frame.width() * frame.height() > 33554432:
            self._fail("画面尺寸过大，请使用较小的视频。")
            return
        image = frame.toImage()
        if image.isNull():
            return
        self.target = None
        self.timeout.stop()
        self.player.pause()
        if max(image.width(), image.height()) > 1920:
            image = image.scaled(1920, 1920, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.frame.emit(stamp, image.copy())
