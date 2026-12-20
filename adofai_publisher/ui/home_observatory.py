"""首页的原生星轨插画与谱库概览；不读取文件，不生成虚构的历史趋势。"""

from math import cos, sin, pi, radians
from random import Random
from time import monotonic

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QTime, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetricsF, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient, QTextLayout, QTextOption
from PySide6.QtWidgets import QApplication, QSizePolicy, QWidget, QStyledItemDelegate, QStyle

from .interactions import animations_enabled
from .theme import active_theme, text_scale, theme_bus, tokens


def _alpha(value, opacity):
    color = QColor(value)
    color.setAlpha(opacity)
    return color


class ObservatoryArt(QWidget):
    """独立留白中的双星、轨道与流星；静态画面缓存，动效只重绘插画。"""

    _RAILS = (.30, .43, .57)
    # 轨道、周期、初始角度与星体半径；两颗星沿不同轨道缓慢同行。
    _BODIES = ((.30, 35.0, 2.4, 12), (.43, 48.0, 5.3, 9))

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAccessibleName("星轨观测台装饰：双星、远山与流星")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(0)
        self._phase = 0.0
        self._motion_seconds = 0.0
        self._last_tick = None
        self._cache_key = None
        self._timer = QTimer(self)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._advance)
        self._window = None
        self._reduced = False
        theme_bus().changed.connect(self._refresh)
        if QApplication.instance():
            QApplication.instance().applicationStateChanged.connect(self._sync_motion)
        self._refresh()

    def set_appearance(self, settings):
        from .appearance import normalize_appearance
        self._reduced = normalize_appearance(settings)["reduce_motion"]
        self._sync_motion()

    def _refresh(self, *_):
        self.setFixedHeight(round(216 * text_scale() / 100))
        self._cache_key = None
        self._sync_motion()
        self.update()

    def showEvent(self, event):
        super().showEvent(event)
        window = self.window()
        if window is not self._window:
            if self._window is not None:
                self._window.removeEventFilter(self)
            self._window = window
            if window is not self:
                window.installEventFilter(self)
        self._sync_motion()

    def hideEvent(self, event):
        self._pause_motion()
        super().hideEvent(event)

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Type.WindowStateChange, QEvent.Type.Show, QEvent.Type.Hide):
            self._sync_motion()
        return super().eventFilter(watched, event)

    def _sync_motion(self, *_):
        app = QApplication.instance()
        active = bool(self.isVisible() and not self.window().isMinimized()
                      and not self._reduced and animations_enabled()
                      and (app is None or app.applicationState() != Qt.ApplicationState.ApplicationSuspended))
        if active:
            if not self._timer.isActive():
                self._last_tick = monotonic()
                self._timer.start()
        else:
            self._pause_motion()

    def _pause_motion(self):
        self._timer.stop()
        self._last_tick = None

    def _advance(self):
        self._sync_motion()
        if self._timer.isActive():
            now = monotonic()
            if self._last_tick is not None:
                self._motion_seconds += max(0.0, now-self._last_tick)
            self._last_tick = now
            self._phase = (self._motion_seconds / (20/3)) % 1
            self.update()

    def _orbit_geometry(self, radius):
        """轨道线、星体与尾迹共用同一旋转椭圆，缩放时保持贴轨。"""
        return (QPointF(self.width()*.55, self.height()*.49),
                self.width()*radius, self.height()*radius*.53, radians(-23))

    def _orbit_point(self, radius, angle):
        center, rx, ry, rotation = self._orbit_geometry(radius)
        x, y = rx*cos(angle), ry*sin(angle)
        return center + QPointF(x*cos(rotation)-y*sin(rotation),
                                x*sin(rotation)+y*cos(rotation))

    def _body_angle(self, body):
        return body[2] + self._motion_seconds * 2*pi/body[1]

    def _draw_static(self, painter):
        t = tokens()
        dark = active_theme() == "dark"
        w, h = self.width(), self.height()
        bounds = QRectF(0, 0, w, h)
        clip = QPainterPath()
        clip.addRoundedRect(bounds, 14, 14)
        painter.setClipPath(clip)
        base = QLinearGradient(0, 0, w, h)
        base.setColorAt(0, QColor("#202a50" if dark else "#e7edff"))
        base.setColorAt(1, QColor("#302643" if dark else "#f3e8ef"))
        painter.fillRect(bounds, base)
        glow = QRadialGradient(QPointF(w*.68, h*.56), h*.83)
        glow.setColorAt(0, _alpha(t.selection, 86 if dark else 38))
        glow.setColorAt(1, _alpha(t.selection, 0))
        painter.fillRect(bounds, glow)
        rng = Random(167)
        for _ in range(65):
            point = QPointF(rng.random()*w, rng.random()*h*.81)
            painter.setPen(QPen(_alpha(t.ink, rng.randint(45, 130)), rng.choice((1, 1, 2))))
            painter.drawPoint(point)
        for radius, alpha in zip(self._RAILS, (90, 58, 35)):
            center, rx, ry, rotation = self._orbit_geometry(radius)
            painter.save()
            painter.translate(center)
            painter.rotate(rotation*180/pi)
            painter.setPen(QPen(_alpha(t.data, alpha), 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QRectF(-rx, -ry, rx*2, ry*2))
            painter.restore()

    def _draw_trail(self, painter, orbit, angle, color):
        # 短弧沿轨道渐隐，最亮处仍保持低透明度，不遮住轨道线。
        for index in range(24):
            start = self._orbit_point(orbit, angle-.38+index*.38/24)
            end = self._orbit_point(orbit, angle-.38+(index+1)*.38/24)
            trail = QLinearGradient(start, end)
            trail.setColorAt(0, _alpha(color, round(65*(index/24)**1.7)))
            trail.setColorAt(1, _alpha(color, round(65*((index+1)/24)**1.7)))
            painter.setPen(QPen(trail, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
            painter.drawLine(start, end)

    def _draw_bodies(self, painter):
        t = tokens()
        for body, color in zip(self._BODIES, (t.data, t.clay)):
            orbit, _, _, radius = body
            angle = self._body_angle(body)
            self._draw_trail(painter, orbit, angle, color)
            point = self._orbit_point(orbit, angle)
            halo = QRadialGradient(point, radius*3)
            halo.setColorAt(0, _alpha(color, 155))
            halo.setColorAt(1, _alpha(color, 0))
            painter.fillRect(QRectF(point.x()-radius*3, point.y()-radius*3, radius*6, radius*6), halo)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(color))
            painter.drawEllipse(point, radius, radius)
            painter.setBrush(_alpha("#ffffff", 185))
            painter.drawEllipse(point + QPointF(-radius*.25, -radius*.3), radius*.23, radius*.23)

    def _draw_foreground(self, painter):
        w, h = self.width(), self.height()
        dark = active_theme() == "dark"
        for layer, color in ((0, "#242b49" if dark else "#d6dcee"), (1, "#161f37" if dark else "#c5cfe4")):
            path = QPainterPath(QPointF(0, h))
            for x, y in ((0, .86), (.14, .77), (.29, .88), (.46, .79), (.64, .91), (.83, .78), (1, .86)):
                path.lineTo(w*x, h*(y + layer*.07))
            path.lineTo(w, h)
            path.closeSubpath()
            painter.fillPath(path, QColor(color))

    def paintEvent(self, event):
        ratio = self.devicePixelRatioF()
        key = (self.size(), ratio, active_theme())
        if key != self._cache_key:
            self._cache = QPixmap(self.size()*ratio)
            self._cache.setDevicePixelRatio(ratio)
            self._cache.fill(Qt.GlobalColor.transparent)
            p = QPainter(self._cache)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            self._draw_static(p)
            p.end()
            self._cache_key = key
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(self.rect()), 14, 14)
        p.setClipPath(clip)
        p.drawPixmap(0, 0, self._cache)
        self._draw_bodies(p)
        # 每轮约 6.7 秒，仅前半段有流星，其余时间保留安静的星图。
        phase = self._phase
        if 0.06 < phase < .46:
            progress = (phase-.06)/.40
            head = QPointF(self.width()*(.91-.55*progress), self.height()*(.09+.40*progress))
            tail = head + QPointF(66, -28)
            trail = QLinearGradient(head, tail)
            trail.setColorAt(0, _alpha(tokens().ink, int(190*sin(progress*pi))))
            trail.setColorAt(1, _alpha(tokens().ink, 0))
            p.setPen(QPen(trail, 1.6))
            p.drawLine(head, tail)
        # 远山始终在星体、尾迹与流星之前，经过低处时自然遮挡。
        self._draw_foreground(p)
        p.end()


class LibraryOrbit(QWidget):
    """本地时间星轨钟，中心显示小时，暖色星体指示分钟。"""

    hourChanged = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._time = QTime()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._sync_time)
        theme_bus().changed.connect(self._refresh)
        self._refresh()
        self._sync_time()

    def _refresh(self, *_):
        edge = round(116*text_scale()/100)
        self.setFixedSize(edge, edge)
        self.update()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_time()

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)

    def _sync_time(self):
        previous = self._time
        now = self._time = QTime.currentTime()
        if self.isVisible():
            self._timer.start(60000 - now.second() * 1000 - now.msec())
        label = f"本地时间 {now.toString('HH:mm')}"
        self.setAccessibleName(label)
        self.setToolTip(label)
        self.update()
        if previous.isValid() and previous.hour() != now.hour():
            self.hourChanged.emit()

    def paintEvent(self, event):
        t = tokens()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        scale = self.width() / 116
        inset = 9 * scale
        rect = QRectF(self.rect()).adjusted(inset, inset, -inset, -inset)
        p.setPen(QPen(QColor(t.line_soft), 7 * scale))
        p.drawEllipse(rect)
        p.setPen(QPen(QColor(t.data), 2 * scale))
        gap = 6 * scale
        p.drawEllipse(rect.adjusted(gap, gap, -gap, -gap))
        p.setPen(Qt.PenStyle.NoPen)
        center = rect.center()
        radius = rect.width() / 2
        p.setBrush(QColor(t.data))
        for tick in range(12):
            angle = tick * pi / 6
            size = (2 if tick % 3 == 0 else 1) * scale
            p.drawEllipse(center + QPointF(sin(angle), -cos(angle)) * radius, size, size)
        angle = self._time.minute() * pi / 30
        dot = center + QPointF(sin(angle), -cos(angle)) * radius
        p.setBrush(_alpha(t.clay, 50))
        p.drawEllipse(dot, 8 * scale, 8 * scale)
        p.setBrush(QColor(t.clay))
        p.drawEllipse(dot, 5 * scale, 5 * scale)
        font = self.font()
        font.setBold(True)
        font.setPointSizeF(19*text_scale()/100)
        value = self._time.toString("HH")
        available = self.width()-42*text_scale()/100
        advance = QFontMetricsF(font).horizontalAdvance(value)
        if advance > available:
            font.setPointSizeF(font.pointSizeF()*available/advance)
        p.setFont(font)
        p.setPen(QColor(t.ink))
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, value)
        p.end()


