"""卡片徽章的实际绘制回归；仅合成数据与离屏 QImage，不加载曲绘或访问网络。"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QStyleOptionViewItem

from adofai_publisher.models import LevelInfo
from adofai_publisher.ui import chart_library
from adofai_publisher.ui.chart_library import ChartCardDelegate, ChartItem, ChartListModel
from adofai_publisher.ui.theme import role_font, set_text_scale, text_scale


# DPR 验证物理像素缩放，另改绘图设备逻辑 DPI，避免只测默认屏幕的字体度量。
SCALES = [
    (1.0, 96), (1.25, 96), (1.5, 96), (2.0, 96),
    (1.25, 120), (1.5, 144), (2.0, 192),
]
BADGE_COLOR = QColor("#df5b9e")


@dataclass
class _TextDraw:
    text: str
    font: QFont
    flags: int
    bounds: QRect
    ink: QRectF
    advance: int
    height: int
    color: QColor


class _RecordingPainter(QPainter):
    """仍调用真正 QPainter；同时记录徽章文本、字体及文本实际改变的像素范围。"""

    def __init__(self, image: QImage, badge: QRect) -> None:
        super().__init__(image)
        self.image = image
        self.badge = badge
        self.text_draws: list[_TextDraw] = []
        self.backgrounds: list[tuple[QRect, QColor, QColor]] = []
        self.pixmaps: list[tuple[QRect, int]] = []

    def drawText(self, rect, flags, text):
        if rect != self.badge:
            return super().drawText(rect, flags, text)
        dpr = self.image.devicePixelRatio()
        # 比徽章多观察一圈，不能因为只截取内部而漏掉文字溢出。
        observed = self.badge.adjusted(-4, -4, 4, 4)
        area = QRect(
            math.floor(observed.x() * dpr),
            math.floor(observed.y() * dpr),
            math.ceil(observed.width() * dpr),
            math.ceil(observed.height() * dpr),
        )
        before = self.image.copy(area)
        font = QFont(self.font())
        metrics = self.fontMetrics()
        bounds = self.boundingRect(rect, flags, text)
        color = QColor(self.pen().color())
        result = super().drawText(rect, flags, text)
        changed = [
            (x, y)
            for y in range(area.height())
            for x in range(area.width())
            if before.pixel(x, y) != self.image.pixel(area.x() + x, area.y() + y)
        ]
        ink = QRectF()
        if changed:
            xs, ys = zip(*changed)
            ink = QRectF(
                (area.x() + min(xs)) / dpr,
                (area.y() + min(ys)) / dpr,
                (max(xs) - min(xs) + 1) / dpr,
                (max(ys) - min(ys) + 1) / dpr,
            )
        self.text_draws.append(
            _TextDraw(
                text, font, flags, bounds, ink,
                metrics.horizontalAdvance(text), metrics.height(), color,
            )
        )
        return result

    def drawRoundedRect(self, rect, *args):
        if rect == self.badge:
            self.backgrounds.append(
                (QRect(rect), QColor(self.brush().color()), QColor(self.pen().color()))
            )
        return super().drawRoundedRect(rect, *args)

    def drawPixmap(self, rect, pixmap, *args):
        self.pixmaps.append((QRect(rect), pixmap.cacheKey()))
        return super().drawPixmap(rect, pixmap, *args)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def isolated_home(monkeypatch, tmp_path):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    previous_scale = text_scale()
    set_text_scale(100)
    try:
        yield
    finally:
        set_text_scale(previous_scale)


def _paint_badge(app, monkeypatch, item, compact, dpr, dpi, icon=None):
    requested = []

    def difficulty_pixmap(difficulty, size):
        requested.append((difficulty, size))
        return icon

    monkeypatch.setattr(chart_library, "difficulty_pixmap", difficulty_pixmap)
    delegate = ChartCardDelegate()
    delegate.set_compact(compact)
    model = ChartListModel()
    model.set_items([item])
    option = QStyleOptionViewItem()
    option.rect = QRect(0, 0, 600, 0)
    # 与 QListView 分配行空间的方式一致，跟随当前字体角色所需的真实行高。
    option.rect.setHeight(delegate.sizeHint(option, model.index(0, 0)).height())
    card = option.rect.adjusted(6, 4, -6, -4)
    size = 40 if compact else 46
    badge = QRect(card.left() + 14, card.top() + (card.height() - size) // 2, size, size)
    image = QImage(
        math.ceil(600 * dpr), math.ceil(option.rect.height() * dpr),
        QImage.Format.Format_ARGB32_Premultiplied,
    )
    image.setDevicePixelRatio(dpr)
    image.setDotsPerMeterX(round(dpi / 0.0254))
    image.setDotsPerMeterY(round(dpi / 0.0254))
    image.fill(Qt.GlobalColor.transparent)
    painter = _RecordingPainter(image, badge)
    try:
        delegate.paint(painter, option, model.index(0, 0))
    finally:
        painter.end()
    assert requested == [(item.level.difficulty, 36 if compact else 40)]
    return painter, image


def _local_item(bound):
    entry = {"tuf_id": 123, "tuf_bound": True} if bound else {}
    return ChartItem(
        level=LevelInfo(song="Synthetic local", difficulty_color=BADGE_COLOR.name()),
        source="local",
        entry=entry,
        matched=bound,
    )


def _assert_fitted_text(painter, image):
    assert len(painter.text_draws) == 1
    draw = painter.text_draws[0]
    interior = painter.badge.adjusted(3, 3, -3, -3)
    assert draw.flags == Qt.AlignmentFlag.AlignCenter
    assert draw.font.family() == "Microsoft YaHei UI"
    assert draw.font.bold()
    assert draw.color == BADGE_COLOR
    assert draw.advance <= interior.width()
    assert draw.height <= interior.height()
    assert interior.contains(draw.bounds)
    assert not draw.ink.isEmpty(), "真实 QPainter 应绘出非空文字像素"
    # 栅格抗锯齿允许至多一个物理像素误差，仍须留在徽章内边距内。
    tolerance = 1 / image.devicePixelRatio()
    assert QRectF(interior).adjusted(-tolerance, -tolerance, tolerance, tolerance).contains(draw.ink)
    assert abs(QRectF(draw.bounds).center().x() - QRectF(painter.badge).center().x()) <= 1
    assert abs(QRectF(draw.bounds).center().y() - QRectF(painter.badge).center().y()) <= 1
    fill = QColor(BADGE_COLOR)
    fill.setAlpha(42)
    assert painter.backgrounds == [(painter.badge, fill, BADGE_COLOR)]
    assert painter.pixmaps == []
    return draw


@pytest.mark.parametrize("dpr,dpi", SCALES)
@pytest.mark.parametrize("compact", [False, True], ids=["normal", "compact"])
@pytest.mark.parametrize("bound,expected", [(False, "未匹配"), (True, "已匹配")])
def test_local_status_is_drawn_in_full(app, monkeypatch, bound, expected, compact, dpr, dpi):
    painter, image = _paint_badge(app, monkeypatch, _local_item(bound), compact, dpr, dpi)
    assert len(painter.text_draws) == 1
    assert painter.text_draws[0].text == expected
    draw = _assert_fitted_text(painter, image)
    assert 10 <= draw.font.pixelSize() <= (painter.badge.width() - 6) / 3


@pytest.mark.parametrize("dpr,dpi", SCALES)
@pytest.mark.parametrize("compact", [False, True], ids=["normal", "compact"])
@pytest.mark.parametrize(
    "difficulty,expected",
    [("U16", "U16"), ("Q2+", "Q2+"), ("Unranked", "UR"), ("Impossible", "IM"), ("Censored", "CN")],
)
def test_short_difficulty_keeps_text_and_only_shrinks_if_needed(
    app, monkeypatch, difficulty, expected, compact, dpr, dpi,
):
    item = ChartItem(level=LevelInfo(
        song="Synthetic difficulty", difficulty=difficulty, difficulty_color=BADGE_COLOR.name(),
    ))
    painter, image = _paint_badge(app, monkeypatch, item, compact, dpr, dpi)
    draw = _assert_fitted_text(painter, image)
    assert draw.text == expected
    original = role_font("card_title", True)
    metrics = QFontMetrics(original, image)
    if (
        metrics.horizontalAdvance(expected) <= painter.badge.width() - 6
        and metrics.height() <= painter.badge.height() - 6
    ):
        assert draw.font == original, "原本装得下的短难度不应被统一缩小"
    else:
        assert draw.font.pixelSize() >= 10


@pytest.mark.parametrize("dpr,dpi", SCALES)
@pytest.mark.parametrize("compact", [False, True], ids=["normal", "compact"])
@pytest.mark.parametrize("difficulty", ["UnknownDifficulty_" * 12, "超长未知难度" * 12])
def test_unknown_long_text_stops_shrinking_and_elides(
    app, monkeypatch, difficulty, compact, dpr, dpi,
):
    item = ChartItem(level=LevelInfo(
        song="Synthetic long", difficulty=difficulty, difficulty_color=BADGE_COLOR.name(),
    ))
    painter, image = _paint_badge(app, monkeypatch, item, compact, dpr, dpi)
    draw = _assert_fitted_text(painter, image)
    assert draw.text != difficulty
    assert draw.text.endswith("…")
    assert draw.font.pixelSize() == 10


@pytest.mark.parametrize("dpr,dpi", SCALES)
@pytest.mark.parametrize("compact", [False, True], ids=["normal", "compact"])
def test_difficulty_icon_path_keeps_size_and_center(app, monkeypatch, compact, dpr, dpi):
    size = 36 if compact else 40
    icon = QPixmap(size, size)
    icon.fill(QColor("#2c6ec9"))
    item = ChartItem(level=LevelInfo(song="Synthetic icon", difficulty="P10"))
    painter, image = _paint_badge(app, monkeypatch, item, compact, dpr, dpi, icon)
    target = QRect(0, 0, size, size)
    target.moveCenter(painter.badge.center())
    assert painter.pixmaps == [(target, icon.cacheKey())]
    assert painter.text_draws == []
    assert painter.backgrounds == []
    pixel = image.pixelColor(round(target.center().x() * dpr), round(target.center().y() * dpr))
    assert pixel == QColor("#2c6ec9")
