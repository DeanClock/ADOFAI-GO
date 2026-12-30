"""谱面卡片与详情曲绘动效的离线合成回归。"""

from __future__ import annotations

import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QEvent, QObject, QPointF, QRect, Qt, Signal
from PySide6.QtGui import QColor, QImage, QMouseEvent, QPainter, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QListView,
    QStyleOptionViewItem,
)

from adofai_publisher.models import LevelInfo
from adofai_publisher.ui import chart_library, chart_motion
from adofai_publisher.ui.chart_library import (
    ChartCardDelegate,
    ChartDetailDialog,
    ChartItem,
    ChartLibraryPage,
    ChartListModel,
)
from adofai_publisher.ui.motion import ART_MS, HOVER_MS, PRESS_MS, SELECT_MS
from adofai_publisher.ui.theme import palette


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


class _FakeThumbnailLoader(QObject):
    thumbnailReady = Signal(int)

    def __init__(self, images: dict[int, QPixmap] | None = None) -> None:
        super().__init__()
        self.images = dict(images or {})
        self.loaded = set(self.images)
        self.requested: list[int] = []

    def request(self, tuf_id: int) -> None:
        self.requested.append(int(tuf_id))

    def pixmap(self, tuf_id: int) -> QPixmap | None:
        return self.images.get(int(tuf_id))

    def is_loaded(self, tuf_id: int) -> bool:
        return int(tuf_id) in self.loaded

    def deliver(self, tuf_id: int, pixmap: QPixmap | None) -> None:
        key = int(tuf_id)
        self.loaded.add(key)
        if pixmap is None:
            self.images.pop(key, None)
        else:
            self.images[key] = pixmap
        self.thumbnailReady.emit(key)


def _item(tuf_id: int, song: str | None = None) -> ChartItem:
    return ChartItem(
        level=LevelInfo(
            tuf_id=tuf_id,
            song=song or f"Synthetic {tuf_id}",
            difficulty="P10",
        ),
        source="tuf",
    )


def _pixmap(color: str, size: tuple[int, int] = (80, 44)) -> QPixmap:
    pixmap = QPixmap(*size)
    pixmap.fill(QColor(color))
    return pixmap


def _mouse(
    kind: QEvent.Type,
    x: int,
    y: int,
    button: Qt.MouseButton = Qt.MouseButton.NoButton,
    buttons: Qt.MouseButton = Qt.MouseButton.NoButton,
) -> QMouseEvent:
    point = QPointF(x, y)
    return QMouseEvent(kind, point, point, button, buttons, Qt.KeyboardModifier.NoModifier)


@pytest.fixture
def view_factory(app):
    created: list[QListView] = []

    def make(
        *, compact: bool = False, ids: tuple[int, ...] = (17700, 17701)
    ) -> tuple[ChartListModel, ChartCardDelegate, QListView, chart_motion.CardMotion]:
        model = ChartListModel()
        model.set_items([_item(tuf_id) for tuf_id in ids])
        delegate = ChartCardDelegate()
        delegate.set_compact(compact)
        delegate.set_actions_visible(False)
        view = QListView()
        view.setObjectName("ChartList")
        view.setModel(model)
        view.setItemDelegate(delegate)
        view.setUniformItemSizes(True)
        view.setMouseTracking(True)
        view.resize(620, 280)
        view.show()
        app.processEvents()
        motion = delegate.attach_view(view)
        created.append(view)
        return model, delegate, view, motion

    yield make
    for view in created:
        view.close()
        view.deleteLater()
    app.processEvents()


def _advance_to(motion: chart_motion.CardMotion, row: int, prop: str, fraction: float = 1.0) -> None:
    tween = motion._states[row].tweens[prop]
    motion._advance(tween.started + round(tween.duration * fraction))


def _finish_all(motion: chart_motion.CardMotion) -> None:
    while any(state.tweens for state in motion._states.values()):
        end = max(
            tween.started + tween.duration
            for state in motion._states.values()
            for tween in state.tweens.values()
        )
        motion._advance(end)


