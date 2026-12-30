"""首页个人谱面快捷入口：独立信号、模块开关与窄屏缩放布局。"""

import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QScrollArea

from adofai_publisher.ui.home_page import HomePage
from adofai_publisher.ui.theme import apply_appearance


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path / "isolated-appdata"))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    application = QApplication.instance() or QApplication([])
    yield application
    apply_appearance({"theme": "dark", "text_scale": 100}, application)


def _rect_in(widget, ancestor):
    return QRect(widget.mapTo(ancestor, QPoint(0, 0)), widget.size())


def test_personal_shortcuts_emit_keys_and_stay_separate_from_recent_imports(app):
    page = HomePage()
    page.resize(960, 640)
    page.set_data(
        local_count=12,
        matched_count=4,
        submitted_count=1,
        collection_count=2,
        recent_records=[],
        recent_charts=[],
    )
    page.show()
    for _ in range(4):
        app.processEvents()

    personal, actions, charts = [], [], []
    page.personalRequested.connect(personal.append)
    page.actionRequested.connect(actions.append)
    page.chartRequested.connect(charts.append)

    page.starred_button.click()
    page.recent_opened_button.setFocus()
    app.processEvents()
    QTest.keyClick(page.recent_opened_button, Qt.Key.Key_Space)
    app.processEvents()

    assert personal == ["starred", "recent"]
    assert actions == []
    assert charts == []
    for button, label in (
        (page.starred_button, "我的星标"),
        (page.recent_opened_button, "最近打开"),
    ):
        assert button.text() == label
        assert not any(char.isdigit() for char in button.text())
        assert button.objectName() == "GhostButton"
        assert not page.charts_card.isAncestorOf(button)
    assert page.starred_button.toolTip()
    assert "最近打开" in page.recent_opened_button.toolTip()
    assert page.recent_charts.item(0).text() == "本地谱面库还是空的"
    assert any(
        label.text() == "最近入库"
        for label in page.charts_card.findChildren(QLabel)
    )
    page.close()
    page.deleteLater()
    app.processEvents()


def test_personal_shortcuts_follow_local_module_switch(app):
    page = HomePage()
    page.show()
    app.processEvents()
    requested = []
    page.personalRequested.connect(requested.append)

    page.set_modules(set(), [])
    app.processEvents()
    for button in (page.starred_button, page.recent_opened_button):
        assert not button.isVisible()
        assert not button.isEnabled()
        button.click()
    assert requested == []

    page.set_modules({"local"}, [])
    app.processEvents()
    for button in (page.starred_button, page.recent_opened_button):
        assert button.isVisible()
        assert button.isEnabled()
    page.starred_button.click()
    assert requested == ["starred"]

    page.set_modules({"online"}, ["online"])
    app.processEvents()
    for button in (page.starred_button, page.recent_opened_button):
        assert not button.isVisible()
        assert not button.isEnabled()
    page.close()
    page.deleteLater()
    app.processEvents()


@pytest.mark.parametrize("theme", ["dark", "light"])
@pytest.mark.parametrize("scale", [100, 125])
@pytest.mark.parametrize("size", [(1280, 860), (960, 640), (600, 640)])
def test_personal_shortcuts_fit_themes_narrow_width_and_enlarged_text(
    app, theme, scale, size
):
    apply_appearance({"theme": theme, "text_scale": scale}, app)
    page = HomePage()
    page.resize(*size)
    page.set_data(
        local_count=12,
        matched_count=4,
        submitted_count=1,
        collection_count=2,
        recent_records=[],
        recent_charts=[],
    )
    page.show()
    for _ in range(5):
        app.processEvents()

    scroll = page.findChild(QScrollArea)
    assert scroll.horizontalScrollBar().maximum() == 0
    hero_rect = page.hero.rect()
    rects = {}
    for button in (page.starred_button, page.recent_opened_button):
        assert button.isVisible() and button.isEnabled()
        assert page.hero.isAncestorOf(button)
        assert button.width() >= button.sizeHint().width()
        assert button.height() >= button.sizeHint().height()
        assert button.contentsRect().width() >= button.fontMetrics().horizontalAdvance(button.text())
        rects[button] = _rect_in(button, page.hero)
        assert hero_rect.contains(rects[button])

    starred_rect = rects[page.starred_button]
    recent_rect = rects[page.recent_opened_button]
    assert not starred_rect.intersects(recent_rect)
    narrow = size[0] < 530 * scale / 100
    if narrow:
        assert recent_rect.top() > starred_rect.bottom()
    else:
        assert recent_rect.left() > starred_rect.right()
        assert recent_rect.top() == starred_rect.top()

    for widget in (
        page.library_heading,
        page.library_summary,
        page.submission_summary,
        page.library_orbit,
        page.resume_draft_button,
        page.new_draft_button,
    ):
        if widget.isVisible():
            other = _rect_in(widget, page.hero)
            assert not starred_rect.intersects(other)
            assert not recent_rect.intersects(other)

    page.close()
    page.deleteLater()
    app.processEvents()
