"""发布试点的静态双星封面与局部交互描边，不介入页面或业务状态。"""

from __future__ import annotations

import math
import random

from PySide6.QtCore import QEasingCurve, QEvent, QPointF, QRectF, QSize, Qt, QVariantAnimation
from PySide6.QtGui import (
    QColor, QFontMetricsF, QLinearGradient, QPainter, QPainterPath, QPen,
    QRadialGradient, QPixmap,
)
from PySide6.QtWidgets import (
    QLabel, QLineEdit, QPlainTextEdit, QPushButton, QStyle, QTextEdit, QWidget,
)

from .design_tokens import Metrics
from .interactions import animations_enabled
from .motion import HOVER_MS, PRESS_MS


_METRICS = Metrics()
_FEEDBACK_ATTR = "_adofai_orbit_feedback"
_random = random.Random(271828)
_DUST = tuple(
    (_random.random(), _random.random() * 0.76, _random.uniform(0.35, 1.0),
     _random.randint(30, 115))
    for _ in range(58)
)


def _rounded_path(rect: QRectF, radius: float) -> QPainterPath:
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    return path


class OrbitCover(QLabel):
    """正常显示 QLabel 曲绘，无曲绘时绘制自适应的静态双星占位。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(160, 90)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setAccessibleName("投稿封面")

    def sizeHint(self) -> QSize:
        return QSize(320, 180)

    def minimumSizeHint(self) -> QSize:
        return QSize(160, 90)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.contentsRect())
        radius = min(float(_METRICS.radius_card), rect.height() * 0.12)
        painter.setClipPath(_rounded_path(rect, radius))
        pixmap = self.pixmap()
        if pixmap is not None and not pixmap.isNull():
            # 与 QLabel 一样遵守 margin、alignment 和 scaledContents，圆角只裁剪曲绘。
            margin = self.margin()
            target = self.contentsRect().adjusted(margin, margin, -margin, -margin)
            if self.hasScaledContents() and not target.isEmpty():
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                painter.drawPixmap(QRectF(target), pixmap, QRectF(pixmap.rect()))
            else:
                alignment = QStyle.visualAlignment(self.layoutDirection(), self.alignment())
                self.style().drawItemPixmap(painter, target, int(alignment), pixmap)
        elif not rect.isEmpty():
            self._paint_orbits(painter, rect)
        painter.end()

    def _paint_orbits(self, painter: QPainter, rect: QRectF) -> None:
        width, height = rect.width(), rect.height()
        painter.translate(rect.topLeft())
        # 每个控件只保留当前尺寸的一张设备像素缓存，重绘不重新生成星尘。
        ratio = self.devicePixelRatioF()
        key = (round(width * ratio), round(height * ratio), ratio)
        if getattr(self, "_orbit_art_key", None) != key:
            image = QPixmap(max(1, key[0]), max(1, key[1]))
            image.setDevicePixelRatio(ratio)
            image.fill(Qt.GlobalColor.transparent)
            scene = QPainter(image)
            scene.setRenderHint(QPainter.RenderHint.Antialiasing)
            scene.scale(width / 780.0, height / 440.0)
            self._paint_constellation(scene)
            scene.end()
            self._orbit_art_cache = image
            self._orbit_art_key = key
        painter.drawPixmap(QPointF(0, 0), self._orbit_art_cache)

        font = self.font()
        # 裸 QApplication 的系统默认字体可能缺少汉字，保留字号并补齐中文字体族。
        font.setFamilies(["Microsoft YaHei UI", "Microsoft YaHei", *font.families()])
        metrics = QFontMetricsF(font)
        text_height = metrics.height()
        bottom_pad = max(7.0, height * 0.07)
        # 字号沿用控件字体，让应用的文字缩放自然生效。
        text_top = max(0.0, height - bottom_pad - text_height)
        # 独立的底部暗渐变保证小尺寸和大字号的文字可读性。
        shade = QLinearGradient(0, max(0.0, text_top - 10), 0, height)
        shade.setColorAt(0, QColor(10, 15, 32, 0))
        shade.setColorAt(1, QColor(10, 15, 32, 205))
        painter.fillRect(QRectF(0, max(0.0, text_top - 10), width, text_height + bottom_pad + 10), shade)
        painter.setFont(font)
        painter.setPen(QColor("#C6CCE0"))
        text = metrics.elidedText("尚未选择封面", Qt.TextElideMode.ElideRight, max(0, width - 16))
        painter.drawText(QRectF(8, text_top, max(0, width - 16), text_height),
                         Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter, text)

    @staticmethod
    def _paint_constellation(painter: QPainter) -> None:
        """固定构图的原创星海，按遮挡顺序绘制远景、背环、行星和前环。"""
        bounds = QRectF(0, 0, 780, 440)
        sky = QLinearGradient(0, 0, 780, 440)
        sky.setColorAt(0, QColor("#050A1B"))
        sky.setColorAt(0.46, QColor("#111632"))
        sky.setColorAt(1, QColor("#090D20"))
        painter.fillRect(bounds, sky)
        painter.setPen(Qt.PenStyle.NoPen)

        def mist(x, y, radius, color, opacity):
            glow = QRadialGradient(QPointF(x, y), radius)
            glow.setColorAt(0, QColor(*color, opacity))
            glow.setColorAt(0.35, QColor(*color, int(opacity * 0.42)))
            glow.setColorAt(1, QColor(*color, 0))
            painter.setBrush(glow)
            painter.drawEllipse(QPointF(x, y), radius, radius)

        # 银河斜掠远景，不同尺度的光雾和点状尘埃构成纵深。
        mist(635, 65, 300, (78, 84, 174), 54)
        mist(170, 190, 230, (50, 77, 146), 40)
        rng = random.Random(73129)
        for i in range(90):
            t = rng.random()
            x = t * 900 - 60
            y = 270 - t * 280 + rng.gauss(0, 38)
            mist(x, y, rng.uniform(9, 48), (100, 110, 192), rng.randint(2, 9))
        for i in range(530):
            x = rng.uniform(0, 780)
            y = rng.uniform(0, 440)
            radius = rng.uniform(0.28, 0.85)
            alpha = rng.randint(22, 100)
            if i < 310:
                y = 275 - x * 0.32 + rng.gauss(0, 27)
                alpha = rng.randint(16, 65)
                radius *= 0.7
            painter.setBrush(QColor(187, 203, 255, alpha))
            painter.drawEllipse(QPointF(x, y), radius, radius)
        for x, y, r in ((83, 73, 1.25), (290, 53, 0.9), (664, 99, 1.4),
                        (720, 243, 0.9), (141, 256, 1.0), (541, 41, 0.9)):
            mist(x, y, r * 6, (172, 204, 255), 60)
            painter.setBrush(QColor(221, 233, 255, 210))
            painter.drawEllipse(QPointF(x, y), r, r)

        # 日出光源位于行星左上缘之后，宽光晕先绘，亮核随后被行星遮挡。
        sunrise = QPointF(359, 153)
        mist(sunrise.x(), sunrise.y(), 205, (242, 116, 89), 83)
        mist(sunrise.x(), sunrise.y(), 105, (255, 170, 109), 100)
        mist(sunrise.x(), sunrise.y(), 43, (255, 220, 169), 180)

        def ring(front):
            painter.save()
            painter.translate(448, 259)
            painter.rotate(-24)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            # 背环先画，前环后画，使轨道确实绕过球体。
            start, span = (180, 180) if front else (0, 180)
            for offset, alpha, thickness in ((-5, 22, 0.65), (0, 135, 1.0),
                                               (3, 43, 0.55), (8, 16, 0.55)):
                gradient = QLinearGradient(-385, 0, 385, 0)
                gradient.setColorAt(0, QColor(107, 160, 231, 0))
                gradient.setColorAt(0.18, QColor(133, 187, 244, alpha))
                gradient.setColorAt(0.48, QColor(255, 205, 170, alpha))
                gradient.setColorAt(0.82, QColor(162, 176, 239, alpha))
                gradient.setColorAt(1, QColor(124, 156, 218, 0))
                painter.setPen(QPen(gradient, thickness))
                painter.drawArc(QRectF(-385, -64 + offset, 770, 128 - offset * 2),
                                start * 16, span * 16)
            painter.restore()

        ring(False)
        center, radius = QPointF(485, 343), 220.0
        # 大气层极薄，越靠近日出越温暖，保留夜面轮廓的冷蓝边缘。
        atmosphere = QRadialGradient(center, radius + 12)
        atmosphere.setColorAt(0, QColor(70, 94, 179, 0))
        atmosphere.setColorAt(0.93, QColor(70, 94, 179, 0))
        atmosphere.setColorAt(0.948, QColor(111, 135, 235, 35))
        atmosphere.setColorAt(0.951, QColor(128, 153, 252, 115))
        atmosphere.setColorAt(0.965, QColor(80, 102, 216, 24))
        atmosphere.setColorAt(1, QColor(66, 84, 178, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(atmosphere)
        painter.drawEllipse(center, radius + 12, radius + 12)
        sphere = QRadialGradient(QPointF(387, 183), 340)
        sphere.setColorAt(0, QColor("#343853"))
        sphere.setColorAt(0.22, QColor("#1C2346"))
        sphere.setColorAt(0.54, QColor("#10152F"))
        sphere.setColorAt(1, QColor("#060B1D"))
        painter.setBrush(sphere)
        painter.drawEllipse(center, radius, radius)
        planet_clip = QPainterPath()
        planet_clip.addEllipse(center, radius, radius)
        painter.save()
        painter.setClipPath(planet_clip, Qt.ClipOperation.IntersectClip)
        # 确定性细纹只在受光弧面显现，避免均匀平涂的圆盘感。
        for i in range(1200):
            x, y = rng.uniform(265, 705), rng.uniform(123, 440)
            distance = math.hypot(x - 362, y - 153)
            alpha = max(0, int(12 * (1 - distance / 320)))
            if alpha:
                painter.setPen(QPen(QColor(151, 159, 204, alpha), rng.uniform(0.4, 1.0)))
                painter.drawLine(QPointF(x, y), QPointF(x + rng.uniform(1, 5), y - 0.5))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for spread, alpha in ((0, 205), (1.5, 65), (4, 24)):
            rim = QLinearGradient(290, 150, 625, 215)
            rim.setColorAt(0, QColor(255, 151, 113, 0))
            rim.setColorAt(0.21, QColor(255, 186, 137, alpha))
            rim.setColorAt(0.37, QColor(255, 222, 173, alpha))
            rim.setColorAt(0.62, QColor(190, 170, 207, int(alpha * 0.45)))
            rim.setColorAt(1, QColor(109, 140, 232, 0))
            painter.setPen(QPen(rim, 1.2 + spread))
            painter.drawEllipse(center, radius - spread * 0.4, radius - spread * 0.4)
        painter.restore()
        ring(True)

        # 冷暖双星分别处于近景和远景，细小衍射芒只在亮星出现。
        for x, y, r, color in ((187, 201, 6.2, QColor("#9BDFFF")),
                                (620, 87, 3.5, QColor("#FFD5AB"))):
            OrbitCover._paint_star(painter, QPointF(x, y), r, color)
            for length, alpha, thickness in ((r * 3.6, 65, 0.7), (r * 1.9, 130, 0.6)):
                painter.setPen(QPen(QColor(color.red(), color.green(), color.blue(), alpha), thickness))
                painter.drawLine(QPointF(x - length, y), QPointF(x + length, y))
                painter.drawLine(QPointF(x, y - length * 0.65), QPointF(x, y + length * 0.65))
        # 轻暗角将视线收束到日出和行星弧面。
        vignette = QRadialGradient(QPointF(395, 195), 440)
        vignette.setColorAt(0, QColor(2, 5, 17, 0))
        vignette.setColorAt(0.6, QColor(2, 5, 17, 0))
        vignette.setColorAt(1, QColor(2, 5, 17, 150))
        painter.fillRect(bounds, vignette)

    @staticmethod
    def _paint_star(painter: QPainter, position: QPointF, radius: float, color: QColor) -> None:
        halo = QRadialGradient(position, radius * 4.5)
        core = QColor(color)
        core.setAlpha(90)
        halo.setColorAt(0, core)
        halo.setColorAt(0.22, QColor(color.red(), color.green(), color.blue(), 42))
        halo.setColorAt(1, QColor(color.red(), color.green(), color.blue(), 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(halo)
        painter.drawEllipse(position, radius * 4.5, radius * 4.5)
        body = QRadialGradient(position - QPointF(radius * 0.3, radius * 0.35), radius * 1.5)
        body.setColorAt(0, QColor("#FFFFFF"))
        body.setColorAt(0.45, color)
        body.setColorAt(1, color.darker(145))
        painter.setBrush(body)
        painter.drawEllipse(position, radius, radius)


class _FeedbackOverlay(QWidget):
    """绘制于控件内部的无输入覆盖层，不改变控件的 QSS、布局或事件。"""

    def __init__(self, widget: QWidget, color: QColor) -> None:
        super().__init__(widget)
        self._widget = widget
        self._color = color
        self._amount = 0.0
        self._target = 0.0
        self._hovered = False
        self._focused = widget.hasFocus()
        self._pressed = False
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAutoFillBackground(False)
        self._animation = QVariantAnimation(self)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._animation.valueChanged.connect(self._set_amount)
        widget.installEventFilter(self)
        if isinstance(widget, QPushButton):
            widget.pressed.connect(self._press)
            widget.released.connect(self._release)
        self.setGeometry(widget.rect())
        self.show()
        self.raise_()
        self._refresh(False)

    def _set_amount(self, value: float) -> None:
        self._amount = float(value)
        self.update()

    def _press(self) -> None:
        self._pressed = True
        self._refresh()

    def _release(self) -> None:
        self._pressed = False
        self._refresh()

    def _refresh(self, animate: bool = True) -> None:
        if not self._widget.isEnabled():
            target = 0.0
        elif isinstance(self._widget, QPushButton):
            target = 1.0 if self._pressed else (0.8 if self._focused else 0.6 if self._hovered else 0.0)
        else:
            target = 1.0 if self._focused else 0.0
        if target == self._target and animate and animations_enabled():
            return
        self._target = target
        self._animation.stop()
        if animate and animations_enabled() and self.isVisible():
            self._animation.setDuration(PRESS_MS if self._pressed else HOVER_MS)
            self._animation.setStartValue(self._amount)
            self._animation.setEndValue(target)
            self._animation.start()
        else:
            self._set_amount(target)

    def eventFilter(self, watched, event) -> bool:
        if watched is self._widget:
            kind = event.type()
            if kind in (QEvent.Type.Resize, QEvent.Type.Show):
                self.setGeometry(self._widget.rect())
                self.raise_()
                self._focused = self._widget.hasFocus()
                self._refresh(False)
            elif kind in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
                self._focused = kind == QEvent.Type.FocusIn
                self._refresh()
            elif kind in (QEvent.Type.Enter, QEvent.Type.Leave):
                self._hovered = kind == QEvent.Type.Enter
                self._refresh()
            elif kind == QEvent.Type.EnabledChange:
                self._pressed = False
                self._refresh(False)
            elif kind == QEvent.Type.Hide:
                self._pressed = self._hovered = False
                self._animation.stop()
                self._set_amount(0.0)
        return False

    def paintEvent(self, event) -> None:
        if not animations_enabled() and self._animation.state() == QVariantAnimation.State.Running:
            self._animation.stop()
            self._amount = self._target
        if self._amount <= 0.001:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = QColor(self._color)
        color.setAlphaF(color.alphaF() * self._amount)
        painter.setPen(QPen(color, 1.3))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        painter.drawRoundedRect(rect, _METRICS.radius_control, _METRICS.radius_control)
        painter.end()


def install_feedback(widget: QWidget, color: str) -> None:
    """为输入焦点及按钮悬停、按压添加描边，可重复调用以更新颜色。

    动效遵守 interactions.animations_enabled，关闭时立即呈现对应静态状态。
    支持 QLineEdit、QTextEdit、QPlainTextEdit、QPushButton，不修改样式表或尺寸。
    """
    if not isinstance(widget, (QLineEdit, QTextEdit, QPlainTextEdit, QPushButton)):
        raise TypeError("描边反馈仅支持 QLineEdit、QTextEdit、QPlainTextEdit 和 QPushButton")
    parsed = QColor(color)
    if not parsed.isValid():
        raise ValueError(f"无效的描边颜色 {color!r}")
    overlay = getattr(widget, _FEEDBACK_ATTR, None)
    if isinstance(overlay, _FeedbackOverlay):
        overlay._color = parsed
        overlay._refresh(False)
        overlay.update()
    else:
        setattr(widget, _FEEDBACK_ATTR, _FeedbackOverlay(widget, parsed))