def test_card_hover_press_select_transitions_and_stop(view_factory, app, monkeypatch):
    monkeypatch.setattr(chart_motion, "animations_enabled", lambda: True)
    model, _delegate, view, motion = view_factory()
    index = model.index(0, 0)
    center = view.visualRect(index).center()

    assert not motion.timer_active
    QApplication.sendEvent(view.viewport(), _mouse(QEvent.Type.MouseMove, center.x(), center.y()))
    assert motion.timer_active
    assert 0.0 <= motion.visuals(index).hover < 1.0
    _advance_to(motion, 0, "hover", 0.5)
    assert 0.0 < motion.visuals(index).hover < 1.0
    _advance_to(motion, 0, "hover")
    assert motion.visuals(index).hover == pytest.approx(1.0)
    assert not motion.timer_active

    QApplication.sendEvent(
        view.viewport(),
        _mouse(
            QEvent.Type.MouseButtonPress, center.x(), center.y(),
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
        ),
    )
    assert motion.timer_active
    _advance_to(motion, 0, "press", 0.5)
    assert 0.0 < motion.visuals(index).press < 1.0
    _advance_to(motion, 0, "press")
    assert motion.visuals(index).press == pytest.approx(1.0)
    assert 0.0 < motion.visuals(index).selected < 1.0
    assert motion.timer_active
    _advance_to(motion, 0, "select")
    assert motion.visuals(index).selected == pytest.approx(1.0)
    assert not motion.timer_active

    QApplication.sendEvent(
        view.viewport(),
        _mouse(
            QEvent.Type.MouseButtonRelease, center.x(), center.y(),
            Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton,
        ),
    )
    assert motion.timer_active
    _advance_to(motion, 0, "press", 0.5)
    assert 0.0 < motion.visuals(index).press < 1.0
    _advance_to(motion, 0, "press")
    assert motion.visuals(index).press == pytest.approx(0.0)
    assert motion.visuals(index).selected == pytest.approx(1.0)
    assert not motion.timer_active

    QApplication.sendEvent(view.viewport(), QEvent(QEvent.Type.Leave))
    assert motion.timer_active
    _advance_to(motion, 0, "hover")
    assert motion.visuals(index).hover == pytest.approx(0.0)
    assert motion.visuals(index).selected == pytest.approx(1.0)
    assert not motion.timer_active
    assert HOVER_MS == 120 and PRESS_MS == 90 and SELECT_MS == 180


def test_reduced_motion_snaps_immediately_and_stops(view_factory, app, monkeypatch):
    monkeypatch.setattr(chart_motion, "animations_enabled", lambda: False)
    model, _delegate, view, motion = view_factory()
    first = model.index(0, 0)
    center = view.visualRect(first).center()

    QApplication.sendEvent(view.viewport(), _mouse(QEvent.Type.MouseMove, center.x(), center.y()))
    QApplication.sendEvent(
        view.viewport(),
        _mouse(
            QEvent.Type.MouseButtonPress, center.x(), center.y(),
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
        ),
    )
    assert motion.visuals(first).hover == pytest.approx(1.0)
    assert motion.visuals(first).press == pytest.approx(1.0)
    assert not motion.timer_active

    view.selectionModel().select(first, view.selectionModel().SelectionFlag.ClearAndSelect)
    assert motion.visuals(first).selected == pytest.approx(1.0)
    assert not motion.timer_active

    monkeypatch.setattr(chart_motion, "animations_enabled", lambda: True)
    second = model.index(1, 0)
    second_center = view.visualRect(second).center()
    QApplication.sendEvent(
        view.viewport(), _mouse(QEvent.Type.MouseMove, second_center.x(), second_center.y())
    )
    assert motion.timer_active
    monkeypatch.setattr(chart_motion, "animations_enabled", lambda: False)
    assert motion.visuals(second).hover == pytest.approx(1.0)
    assert not motion.timer_active
    assert not any(state.tweens for state in motion._states.values())


def test_hide_discards_pointer_without_querying_tearing_down_view(view_factory, monkeypatch):
    monkeypatch.setattr(chart_motion, "animations_enabled", lambda: True)
    model, _, view, motion = view_factory()
    center = view.visualRect(model.index(0, 0)).center()
    QApplication.sendEvent(view.viewport(), _mouse(QEvent.Type.MouseMove, center.x(), center.y()))
    assert motion.timer_active and motion._hovered == 0
    with monkeypatch.context() as patch:
        patch.setattr(view, "model", lambda: pytest.fail("隐藏时不应再访问模型"))
        motion.eventFilter(view.viewport(), QEvent(QEvent.Type.Hide))
    assert not motion.timer_active and not motion._states and motion._hovered is None


def test_hover_does_not_restart_selected_card_and_deselection_fades(view_factory, monkeypatch):
    monkeypatch.setattr(chart_motion, "animations_enabled", lambda: True)
    model, _, view, motion = view_factory()
    index = model.index(0, 0)
    view.setCurrentIndex(index)
    _finish_all(motion)
    center = view.visualRect(index).center()
    QApplication.sendEvent(view.viewport(), _mouse(QEvent.Type.MouseMove, center.x(), center.y()))
    assert motion.visuals(index).select == 1.0
    QApplication.sendEvent(view.viewport(), QEvent(QEvent.Type.Leave))
    _finish_all(motion)
    view.clearSelection()
    _advance_to(motion, 0, "select", 0.5)
    assert 0 < motion.visuals(index).select < 1
    _finish_all(motion)
    assert not motion.timer_active and motion.visuals(index).select == 0


