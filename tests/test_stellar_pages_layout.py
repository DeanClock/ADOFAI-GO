"""星轨页面布局回归；只使用临时设置和合成文本。"""

import pytest
from PySide6.QtCore import QPoint, QRect
from PySide6.QtWidgets import QApplication, QBoxLayout, QFormLayout

from adofai_publisher.config import Settings
from adofai_publisher.models import Draft
from adofai_publisher.ui.pages import HistoryPage, PreviewPage, SettingsPage, WorkspacePage
from adofai_publisher.ui.theme import active_theme, apply_appearance, text_scale


@pytest.fixture(params=[(theme, scale, size) for theme in ("dark", "light")
                        for scale in (100, 125) for size in ((1280, 860), (960, 640))])
def layout_context(request, tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path / "isolated-profile"))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    previous = {"theme": active_theme(), "text_scale": text_scale(),
                "reduce_motion": getattr(app, "_adofai_reduce_motion", False)}
    theme, scale, size = request.param
    apply_appearance({"theme": theme, "text_scale": scale, "reduce_motion": True}, app)
    yield app, Settings(tmp_path / "settings.json"), size, scale
    apply_appearance(previous, app)
    app.processEvents()


def _settle(app):
    for _ in range(4):
        app.processEvents()


def _rect(widget, parent):
    return QRect(widget.mapTo(parent, QPoint()), widget.size())


def _reachable(app, area, widget):
    area.ensureWidgetVisible(widget, 0, 0)
    _settle(app)
    assert _rect(widget, area.viewport()).intersects(area.viewport().rect())


def test_video_grid_and_performance_fit_after_round_trip(layout_context):
    app, settings, size, scale = layout_context
    page = WorkspacePage(settings)
    try:
        page.resize(*size)
        page.show()
        _settle(app)
        for width in (size[0], 680, size[0]):
            page.resize(width, size[1])
            _settle(app)
            narrow = page.stack_scroll.viewport().width() < max(900, 8 * scale)
            first = _rect(page.video_card, page.step_two)
            second = _rect(page.cover_card, page.step_two)
            if narrow:
                assert first.left() == second.left() and first.right() == second.right()
                assert second.top() > first.bottom()
            else:
                assert first.top() == second.top() and first.bottom() == second.bottom()
            assert page.stack_inner.minimumSizeHint().width() <= page.stack_scroll.viewport().width()
        page.set_recent([{"id": str(i), "song": "合成超长曲名" * 30} for i in range(4)])
        _settle(app)
        assert page.stack_inner.minimumSizeHint().width() <= page.stack_scroll.viewport().width()
        assert page.recent_scroll.verticalScrollBar().maximum() > 0
        _reachable(app, page.recent_scroll, page.recent_box.itemAt(3).widget())
        page.set_recent([])
        assert page.recent_card.isHidden()
        page.open_stage("performance")
        _settle(app)
        assert page.stack_scroll.horizontalScrollBar().maximum() == 0
        _reachable(app, page.stack_scroll, page.feeling_input)
    finally:
        page.close()
        page.deleteLater()
        _settle(app)


def test_independent_preview_body_scrolls_without_growing_cards(layout_context):
    app, settings, size, _scale = layout_context
    page = PreviewPage(settings)
    try:
        page.resize(*size)
        page.show()
        preview = page.copy_preview
        page.refresh(Draft(title="合成标题", description="短简介"))
        _settle(app)
        baseline = preview.details_scroll.height()
        page.refresh(Draft(title="合成标题", description="\n".join(f"合成简介第{i}行" for i in range(120))))
        _settle(app)
        assert preview.details_scroll.height() == baseline
        scroll = preview.details_scroll.verticalScrollBar()
        assert scroll.maximum() > 0
        scroll.setValue(scroll.maximum())
        assert scroll.value() == scroll.maximum()
        positions = [preview.columns.getItemPosition(preview.columns.indexOf(card))[:2]
                     for card in (preview.bili_card, preview.tuf_card)]
        left = _rect(preview.bili_card, preview)
        right = _rect(preview.tuf_card, preview)
        if positions[1][0]:
            assert left.left() == right.left() and left.right() == right.right()
            assert right.top() > left.bottom()
        else:
            assert left.top() == right.top() and left.bottom() == right.bottom()
    finally:
        page.close()
        page.deleteLater()
        _settle(app)


def test_history_overflow_and_last_record_remain_reachable(layout_context):
    app, _settings, size, scale = layout_context
    page = HistoryPage()
    try:
        page.resize(*size)
        page.show()
        page.set_records([{"id": str(i), "song": f"合成谱面{i}", "status": "draft"} for i in range(120)])
        _settle(app)
        compact = page.history_scroll.viewport().width() < max(900, 8 * scale)
        assert page.history_columns.direction() == (QBoxLayout.Direction.TopToBottom if compact else QBoxLayout.Direction.LeftToRight)
        assert page.detail_card.isVisible()
        page.table.selectRow(119)
        page.table.scrollToBottom()
        _settle(app)
        assert "合成谱面119" in page.detail_text.toPlainText()
        _reachable(app, page.history_scroll, page.detail_load_button)
        assert page.history_scroll.horizontalScrollBar().maximum() == 0
    finally:
        page.close()
        page.deleteLater()
        _settle(app)


def test_settings_forms_and_snippet_capacity_follow_scale(layout_context):
    app, settings, size, scale = layout_context
    page = SettingsPage(settings)
    try:
        page.resize(*size)
        page.show()
        for tab in page._settings_groups:
            page.show_tab(tab)
            _settle(app)
            assert page._scroll_area.widget().minimumSizeHint().width() <= page._scroll_area.viewport().width(), tab
            assert page._scroll_area.horizontalScrollBar().maximum() == 0
        page.show_tab("publishing")
        _settle(app)
        baseline = page.snippet_table.height()
        page._snippets = [{"group": "通用", "text": f"合成词条{i}"} for i in range(120)]
        page._refresh_snippet_table()
        _settle(app)
        assert page.snippet_table.height() == baseline == round(208 * scale / 100)
        page.snippet_table.selectRow(119)
        page.snippet_table.scrollToBottom()
        _reachable(app, page._scroll_area, page.snippet_edit_button)
        compact = page._scroll_area.viewport().width() < max(900, 8 * scale)
        assert all(form.rowWrapPolicy() == (QFormLayout.RowWrapPolicy.WrapAllRows if compact else QFormLayout.RowWrapPolicy.WrapLongRows)
                   for form in page.findChildren(QFormLayout))
    finally:
        page.close()
        page.deleteLater()
        _settle(app)
