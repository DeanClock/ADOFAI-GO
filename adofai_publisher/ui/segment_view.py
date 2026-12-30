"""本地分段负荷参考。按地板编号定位，不修改谱面或收录评级。"""
from __future__ import annotations

from PySide6.QtCore import Qt, QRectF, QPointF, Signal
from PySide6.QtGui import QPainter, QColor, QPen
from PySide6.QtWidgets import (
    QWidget, QDialog, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QSlider,
    QPlainTextEdit, QScrollArea,
)

from ..chart_segments import local_difficulty
from .theme import tokens
from .widgets import ChoiceCombo


def _num(value):
    return "—" if value is None else f"{value:.5g}"


class SegmentPlot(QWidget):
    picked = Signal(int)

    def __init__(self, segments):
        super().__init__()
        self.segments = segments
        self.index = 0
        self.setMinimumHeight(195)
        self.setAccessibleName("每段 BPM 范围和可打密度，点击区段定位")
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("点击图中任意位置可查看对应地板区间。也可以用下方滑块和方向键定位。")
        self.setMouseTracking(True)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.picked.emit(self._index_at(event.position().x()))

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.LeftButton:
            self.picked.emit(self._index_at(event.position().x()))

    def _index_at(self, x):
        count = len(self.segments)
        return min(count-1, max(0, int((x-10)*count / max(1, self.width()-20))))

    def paintEvent(self, event):
        t = tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(t.field))
        painter.drawRoundedRect(QRectF(self.rect()), 10, 10)
        data = self.segments
        step = (self.width()-20) / len(data)
        high = max((s.bpm_max or 0 for s in data), default=0)
        peak = max((s.density or 0 for s in data), default=0)
        mid = self.height()/2
        label = self.fontMetrics().height() + 9
        extent = max(8, mid-label-10)
        left = 10 + self.index*step
        tint = QColor(t.clay)
        tint.setAlpha(43)
        painter.fillRect(QRectF(left, label, step, self.height()-label-8), tint)
        painter.setPen(QColor(t.ink))
        for y, title in ((0, f"BPM  ·  0 – {_num(high or None)}"),
                         (mid, f"估算按键 / 秒  ·  0 – {peak:.2f}" if high else "估算按键 / 秒  ·  缺少 BPM")):
            painter.drawText(QRectF(12, y, self.width()-24, label), Qt.AlignVCenter,
                             self.fontMetrics().elidedText(title, Qt.ElideRight, self.width()-24))
        previous = None
        for i, segment in enumerate(data):
            x = 10 + i*step
            center = x + step/2
            if high and segment.bpm_max is not None:
                y = mid-10 - extent*(segment.bpm_max/high)
                bottom = mid-10 - extent*(segment.bpm_min/high)
                painter.setPen(QPen(QColor(t.data), 2))
                if previous is not None:
                    painter.drawLine(QPointF(x, previous), QPointF(x, y))
                painter.drawLine(QPointF(x, y), QPointF(x+step, y))
                painter.drawLine(QPointF(center, y), QPointF(center, bottom))
                previous = y
            if peak and segment.density:
                height = extent*(segment.density/peak)
                color = QColor(t.clay if segment.density == peak else t.data)
                color.setAlpha(235 if i == self.index else 165)
                painter.fillRect(QRectF(x+step*.09, self.height()-10-height, step*.82, height), color)
        painter.setPen(QPen(QColor(t.clay), 2))
        painter.setBrush(Qt.NoBrush)
        for y in (label, mid+label):
            painter.drawRoundedRect(QRectF(left, y, step, extent+2), 2, 2)
        painter.end()


class SegmentDialog(QDialog):
    def __init__(self, segments, parent=None):
        super().__init__(parent)
        self.setWindowTitle("分段分析与难点定位")
        self.resize(800, 660)
        self.segments = segments
        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        content = QWidget()
        scroll.setWidget(content)
        outer.addWidget(scroll)
        body = QVBoxLayout(content)
        body.setContentsMargins(0, 0, 0, 0)
        self.load = QLabel(local_difficulty(segments))
        self.load.setWordWrap(True)
        self.load.setObjectName("CardTitle")
        body.addWidget(self.load)
        note = QLabel("按地板编号分段。上图折线为每段最高 BPM，竖线延伸到最低值。下图暖色柱为峰值段。"
                      "按每格一拍估时，扣除中旋和自动砖的按键，未模拟角度、停顿或指法。仅供本地参考，与 TUF 评级无关。")
        note.setWordWrap(True)
        note.setObjectName("Muted")
        body.addWidget(note)
        self.plot = SegmentPlot(segments)
        body.addWidget(self.plot, 1)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setAccessibleName("选择地板区间")
        self.slider.setRange(0, len(segments)-1)
        self.slider.setPageStep(1)
        self.plot.picked.connect(self.slider.setValue)
        body.addWidget(self.slider)
        row = QHBoxLayout()
        self.jump = ChoiceCombo()
        self.jump.setAccessibleName("难点定位依据")
        for title, key in (("按键密度", "density"), ("中旋数量", "midspins"), ("变速次数", "speed_changes")):
            self.jump.addItem(title, key)
        row.addWidget(self.jump, 1)
        self.peak = QPushButton("定位峰值")
        self.peak.setObjectName("PrimaryButton")
        self.peak.clicked.connect(self._peak)
        row.addWidget(self.peak)
        body.addLayout(row)
        self.summary = QLabel()
        self.summary.setTextFormat(Qt.PlainText)
        self.summary.setWordWrap(True)
        body.addWidget(self.summary)
        self.events = QPlainTextEdit()
        self.events.setReadOnly(True)
        self.events.setAccessibleName("本段事件分布")
        self.events.setFixedHeight(self.fontMetrics().height()*3+24)
        body.addWidget(self.events)
        close = QPushButton("关闭")
        close.clicked.connect(self.accept)
        outer.addWidget(close, 0, Qt.AlignRight)
        self.slider.valueChanged.connect(self._select)
        self.jump.currentIndexChanged.connect(self._update_peak)
        self._select(0)
        self._update_peak()
        if self.peak.isEnabled():
            self._peak()

    def _update_peak(self):
        key = self.jump.currentData()
        self.peak.setEnabled(any(getattr(s, key) for s in self.segments))

    def _peak(self):
        key = self.jump.currentData()
        index = max(range(len(self.segments)), key=lambda i: getattr(self.segments[i], key) or 0)
        self.slider.setValue(index)
        self.slider.setFocus()

    def _select(self, index):
        self.plot.index = index
        self.plot.update()
        s = self.segments[index]
        rate = f"{s.density:.2f}" if s.density is not None else "—"
        self.summary.setText(
            f"第 {index+1} / {len(self.segments)} 段    地板 {s.start_floor} – {s.end_floor}（从 0 计）"
            f"    BPM {_num(s.bpm_min)} – {_num(s.bpm_max)}\n"
            f"可打 {s.hits} 次    估算 {rate} 次/秒    中旋 {s.midspins}    变速 {s.speed_changes}"
        )
        self.events.setPlainText("    ".join(f"{name} ×{count}" for name, count in s.events) or "本段无事件")