class HomeEntryDelegate(QStyledItemDelegate):
    """保留原生选择与键盘操作，以换行完整显示长曲名，元数据独立一行。"""

    @staticmethod
    def _layout(text, font, width):
        result = QTextLayout(text, font)
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        result.setTextOption(option)
        result.beginLayout()
        height = 0
        while (line := result.createLine()).isValid():
            line.setLineWidth(max(30, width))
            line.setPosition(QPointF(0, height))
            height += line.height()
        result.endLayout()
        return result, height

    def sizeHint(self, option, index):
        data = index.data(Qt.ItemDataRole.UserRole + 1)
        if not data:
            return super().sizeHint(option, index)
        width = max(60, self.parent().viewport().width()-68)
        _, first = self._layout(data[0], option.font, width)
        _, second = self._layout(data[1], option.font, width)
        return QSize(0, round(first+second+24))

    def paint(self, painter, option, index):
        data = index.data(Qt.ItemDataRole.UserRole + 1)
        if not data:
            return super().paint(painter, option, index)
        t = tokens()
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        painter.save()
        painter.setClipRect(option.rect)
        rect = QRectF(option.rect).adjusted(1, 1, -1, -1)
        if selected or hover:
            painter.fillRect(rect, QColor(t.selection_soft if selected else t.surface_hover))
        if option.state & QStyle.StateFlag.State_HasFocus:
            painter.setPen(QPen(QColor(t.selection), 1))
            painter.drawRect(rect.adjusted(1, 1, -1, -1))
        painter.setPen(QColor(t.data))
        painter.setFont(option.font)
        painter.drawText(option.rect.adjusted(12, 12, 0, 0), Qt.AlignmentFlag.AlignTop, data[2])
        width = max(30, option.rect.width()-68)
        first, height = self._layout(data[0], option.font, width)
        painter.setPen(QColor(t.ink))
        first.draw(painter, QPointF(option.rect.x()+48, option.rect.y()+10))
        painter.setPen(QColor(t.ink_muted))
        self._layout(data[1], option.font, width)[0].draw(
            painter, QPointF(option.rect.x()+48, option.rect.y()+height+14))
        painter.setPen(QPen(QColor(t.line_soft), 1))
        painter.drawLine(option.rect.bottomLeft(), option.rect.bottomRight())
        painter.restore()
