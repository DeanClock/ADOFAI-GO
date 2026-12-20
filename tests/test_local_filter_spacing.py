"""本地筛选换行后，按当前行数分配高度，剩余空间归列表。"""

import pytest
from PySide6.QtCore import QPoint, QRect
from PySide6.QtWidgets import QApplication

from adofai_publisher.models import LevelInfo
from adofai_publisher.ui.chart_library import ChartItem, ChartLibraryPage
from adofai_publisher.ui.theme import apply_appearance


@pytest.mark.parametrize("theme", ["dark", "light"])
@pytest.mark.parametrize("scale", [100, 125])
def test_local_filter_spacing_after_wrap(theme, scale):
    app = QApplication.instance() or QApplication([])
    apply_appearance({"theme": theme, "text_scale": scale}, app)
    page = ChartLibraryPage()

    def expand(width, height):
        page.resize(width, height)
        page.local_filters_button.setChecked(True)
        for _ in range(6):
            app.processEvents()
        assert page.local_filters_area.isVisible()
        panel = page.local_sort_panel
        rects = [control.geometry() for control in page._local_tool_controls]
        for i, rect in enumerate(rects):
            assert panel.rect().contains(rect)
            assert not any(rect.intersects(other) for other in rects[:i])
        for action in page._local_tool_actions:
            assert action.width() >= action.sizeHint().width()
        return panel.height(), page.local_list.viewport().height()

    try:
        page.resize(1280, 860)
        page.show()
        page.local_button.click()
        page.local_model.set_items([
            ChartItem(level=LevelInfo(tuf_id=i, song=f"合成谱面 {i}"), source="local")
            for i in range(1, 9)
        ])
        page._show_empty(page.local_list, page.local_empty, False)
        slider = page.local_difficulty_slider
        for size in [(1280, 860), (960, 640), (1920, 1080)]:
            baseline = expand(*size)
            expand(720, 860)
            assert page.local_sort_combo.y() > slider.geometry().bottom()
            assert page.local_filters_area.verticalScrollBar().maximum() == 0
            assert expand(*size) == baseline
            assert baseline[0] <= (60 if scale == 100 else 73)
            if scale == 100:
                assert 10 <= page.local_order_button.y() <= 12
            for action in page._local_tool_actions:
                assert abs(action.geometry().center().y() - slider.geometry().center().y()) <= 1

        expand(480, 640)
        area = page.local_filters_area
        bar = area.verticalScrollBar()
        assert bar.maximum() > 0
        bar.setValue(bar.maximum())
        app.processEvents()
        reset = page.local_reset_button
        reset_rect = QRect(reset.mapTo(area.viewport(), QPoint()), reset.size())
        assert area.viewport().rect().contains(reset_rect)
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()
        apply_appearance({"theme": "dark", "text_scale": 100}, app)
