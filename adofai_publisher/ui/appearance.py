"""外观配置与独立背景层。图片仅在明确选择或恢复已保存外观时读取。"""

from __future__ import annotations

import hashlib
import struct
from pathlib import Path
from typing import Any

from PySide6.QtCore import QByteArray, QBuffer, QIODevice, QRectF, QSaveFile, QSize, Qt
from PySide6.QtGui import QColor, QImage, QImageReader, QLinearGradient, QPainter
from PySide6.QtWidgets import QWidget

from ..config import base_dir, normalize_appearance_values
from .theme import active_theme, theme_bus, tokens

MAX_BACKGROUND_BYTES = 20 * 1024 * 1024
MAX_BACKGROUND_PIXELS = 16_000_000
MAX_CACHE_SIDE = 4096


class BackgroundError(ValueError):
    """用户选取的背景不能安全加载或保存。"""


def normalize_appearance(values: Any) -> dict[str, Any]:
    return normalize_appearance_values(values)


def _animated_chunks(data: bytes, image_format: bytes) -> bool:
    """PNG/WebP 的动画标记按块解析，避免把压缩像素里的字符串误认成标记。"""
    if image_format == b"png":
        offset = 8
        while offset + 12 <= len(data):
            size = struct.unpack_from(">I", data, offset)[0]
            if data[offset + 4:offset + 8] == b"acTL":
                return True
            offset += size + 12
    elif image_format == b"webp":
        offset = 12
        while offset + 8 <= len(data):
            size = struct.unpack_from("<I", data, offset + 4)[0]
            if data[offset:offset + 4] in (b"ANIM", b"ANMF"):
                return True
            offset += 8 + size + (size % 2)
    return False


def load_background(path: str | Path) -> QImage:
    """校验静态 PNG/JPEG/WebP；先检查字节与尺寸，再解码并缓存至长边 4096。"""
    selected = Path(path)
    if selected.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
        raise BackgroundError("请选择静态 PNG、JPEG 或 WebP 图片。")
    try:
        if not selected.is_file() or selected.stat().st_size > MAX_BACKGROUND_BYTES:
            raise BackgroundError("背景图片必须是文件，且不能超过 20 MiB。")
        # 读取上限同时防止校验后文件被替换为更大文件。
        with selected.open("rb") as stream:
            data = stream.read(MAX_BACKGROUND_BYTES + 1)
    except OSError as exc:
        raise BackgroundError("无法读取背景图片，请重新选择。") from exc
    if len(data) > MAX_BACKGROUND_BYTES:
        raise BackgroundError("背景图片不能超过 20 MiB。")
    buffer = QBuffer()
    buffer.setData(QByteArray(data))
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer)
    reader.setDecideFormatFromContent(True)
    image_format = bytes(reader.format()).lower()
    if image_format not in (b"png", b"jpeg", b"jpg", b"webp"):
        raise BackgroundError("请选择静态 PNG、JPEG 或 WebP 图片。")
    size = reader.size()
    if not size.isValid() or size.width() * size.height() > MAX_BACKGROUND_PIXELS:
        raise BackgroundError("背景图片不能超过 1600 万像素。")
    if reader.supportsAnimation() or reader.imageCount() > 1 or _animated_chunks(data, image_format):
        raise BackgroundError("背景暂不支持动画，请选择静态图片。")
    reader.setAutoTransform(True)
    if max(size.width(), size.height()) > MAX_CACHE_SIDE:
        reader.setScaledSize(size.scaled(QSize(MAX_CACHE_SIDE, MAX_CACHE_SIDE), Qt.AspectRatioMode.KeepAspectRatio))
    image = reader.read()
    if image.isNull():
        raise BackgroundError("图片已损坏或无法解码，请重新选择。")
    # 部分插件不实现 setScaledSize；再次收敛实际缓存尺寸。
    if max(image.width(), image.height()) > MAX_CACHE_SIDE:
        image = image.scaled(MAX_CACHE_SIDE, MAX_CACHE_SIDE, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    return image


def commit_background(source_path: str | Path, slot: str = "global") -> str:
    """保存经验证的缩小副本；唯一文件名与 QSaveFile 保证失败不破坏旧背景。"""
    if slot != "global":
        raise BackgroundError("未知背景位置。")
    image = load_background(source_path)
    # 高噪点 JPEG 解码后转 PNG 可能超过原文件上限，进一步缩小托管缓存，
    # 保证它下次仍可通过相同的读取限制。
    while True:
        output = QBuffer()
        output.open(QIODevice.OpenModeFlag.WriteOnly)
        if not image.save(output, "PNG"):
            raise BackgroundError("无法处理背景图片，原背景已保留。")
        payload = bytes(output.data())
        if len(payload) <= MAX_BACKGROUND_BYTES:
            break
        image = image.scaled(max(1, image.width() * 3 // 4), max(1, image.height() * 3 // 4), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    folder = base_dir() / "appearance"
    digest = hashlib.sha256(payload).hexdigest()
    target = folder / f"background-{digest}.png"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        writer = QSaveFile(str(target))
        if not writer.open(QIODevice.OpenModeFlag.WriteOnly):
            raise BackgroundError("无法保存背景图片，原背景已保留。")
        if writer.write(payload) != len(payload) or not writer.commit():
            writer.cancelWriting()
            raise BackgroundError("无法保存背景图片，原背景已保留。")
    except OSError as exc:
        raise BackgroundError("无法保存背景图片，原背景已保留。") from exc
    return str(target)


class BackgroundWidget(QWidget):
    """可放置布局的背景容器；只绘制装饰层，不改变子控件透明度。"""

    def __init__(self, parent: QWidget | None = None, scope: str = "global") -> None:
        super().__init__(parent)
        self.scope = scope
        self._image = QImage()
        self._path = ""
        self._fit = "cover"
        self._strength = 20
        self._appearance = normalize_appearance({})
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        theme_bus().changed.connect(self._theme_changed)

    def _theme_changed(self, _theme: str) -> None:
        self.update()

    def set_appearance(self, values: Any) -> None:
        appearance = normalize_appearance(values)
        path = appearance["background_path"]
        if path != self._path:
            try:
                self._image = load_background(path) if path else QImage()
            except BackgroundError:
                self._image = QImage()
            self._path = path
        self._fit = appearance["background_fit"]
        self._strength = appearance["background_strength"]
        self._appearance = appearance
        self.update()

    def set_preview(self, path: str | Path, fit: str = "cover", strength: int = 20) -> None:
        """预览只在内存中替换图片；取消时调用 set_appearance 恢复保存值。"""
        image = load_background(path) if path else QImage()
        values = normalize_appearance({"background_fit": fit, "background_strength": strength})
        self._image = image
        # 标记为预览，保证取消即使恢复同一路径也会重新载入。
        self._path = "<preview>"
        self._fit = values["background_fit"]
        self._strength = values["background_strength"]
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        t = tokens(active_theme())
        painter = QPainter(self)
        gradient = QLinearGradient(0, 0, 0, max(1, self.height()))
        gradient.setColorAt(0, QColor(t.paper_top))
        gradient.setColorAt(1, QColor(t.paper_bottom))
        painter.fillRect(self.rect(), gradient)
        if not self._image.isNull() and self._strength:
            factor = (max if self._fit == "cover" else min)(
                self.width() / self._image.width(), self.height() / self._image.height()
            )
            width, height = self._image.width() * factor, self._image.height() * factor
            target = QRectF((self.width() - width) / 2, (self.height() - height) / 2, width, height)
            painter.setOpacity(self._strength / 100)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            painter.drawImage(target, self._image)
        painter.end()
