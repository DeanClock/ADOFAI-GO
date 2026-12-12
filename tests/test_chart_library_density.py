"""谱面库紧凑布局回归：使用离屏主窗口与隔离的合成资料。"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QPoint, QRect
from PySide6.QtWidgets import QApplication, QFrame, QStyleOptionViewItem

from adofai_publisher.config import Settings
from adofai_publisher.models import LevelInfo
from adofai_publisher.ui.chart_library import ChartItem
from adofai_publisher.ui.main_window import MainWindow
from adofai_publisher.ui.theme import apply_appearance


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def library_window(tmp_path, monkeypatch, app):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path / "isolated-tuf"))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    # MainWindow 仅用于验证真实主窗口纵向空间；不触发网络或游戏检查。
    monkeypatch.setattr(MainWindow, "_ensure_online_browse", lambda self: None)
    monkeypatch.setattr(MainWindow, "_enforce_window_visible", lambda self: None)
    monkeypatch.setattr(
        "adofai_publisher.ui.umm_page.UmmPage.refresh", lambda self: None
    )
    apply_appearance({"theme": "dark", "text_scale": 100}, app)

    settings = Settings(tmp_path / "settings.json")
    settings.set("auto_check_updates", False)
    window = MainWindow(settings)
    window.show()
    # offscreen 的虚拟屏幕只有 800×800；手动设置默认工作台尺寸，避免屏幕模拟
    # 将目标 1280×860 布局裁小。
    window.resize(1280, 860)
    window.open_page("library")
    app.processEvents()
    window.library.online_model.set_items(
        [
            ChartItem(
                level=LevelInfo(
                    tuf_id=900_000 + index,
                    song=f"合成测试谱面 {index}",
                    difficulty="P10",
                    artist="合成曲师",
                    charter="合成谱师",
                    bpm=150,
                    duration_ms=120_000,
                    tilecount=420,
                    tags=[{"name": "合成标签", "color": "#56a7d8"}],
                )
            )
            for index in range(8)
        ]
    )
    window.library.local_model.set_items(
        [
            ChartItem(
                level=LevelInfo(
                    tuf_id=910_000 + index,
                    song=f"合成本地谱面 {index}",
                    difficulty="P10",
                    artist="合成曲师",
                    charter="合成谱师",
                    bpm=150,
                    duration_ms=120_000,
                    tilecount=420,
                    tags=[{"name": "合成标签", "color": "#56a7d8"}],
                ),
                source="local",
                downloaded=True,
            )
            for index in range(8)
        ]
    )
    window.library._show_empty(
        window.library.local_list, window.library.local_empty, False
    )
    app.processEvents()
    yield window
    window.close()
    window.deleteLater()
    app.processEvents()
    apply_appearance({"theme": "dark", "text_scale": 100}, app)


def _complete_visible_rows(view) -> list[int]:
    viewport = view.viewport().rect()
    return [
        row
        for row in range(view.model().rowCount())
        if viewport.contains(view.visualRect(view.model().index(row, 0)))
    ]


def _prepare_local_default_layout(window) -> None:
    library = window.library
    library.show_tab("local")
    window.centralWidget().layout().activate()
    library.stack.widget(1).layout().activate()
    library.local_filters_content.layout().activate()
    library._reflow_local_filters()
    library.stack.widget(1).layout().activate()
    library.local_list.doItemsLayout()
    library.local_list.viewport().update()
    QApplication.processEvents()


def _vertical_gap(reference, upper, lower) -> int:
    upper_bottom = upper.mapTo(reference, QPoint()).y() + upper.height() - 1
    lower_top = lower.mapTo(reference, QPoint()).y()
    return lower_top - upper_bottom - 1


def test_default_main_window_shows_at_least_four_complete_online_charts(library_window):
    window = library_window
    library = window.library
    view = library.online_list
    view.doItemsLayout()
    window.centralWidget().layout().activate()
    view.viewport().update()
    QApplication.processEvents()

    row_height = library.online_delegate.sizeHint(
        QStyleOptionViewItem(), library.online_model.index(0, 0)
    ).height()
    visible_rows = _complete_visible_rows(view)
    assert window.size().width() == 1280
    assert window.size().height() == 860
    assert view.viewport().height() >= 4 * row_height, (
        f"viewport={view.viewport().height()}px, card={row_height}px, "
        f"full cards={len(visible_rows)}"
    )
    assert len(visible_rows) >= 4


def test_local_filter_rows_are_compact_and_increase_list_viewport(library_window):
    window = library_window
    _prepare_local_default_layout(window)
    library = window.library

    search = library.local_search
    status_row = library.local_filter_combo
    tool_panel = library.local_sort_panel
    assert 4 <= _vertical_gap(library, search, status_row) <= 6
    assert 4 <= _vertical_gap(library, status_row, tool_panel) <= 6
    assert not QRect(
        search.mapTo(library, QPoint()), search.size()
    ).intersects(QRect(status_row.mapTo(library, QPoint()), status_row.size()))
    assert not QRect(
        status_row.mapTo(library, QPoint()), status_row.size()
    ).intersects(QRect(tool_panel.mapTo(library, QPoint()), tool_panel.size()))

    margins = tool_panel.layout().contentsMargins()
    assert 4 <= margins.top() <= 6
    assert 4 <= margins.bottom() <= 6
    for control in (
        library.local_difficulty_slider,
        library.local_sort_combo,
        library.local_order_button,
        library.local_random_button,
        library.queue_button,
    ):
        control_rect = QRect(control.mapTo(tool_panel, QPoint()), control.size())
        assert tool_panel.rect().contains(control_rect)

    row_height = library.local_delegate.sizeHint(
        QStyleOptionViewItem(), library.local_model.index(0, 0)
    ).height()
    # 修改前同尺寸主窗口的本地列表视口为 398px；收紧后须完整容纳四张卡片。
    assert library.local_list.viewport().height() >= 4 * row_height


def test_default_main_window_shows_at_least_four_complete_local_charts(library_window):
    window = library_window
    _prepare_local_default_layout(window)
    library = window.library
    view = library.local_list

    row_height = library.local_delegate.sizeHint(
        QStyleOptionViewItem(), library.local_model.index(0, 0)
    ).height()
    visible_rows = _complete_visible_rows(view)
    assert view.viewport().height() >= 4 * row_height, (
        f"viewport={view.viewport().height()}px, card={row_height}px, "
        f"full cards={len(visible_rows)}"
    )
    assert len(visible_rows) >= 4


def test_card_height_scales_with_large_text_and_action_targets_stay_inside(library_window):
    window = library_window
    app = QApplication.instance()
    apply_appearance({"theme": "dark", "text_scale": 200}, app)
    app.processEvents()

    library = window.library
    view = library.online_list
    view.doItemsLayout()
    index = library.online_model.index(0, 0)
    option = QStyleOptionViewItem()
    option.rect = view.visualRect(index)
    card_height = library.online_delegate.sizeHint(option, index).height()
    assert card_height == 220
    assert option.rect.height() == card_height

    item = index.data(library.online_model.ItemRole)
    download_rect, detail_rect = library.online_delegate._action_rects(option.rect, item)
    assert option.rect.contains(download_rect)
    assert option.rect.contains(detail_rect)


@pytest.mark.parametrize("scale", [100, 200])
def test_online_filters_reflow_without_overlap_at_narrow_window(library_window, app, scale):
    window = library_window
    window.resize(960, 640)
    apply_appearance({"theme": "dark", "text_scale": scale}, app)
    QApplication.processEvents()
    library = window.library
    filter_grid, controls, _wide_columns, _compact_columns = library._responsive_grids[0]
    rects = [
        QRect(control.mapTo(library, QPoint()), control.size())
        for control in controls
        if control.isVisible()
    ]

    assert library.width() < 900
    assert all(rect.left() >= 0 and rect.right() < library.width() for rect in rects)
    overlaps = [
        (rect, other)
        for index, rect in enumerate(rects)
        for other in rects[index + 1 :]
        if rect.intersects(other)
    ]
    assert not overlaps, {
        "overlaps": overlaps,
        "window": window.size(),
        "page": library.size(),
        "filter": library.stack.widget(0).findChild(QFrame, "FilterPanel").size(),
        "grid": filter_grid.geometry(),
    }
    # 列数按当前字号下的真实控件宽度计算；窄窗允许多排而不压缩标签。
    positions = [filter_grid.getItemPosition(filter_grid.indexOf(control))
                 for control in controls]
    columns = max(column for _, column, _, _ in positions) + 1
    assert max(row for row, _, _, _ in positions) + 1 == (len(controls) + columns - 1) // columns
