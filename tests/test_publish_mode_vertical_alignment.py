"""发布方式行的垂直居中与上下留白几何回归。"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("ADOFAI_NO_AUTOLOGIN", "1")

import pytest
from PySide6.QtCore import QPoint, QRect
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget

from adofai_publisher.config import Settings
from adofai_publisher.main import _load_fonts
from adofai_publisher.ui.main_window import MainWindow
from adofai_publisher.ui.pages import WorkspacePage, _CenteredFlowLayout
from adofai_publisher.ui.theme import active_theme, apply_appearance


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path / "isolated-profile"))
    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    _load_fonts()
    return app


@pytest.fixture
def appearance(app):
    original_font = app.font()
    original_theme = active_theme()
    yield app
    apply_appearance(
        {"theme": original_theme, "text_scale": 100, "reduce_motion": False},
        app,
    )
    app.setFont(original_font)
    app.processEvents()


def _mapped_rect(widget, ancestor):
    return QRect(widget.mapTo(ancestor, QPoint()), widget.size())


def _group_rows(widgets, page):
    rows = []
    for widget in widgets:
        rect = _mapped_rect(widget, page)
        center_y = rect.center().y()
        for row in rows:
            if abs(center_y - row[0][1].center().y()) <= 1:
                row.append((widget, rect))
                break
        else:
            rows.append([(widget, rect)])
    return rows


def _assert_publish_mode_geometry(
    page, *, scrolls=None, wraps=None, check_horizontal=True
):
    layout = page.step_one.layout()
    assert isinstance(layout, _CenteredFlowLayout)
    margins = layout.contentsMargins()
    assert (margins.top(), margins.bottom()) == (6, 6)
    if scrolls is not None:
        assert page._scrolling_stage_header is scrolls

    widgets = [
        layout.itemAt(index).widget()
        for index in range(layout.count())
        if layout.itemAt(index).widget() is not None
    ]
    rows = _group_rows(widgets, page)
    if wraps is not None:
        assert len(rows) > 1 if wraps else len(rows) == 1

    for row in rows:
        centers = [rect.center().y() for _widget, rect in row]
        assert max(centers) - min(centers) <= 1

    rects = [_mapped_rect(widget, page) for widget in widgets]
    step_rect = _mapped_rect(page.step_one, page)
    top_padding = min(rect.top() for rect in rects) - step_rect.top()
    bottom_padding = step_rect.bottom() - max(rect.bottom() for rect in rects)
    assert abs(top_padding - bottom_padding) <= 1

    if check_horizontal:
        content_center = page.step_two.mapTo(
            page, QPoint(page.step_two.width() // 2, 0)
        ).x()
        for row in rows:
            left = min(rect.left() for _widget, rect in row)
            right = max(rect.right() for _widget, rect in row)
            assert abs((left + right) // 2 - content_center) <= 2

    for widget in widgets:
        minimum = widget.minimumSizeHint()
        assert widget.width() >= minimum.width(), widget.text()
        assert widget.height() >= minimum.height(), widget.text()


@pytest.mark.parametrize(
    ("width", "height", "scale", "scrolls"),
    (
        (1280, 720, 100, False),
        (1280, 500, 100, True),
        (800, 720, 100, True),
        (520, 720, 100, True),
        (1280, 720, 200, False),
        (800, 720, 200, True),
        (520, 720, 200, True),
    ),
)
def test_publish_mode_vertical_alignment_across_widths_and_text_scales(
    appearance, tmp_path, width, height, scale, scrolls
):
    app = appearance
    apply_appearance(
        {"theme": active_theme(), "text_scale": scale, "reduce_motion": False},
        app,
    )
    page = WorkspacePage(Settings(tmp_path / f"settings-{width}-{scale}.json"))
    try:
        page.resize(width, height)
        page.show()
        app.processEvents()
        page._adapt_layout()
        app.processEvents()
        layout = page.step_one.layout()
        # 换行取决于实际字体度量；正式字体加载前后不能共用固定宽度断言。
        margins = layout.contentsMargins()
        available_width = layout.geometry().width() - margins.left() - margins.right()
        single_row_width = sum(layout.itemAt(i).sizeHint().width() for i in range(5))
        single_row_width += 3 * 10 + round(80 * scale / 100)
        wraps = single_row_width > available_width + 1
        _assert_publish_mode_geometry(page, scrolls=scrolls, wraps=wraps)
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()


def test_centered_flow_redistributes_extra_height_symmetrically(appearance):
    app = appearance
    host = QWidget()
    layout = _CenteredFlowLayout(host, h_spacing=10, v_spacing=6)
    layout.setContentsMargins(7, 6, 7, 6)
    label = QLabel("发布方式")
    button = QPushButton("仅 B 站")
    layout.addWidget(label)
    layout.addWidget(button)

    natural_height = layout.heightForWidth(220)
    host.setFixedSize(220, natural_height + 22)
    host.show()
    app.processEvents()

    label_rect = _mapped_rect(label, host)
    button_rect = _mapped_rect(button, host)
    assert abs(label_rect.center().y() - button_rect.center().y()) <= 1
    top_padding = min(label_rect.top(), button_rect.top())
    bottom_padding = host.height() - max(label_rect.bottom(), button_rect.bottom()) - 1
    assert abs(top_padding - bottom_padding) <= 1
    host.close()
    host.deleteLater()
    app.processEvents()


@pytest.mark.parametrize("theme", ("dark", "light"))
@pytest.mark.parametrize("scale", (100, 125, 200))
@pytest.mark.parametrize("size", ((1280, 860), (960, 640)))
def test_publish_mode_groups_have_space_or_separate_rows(
    appearance, tmp_path, theme, scale, size
):
    app = appearance
    apply_appearance({"theme": theme, "text_scale": scale, "reduce_motion": True}, app)
    page = WorkspacePage(Settings(tmp_path / "settings.json"))
    try:
        page.resize(*size)
        page.show()
        app.processEvents()
        page._adapt_layout()
        app.processEvents()
        _assert_publish_mode_geometry(page)
        modes = [_mapped_rect(button, page) for button in (
            page.mode_dual_button, page.mode_bili_button
        )]
        actions = [_mapped_rect(button, page) for button in (
            page.resume_draft_button, page.recent_entries_button
        )]
        if abs(modes[-1].center().y() - actions[0].center().y()) <= 1:
            assert actions[0].left() - modes[-1].right() - 1 >= round(80 * scale / 100)
        else:
            assert actions[0].top() > max(rect.bottom() for rect in modes)
        # 常用操作仍作为完整一组换行，保持原有组内间距。
        assert abs(actions[0].center().y() - actions[1].center().y()) <= 1
        assert actions[1].left() - actions[0].right() - 1 == 10
        assert page.stack_scroll.horizontalScrollBar().maximum() == 0
        assert page.back_button.size() == page.next_button.size()
        if size == (960, 640):
            # 组间距计入窄窗适配，恢复宽度后仍重新计算布局。
            page.resize(1280, 860)
            app.processEvents()
            page._adapt_layout()
            app.processEvents()
            _assert_publish_mode_geometry(page)
            page.resize(*size)
            app.processEvents()
            page._adapt_layout()
            app.processEvents()
            _assert_publish_mode_geometry(page)
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()


@pytest.mark.parametrize("scale", (100, 200))
def test_publish_mode_alignment_in_complete_main_window(
    appearance, tmp_path, monkeypatch, scale
):
    app = appearance
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path / f"main-{scale}"))
    settings = Settings(tmp_path / f"main-settings-{scale}.json")
    settings.set("text_scale", scale)
    settings.set("auto_check_updates", False)
    window = MainWindow(settings)
    try:
        window.resize(1280, 860)
        window.open_page("workspace", stage="video")
        window.show()
        window._apply_theme()
        app.processEvents()
        window.resize(1100, 720)
        app.processEvents()
        page = window.workspace
        _assert_publish_mode_geometry(page)
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()
