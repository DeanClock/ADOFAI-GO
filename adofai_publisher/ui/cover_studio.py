"""视频选帧与两个独立比例的封面构图。"""
from __future__ import annotations

from pathlib import Path
import uuid

from PySide6.QtCore import Qt, QSize, QTimer, QSaveFile, QIODevice, QRect, QSignalBlocker
from PySide6.QtGui import QIcon, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QFileDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QPushButton, QSlider, QVBoxLayout, QWidget, QSizePolicy, QListView, QScrollArea,
)

from ..config import cover_sync_dir
from .video_frames import FrameReader, fingerprint, distinct, sample_points


def crop_rect(image, ratio, offset):
    """按最大整数倍裁剪，剩余空间沿可移动的轴分配。"""
    w, h = ratio
    scale = min(image.width() // w, image.height() // h)
    if scale < 1:
        return QRect()
    dx, dy = image.width() - w*scale, image.height() - h*scale
    weight = max(0, min(100, offset)) / 100
    x = round(dx * weight) if dx >= dy else dx // 2
    y = round(dy * weight) if dy > dx else dy // 2
    return QRect(x, y, w*scale, h*scale)


def save_png(image, path):
    output = QSaveFile(str(path))
    if not output.open(QIODevice.WriteOnly):
        raise OSError("无法写入所选目录。")
    if not image.save(output, "PNG"):
        output.cancelWriting()
        raise OSError("无法生成图片。")
    if not output.commit():
        raise OSError("保存失败，请检查目录权限和可用空间。")


def time_text(ms):
    return f"{ms//60000:02d}:{ms//1000%60:02d}.{ms%1000:03d}"


class CropView(QWidget):
    def __init__(self, ratio, label):
        super().__init__()
        self.ratio = ratio
        self.image = QImage()
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        self.caption = QLabel(label)
        self.caption.setObjectName("CardTitle")
        box.addWidget(self.caption)
        self.canvas = QLabel("等待取帧")
        self.canvas.setAlignment(Qt.AlignCenter)
        self.canvas.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        self.canvas.setMinimumHeight(106)
        box.addWidget(self.canvas, 1)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, 100)
        self.slider.setValue(50)
        self.slider.setAccessibleName(label + "裁剪位置")
        self.slider.setEnabled(False)
        self.slider.valueChanged.connect(self.render_crop)
        box.addWidget(self.slider)

    def set_frame(self, image):
        self.image = image
        rect = crop_rect(image, self.ratio, 50)
        dx, dy = image.width() - rect.width(), image.height() - rect.height()
        self.slider.setEnabled(max(dx, dy) > 0)
        self.slider.setToolTip("左右调整" if dx >= dy else "上下调整")
        self.render_crop()

    def cropped(self):
        rect = crop_rect(self.image, self.ratio, self.slider.value())
        return self.image.copy(rect) if rect.isValid() else QImage()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.render_crop()

    def render_crop(self):
        if self.image.isNull() or self.canvas.size().isEmpty():
            return
        rect = crop_rect(self.image, self.ratio, self.slider.value())
        if not rect.isValid():
            return
        size = rect.size().scaled(self.canvas.size(), Qt.KeepAspectRatio)
        pixmap = QPixmap(size)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        painter.drawImage(pixmap.rect(), self.image, rect)
        painter.end()
        self.canvas.setPixmap(pixmap)