def test_select_all_large_list_only_animates_visible_rows_and_releases_state(
    view_factory, app, monkeypatch
):
    monkeypatch.setattr(chart_motion, "animations_enabled", lambda: True)
    model, _delegate, view, motion = view_factory(ids=tuple(range(1, 5001)))
    view.setSelectionMode(QListView.SelectionMode.ExtendedSelection)
    view.selectAll()
    app.processEvents()
    assert 0 < len(motion._states) <= 8
    assert motion.timer_active
    started = time.monotonic()
    while motion.timer_active and time.monotonic() - started < 1.0:
        QTest.qWait(10)
    assert not motion.timer_active
    assert time.monotonic() - started < 0.8
    assert motion._states == {}
    assert view.selectionModel().selectedRows()

    view.scrollTo(model.index(4999, 0), view.ScrollHint.PositionAtBottom)
    app.processEvents()
    view.viewport().repaint()
    assert motion.visuals(model.index(4999, 0)).selected == pytest.approx(1.0)
    assert motion._states == {}
    assert not motion.timer_active


def _render(delegate: ChartCardDelegate, model: ChartListModel, index) -> QImage:
    height = delegate.sizeHint(QStyleOptionViewItem(), index).height()
    image = QImage(600, height, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(QColor("#000000"))
    option = QStyleOptionViewItem()
    option.rect = QRect(0, 0, 600, height)
    painter = QPainter(image)
    try:
        delegate.paint(painter, option, index)
    finally:
        painter.end()
    return image


def _signature(image: QImage) -> tuple[int, ...]:
    return tuple(
        image.pixel(x, y)
        for y in range(0, image.height(), 3)
        for x in range(0, image.width(), 3)
    )


@pytest.mark.parametrize("theme", ["dark", "light"])
@pytest.mark.parametrize("compact", [False, True], ids=["standard", "compact"])
def test_card_paint_reflects_all_feedback_states(
    view_factory, app, monkeypatch, theme, compact
):
    monkeypatch.setattr(chart_motion, "animations_enabled", lambda: False)
    model, delegate, view, motion = view_factory(compact=compact)
    delegate.set_theme(theme)
    index = model.index(0, 0)
    center = view.visualRect(index).center()

    rest = _render(delegate, model, index)
    QApplication.sendEvent(view.viewport(), _mouse(QEvent.Type.MouseMove, center.x(), center.y()))
    hover = _render(delegate, model, index)
    QApplication.sendEvent(
        view.viewport(),
        _mouse(
            QEvent.Type.MouseButtonPress, center.x(), center.y(),
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
        ),
    )
    pressed = _render(delegate, model, index)
    QApplication.sendEvent(
        view.viewport(),
        _mouse(
            QEvent.Type.MouseButtonRelease, center.x(), center.y(),
            Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton,
        ),
    )
    QApplication.sendEvent(view.viewport(), QEvent(QEvent.Type.Leave))
    selected = _render(delegate, model, index)
    assert motion.visuals(index).select == pytest.approx(1.0)
    assert len({_signature(rest), _signature(hover), _signature(pressed), _signature(selected)}) == 4

    card = delegate._card_rect(QRect(0, 0, 600, rest.height()))
    sample = (card.right() - 30, card.bottom() - 12)
    colors = palette(theme)
    assert rest.pixelColor(*sample) == QColor(colors["card"])
    assert hover.pixelColor(*sample) == QColor(colors["card_hover"])
    assert pressed.pixelColor(*sample) != hover.pixelColor(*sample)


@pytest.mark.parametrize("compact", [False, True], ids=["standard", "compact"])
def test_card_hover_blends_progress_before_settling(
    view_factory, app, monkeypatch, compact
):
    monkeypatch.setattr(chart_motion, "animations_enabled", lambda: True)
    model, delegate, view, motion = view_factory(compact=compact)
    index = model.index(0, 0)
    center = view.visualRect(index).center()
    rest = _render(delegate, model, index)

    QApplication.sendEvent(view.viewport(), _mouse(QEvent.Type.MouseMove, center.x(), center.y()))
    _advance_to(motion, 0, "hover", 0.5)
    midway = _render(delegate, model, index)
    _advance_to(motion, 0, "hover")
    hover = _render(delegate, model, index)
    assert _signature(midway) != _signature(rest)
    assert _signature(midway) != _signature(hover)


def test_default_cover_requests_stay_off_and_library_wires_motion(app, monkeypatch, view_factory):
    monkeypatch.setattr(chart_motion, "animations_enabled", lambda: True)
    model, delegate, view, motion = view_factory()
    loader = _FakeThumbnailLoader()
    delegate.set_thumbnail_loader(loader)
    center = view.visualRect(model.index(0, 0)).center()
    QApplication.sendEvent(view.viewport(), _mouse(QEvent.Type.MouseMove, center.x(), center.y()))
    _render(delegate, model, model.index(0, 0))
    assert delegate.show_thumbnails is False
    assert loader.requested == []
    _finish_all(motion)

    page = ChartLibraryPage()
    try:
        assert isinstance(page.online_delegate.motion, chart_motion.CardMotion)
        assert isinstance(page.local_delegate.motion, chart_motion.CardMotion)
        assert page.online_delegate.show_thumbnails is False
        assert page.local_delegate.show_thumbnails is False
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()


def _dialog(item: ChartItem, loader: _FakeThumbnailLoader) -> ChartDetailDialog:
    return ChartDetailDialog(item, {}, [], None, thumbnail_loader=loader)


def _close_dialog(app: QApplication, dialog: ChartDetailDialog) -> None:
    dialog.close()
    dialog.deleteLater()
    app.processEvents()


def test_cover_loading_placeholder_fades_in_when_ready(app, monkeypatch):
    monkeypatch.setattr(chart_library, "animations_enabled", lambda: True)
    loader = _FakeThumbnailLoader()
    dialog = _dialog(_item(17700), loader)
    try:
        dialog.show()
        app.processEvents()
        cover = dialog._cover_view
        assert cover.placeholder_text() == "加载中…"
        assert cover.pixmap() is None
        assert not cover.art_animation_active

        loader.deliver(17700, _pixmap("#e02020"))
        app.processEvents()
        assert cover.pixmap() is not None
        assert cover.placeholder_text() == ""
        assert cover.art_animation_active
        assert cover.cover_opacity < 0.1

        animation = cover._art_animation
        animation.setCurrentTime(ART_MS // 4)
        app.processEvents()
        midway = cover.cover_opacity
        assert 0.0 < midway < 1.0
        mid_center = cover.grab().toImage().pixelColor(30, 30)
        animation.setCurrentTime(ART_MS)
        app.processEvents()
        final_center = cover.grab().toImage().pixelColor(30, 30)
        assert cover.cover_opacity == pytest.approx(1.0)
        assert not cover.art_animation_active
        assert mid_center != final_center
        assert final_center.red() > 180 and final_center.green() < 80
    finally:
        _close_dialog(app, dialog)


def test_cover_motion_handles_cached_reduced_hidden_and_missing(app, monkeypatch):
    cached = _pixmap("#20a020")
    cached_loader = _FakeThumbnailLoader({17700: cached})
    monkeypatch.setattr(chart_library, "animations_enabled", lambda: True)
    cached_dialog = _dialog(_item(17700), cached_loader)
    try:
        cached_dialog.show()
        app.processEvents()
        assert cached_dialog._cover_view.pixmap() is cached
        assert cached_dialog._cover_view.cover_opacity == pytest.approx(1.0)
        assert not cached_dialog._cover_view.art_animation_active
    finally:
        _close_dialog(app, cached_dialog)

    loader = _FakeThumbnailLoader()
    dialog = _dialog(_item(17701), loader)
    try:
        dialog.show()
        app.processEvents()
        cover = dialog._cover_view
        loader.deliver(17701, _pixmap("#2040e0"))
        app.processEvents()
        assert cover.art_animation_active
        monkeypatch.setattr(chart_library, "animations_enabled", lambda: False)
        cover.grab()
        app.processEvents()
        assert not cover.art_animation_active
        assert cover.cover_opacity == pytest.approx(1.0)

        monkeypatch.setattr(chart_library, "animations_enabled", lambda: True)
        loader.deliver(17701, _pixmap("#e02020"))
        cover.set_placeholder("加载中…")
        loader.deliver(17701, _pixmap("#e02020"))
        app.processEvents()
        assert cover.art_animation_active
        dialog.hide()
        app.processEvents()
        assert not cover.art_animation_active
        assert cover.cover_opacity == pytest.approx(1.0)

        loader.deliver(17701, None)
        dialog.show()
        app.processEvents()
        assert cover.pixmap() is None
        assert cover.placeholder_text() == "无曲绘"
        assert not cover.art_animation_active
    finally:
        _close_dialog(app, dialog)
