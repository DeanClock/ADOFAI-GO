"""发布阶段的星轨步骤皮肤，仅绘制，不接管 StepBar 交互。"""

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor, QFontMetricsF, QLinearGradient, QPainter, QPainterPath,
    QPen, QRadialGradient,
)

from .theme import role_font
from .design_tokens import STUDIO


def _alpha(color: str, opacity: float) -> QColor:
    result = QColor(color)
    result.setAlphaF(opacity)
    return result


def _star(painter: QPainter, x: float, y: float, radius: float) -> None:
    path = QPainterPath()
    path.moveTo(x, y - radius)
    for dx, dy in (
        (.23, -.23), (1, 0), (.23, .23), (0, 1),
        (-.23, .23), (-1, 0), (-.23, -.23), (0, -1),
    ):
        path.lineTo(x + dx * radius, y + dy * radius)
    path.closeSubpath()
    painter.drawPath(path)


def paint_steps(bar) -> None:
    """在原控件的等分点击槽内，居中绘制单行星球与步骤名称。

    由调用方在发布阶段的 paintEvent 中调用。主题、悬停、焦点与
    当前步骤直接读取原 StepBar，不改变尺寸、事件或任何控件状态。
    """
    if not bar.steps or bar.width() <= 0 or bar.height() <= 0:
        return
    t = STUDIO[bar._theme]
    background, text, muted, warm = t.bar, t.ink, t.muted, t.accent
    painter = QPainter(bar)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(bar.rect(), QColor(background))
        slot = bar.width() / len(bar.steps)
        cy = bar.height() / 2.0
        groups = []
        for index, label in enumerate(bar.steps):
            font = role_font("caption", bold=index == bar.current)
            metrics = QFontMetricsF(font)
            radius = max(5.0, metrics.height() * .31)
            gap = max(7.0, metrics.height() * .38)
            width = radius * 2 + gap + metrics.horizontalAdvance(label)
            left = slot * (index + .5) - width / 2
            groups.append((left, width, radius, gap, font, metrics))

        # 连接线止于相邻文字组之外，让步骤名称拥有干净的阅读空间。
        for index in range(len(groups) - 1):
            left, width, *_ = groups[index]
            start = left + width + 16
            end = groups[index + 1][0] - 16
            if end <= start:
                continue
            gradient = QLinearGradient(start, cy, end, cy)
            gradient.setColorAt(0, _alpha(muted, .04))
            gradient.setColorAt(.45, _alpha(muted, .32))
            gradient.setColorAt(1, _alpha(warm, .09))
            painter.setPen(QPen(gradient, .8))
            painter.drawLine(QPointF(start, cy), QPointF(end, cy))
            if end - start > 30:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(_alpha(muted, .55))
                _star(painter, start + (end - start) * .54, cy, 2.7)
            if end - start > 100:
                painter.setBrush(_alpha(muted, .28))
                _star(painter, start + (end - start) * .76, cy, 1.7)

        for index, label in enumerate(bar.steps):
            left, width, radius, gap, font, metrics = groups[index]
            active = index == bar.current
            hovered = index == bar._hover
            cx = left + radius
            accent = warm if active else muted
            if active or hovered:
                glow_radius = radius * 2.8
                glow = QRadialGradient(QPointF(cx, cy), glow_radius)
                glow.setColorAt(0, _alpha(accent, .18 if active else .10))
                glow.setColorAt(1, _alpha(accent, 0))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(glow)
                painter.drawEllipse(QPointF(cx, cy), glow_radius, glow_radius)

            painter.setPen(QPen(_alpha(accent, .9 if active else .5), .9))
            planet = QLinearGradient(cx - radius, cy - radius, cx + radius, cy + radius)
            planet.setColorAt(0, _alpha(accent, 1 if active else .48))
            planet.setColorAt(1, _alpha(accent, .65 if active else .12))
            painter.setBrush(planet)
            painter.drawEllipse(QPointF(cx, cy), radius, radius)
            if active:
                painter.save()
                painter.translate(cx, cy)
                painter.rotate(-27)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(_alpha(warm, .85), 1.0))
                painter.drawEllipse(QRectF(-radius * 1.8, -radius * .48,
                                          radius * 3.6, radius * .96))
                painter.restore()
            else:
                # 已完成节点保留微小亮点，避免数字抢占文字的视觉权重。
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(_alpha(text, .65))
                painter.drawEllipse(QPointF(cx - radius * .22, cy - radius * .25),
                                    1.1, 1.1)

            painter.setFont(font)
            painter.setPen(QColor(text if active or hovered else muted))
            painter.drawText(
                QRectF(left + radius * 2 + gap, cy - metrics.height() / 2,
                       metrics.horizontalAdvance(label) + 1, metrics.height()),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                label,
            )
            if bar.hasFocus() and active:
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(_alpha(warm, .9), 1.0, Qt.PenStyle.DotLine))
                focus_radius = radius * 2.1
                painter.drawEllipse(QPointF(cx, cy), focus_radius, focus_radius)
    finally:
        painter.end()