class CoverStudio(QDialog):
    def __init__(self, source, parent=None):
        super().__init__(parent)
        self.setWindowTitle("智能封面")
        self.resize(900, 650)
        self.paths = None
        self.frames = []
        self.signatures = []
        self.queue = []
        self.current = QImage()
        self.manual = False
        self.reader = FrameReader(self)
        self.reader.ready.connect(self._start)
        self.reader.frame.connect(self._received)
        self.reader.skipped.connect(self._skipped)
        self.reader.failed.connect(self._error)
        self.seek_timer = QTimer(self)
        self.seek_timer.setSingleShot(True)
        self.seek_timer.timeout.connect(lambda: self.reader.seek(self.timeline.value()))
        self.finished.connect(self._stop)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 14, 18, 14)
        outer.setSpacing(10)
        self.status = QLabel("正在读取视频…")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.PlainText)
        outer.addWidget(self.status)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        content = QWidget()
        scroll.setWidget(content)
        outer.addWidget(scroll, 1)
        body = QVBoxLayout(content)
        body.setContentsMargins(0, 0, 0, 0)
        self.candidates = QListWidget()
        self.candidates.setAccessibleName("候选画面")
        self.candidates.setViewMode(QListView.IconMode)
        self.candidates.setMovement(QListView.Static)
        self.candidates.setWrapping(False)
        self.candidates.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.candidates.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.candidates.setIconSize(QSize(130, 73))
        self.candidates.setSpacing(4)
        self.candidates.setFixedHeight(123 + self.fontMetrics().height())
        self.candidates.currentRowChanged.connect(self._pick)
        body.addWidget(self.candidates)
        line = QHBoxLayout()
        self.clock = QLabel("00:00.000")
        self.timeline = QSlider(Qt.Horizontal)
        self.timeline.setAccessibleName("视频时间轴")
        self.timeline.setEnabled(False)
        self.timeline.valueChanged.connect(self._manual)
        line.addWidget(self.timeline, 1)
        line.addWidget(self.clock)
        body.addLayout(line)
        views = QHBoxLayout()
        self.primary = CropView((16, 9), "16:9 主图")
        self.alternate = CropView((4, 3), "4:3 副图")
        views.addWidget(self.primary, 4)
        views.addWidget(self.alternate, 3)
        body.addLayout(views, 1)
        hint = QLabel("拖动时间轴手动选帧。下方滑块可分别移动裁剪区域，画面已贴合时无需调整。")
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        body.addWidget(hint)
        actions = QHBoxLayout()
        self.save_button = QPushButton("另存当前帧")
        self.save_button.clicked.connect(self._save)
        self.apply_button = QPushButton("应用双封面")
        self.apply_button.setObjectName("PrimaryButton")
        self.apply_button.clicked.connect(self._apply)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        actions.addWidget(self.save_button)
        actions.addStretch()
        actions.addWidget(cancel)
        actions.addWidget(self.apply_button)
        outer.addLayout(actions)
        self._available(False)
        QTimer.singleShot(0, self, lambda: self.reader.open(source) if not self.reader.closed else None)

    def _stop(self, *_):
        self.queue.clear()
        self.seek_timer.stop()
        self.reader.stop()

    def _available(self, value):
        self.apply_button.setEnabled(value)
        self.save_button.setEnabled(value)

    def _start(self, duration):
        if duration > 2147483647:
            self._error("视频时长超出可选范围。")
            return
        self.queue = sample_points(duration)
        self.timeline.setRange(0, duration-1)
        self.timeline.setSingleStep(40)
        self.timeline.setPageStep(1000)
        self.timeline.setEnabled(True)
        self._next()

    def _next(self):
        if self.manual or self.reader.closed:
            return
        if self.queue:
            self.status.setText(f"正在筛选候选画面，已找到 {len(self.frames)} 张…")
            self.reader.seek(self.queue.pop(0))
        elif self.frames:
            self.status.setText(f"已选出 {len(self.frames)} 张候选画面，已跳过明显黑屏和相似画面。")
        else:
            self.status.setText("未找到合适的候选画面，请拖动时间轴手动选帧。")

    def _manual(self, stamp):
        self.manual = True
        self.queue.clear()
        self.reader.cancel_seek()
        self._available(False)
        self.clock.setText(time_text(stamp))
        self.status.setText("正在定位画面…")
        with QSignalBlocker(self.candidates):
            self.candidates.setCurrentRow(-1)
        self.seek_timer.start(140)

    def _show(self, stamp, image):
        with QSignalBlocker(self.timeline):
            self.timeline.setValue(stamp)
        self.current = image
        self.clock.setText(time_text(stamp))
        self.primary.set_frame(image)
        self.alternate.set_frame(image)
        self._available(True)

    def _pick(self, index):
        if 0 <= index < len(self.frames):
            if self.manual:
                self.seek_timer.stop()
                self.reader.cancel_seek()
                self.status.setText("已选择候选画面。")
            self._show(*self.frames[index])

    def _received(self, stamp, image):
        if image.width() < 16 or image.height() < 9:
            self._skipped()
            return
        if self.manual:
            self.status.setText("已定位到手动选择的画面。")
            self._show(stamp, image)
            return
        signature = fingerprint(image)
        if distinct(signature, self.signatures):
            self.signatures.append(signature)
            self.frames.append((stamp, image))
            icon = QPixmap.fromImage(image.scaled(130, 73, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            self.candidates.addItem(QListWidgetItem(QIcon(icon), time_text(stamp)))
            if len(self.frames) == 1:
                self.candidates.setCurrentRow(0)
        QTimer.singleShot(0, self, self._next)

    def _skipped(self):
        if self.manual:
            self.status.setText("此处无法取帧，请移动时间轴再试。")
        else:
            self._next()

    def _error(self, message):
        self._stop()
        self.timeline.setEnabled(False)
        self.status.setText(message)

    def _save(self):
        path, _ = QFileDialog.getSaveFileName(self, "另存当前帧", "cover.png", "PNG 图片 (*.png)")
        if not path:
            return
        if Path(path).suffix.lower() != ".png":
            self.status.setText("请选择以 .png 结尾的文件名。")
            return
        try:
            save_png(self.current, path)
        except OSError as exc:
            self.status.setText(str(exc))
        else:
            self.status.setText("已保存未裁剪的当前帧。")

    def _apply(self):
        try:
            root = cover_sync_dir()
            root.mkdir(parents=True, exist_ok=True)
            key = uuid.uuid4().hex
            paths = [root / f"{key}-{ratio}.png" for ratio in ("16x9", "4x3")]
            for view, path in zip((self.primary, self.alternate), paths):
                save_png(view.cropped(), path)
        except OSError:
            self.status.setText("无法写入封面缓存，请检查目录权限和可用空间。原封面未更改。")
            return
        self.paths = tuple(map(str, paths))
        self.accept()
