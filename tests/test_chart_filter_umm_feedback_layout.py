"""定向回归：本地谱面筛选工具行与 UMM 管理卡片布局。"""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect
from PySide6.QtWidgets import QApplication
import pytest

from adofai_publisher.config import Settings
from adofai_publisher.ui.chart_library import ChartLibraryPage
from adofai_publisher.ui.theme import apply_appearance
from adofai_publisher.ui.umm_page import UmmPage


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path / "isolated-tuf"))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    application = QApplication.instance() or QApplication([])
    apply_appearance({"theme": "dark", "text_scale": 100}, application)
    yield application
    apply_appearance({"theme": "dark", "text_scale": 100}, application)


def _widget_rect(widget, reference) -> QRect:
    return QRect(widget.mapTo(reference, QPoint()), widget.size())


def _show_local_library(page: ChartLibraryPage, app: QApplication) -> None:
    page.show_tab("local")
    page.show()
    app.processEvents()
    page.local_filters_content.layout().activate()
    page._reflow_local_filters()
    page.local_sort_panel.layout().activate()
    app.processEvents()


def _assert_local_tool_row_fits(page: ChartLibraryPage) -> None:
    panel = page.local_sort_panel
    controls = list(page._local_tool_controls)
    rects = [_widget_rect(control, panel) for control in controls]
    for rect in rects:
        assert panel.rect().contains(rect)
    for index, rect in enumerate(rects):
        assert all(not rect.intersects(other) for other in rects[index + 1 :])
    for action in page._local_tool_actions:
        assert action.width() >= action.sizeHint().width()
        assert action.width() <= action.sizeHint().width() + 1


def test_local_filter_row_prioritizes_slider_and_keeps_actions_natural(app):
    page = ChartLibraryPage()
    page.resize(1280, 860)
    _show_local_library(page, app)

    _assert_local_tool_row_fits(page)
    action_width = max(action.width() for action in page._local_tool_actions)
    assert page.local_difficulty_slider.width() > 2 * action_width
    page.close()
    page.deleteLater()
    app.processEvents()


def test_local_filter_row_reflows_with_long_labels_without_clipping(app):
    apply_appearance({"theme": "dark", "text_scale": 200}, app)
    page = ChartLibraryPage()
    page.resize(800, 900)
    _show_local_library(page, app)

    _assert_local_tool_row_fits(page)
    slider_rect = _widget_rect(page.local_difficulty_slider, page.local_sort_panel)
    assert slider_rect.width() >= page.local_filters_content.width() - 32
    page.close()
    page.deleteLater()
    app.processEvents()


def test_umm_manager_actions_share_row_and_result_uses_vacated_space(
    app, tmp_path
):
    page = UmmPage(Settings(tmp_path / "settings.json"))
    page.resize(1100, 800)
    page.show()
    for _ in range(10):
        app.processEvents()

    advanced = _widget_rect(page.manager_advanced_button, page)
    install = _widget_rect(page.install_umm_button, page)
    assert abs(advanced.center().y() - install.center().y()) <= 1
    assert advanced.right() < install.left()

    page._show_message(
        "安装完成",
        r"CheryTools Sonnet 已安装到 C:\SyntheticGame\Mods\CheryTools",
        "ok",
    )
    app.processEvents()
    result = _widget_rect(page.manager_result, page)
    status = _widget_rect(page.manager_status, page)
    action_bottom = max(
        _widget_rect(control, page).bottom()
        for control in (
            page.manager_advanced_button,
            page.install_umm_button,
            page.uninstall_umm_button,
        )
    )
    assert result.top() > action_bottom
    assert result.top() - status.bottom() <= 20
    assert "CheryTools Sonnet" in page.manager_result.text()
    page.close()
    page.deleteLater()
    app.processEvents()
