"""全应用规范化：可变列表容量、字号断点和窄窗详情可达性。"""

import pytest
from PySide6.QtCore import Qt, QPoint
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QBoxLayout, QLabel, QPushButton

from adofai_publisher.config import Settings
from adofai_publisher.models import LevelInfo
from adofai_publisher.ui.home_page import HomePage
from adofai_publisher.ui.umm_page import UmmPage
from adofai_publisher.ui.chart_library import ChartDetailDialog, ChartItem
from adofai_publisher.ui.theme import apply_appearance


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    monkeypatch.setenv("ADOFAI_THUMBNAILS", "0")
    application = QApplication.instance() or QApplication([])
    yield application
    apply_appearance({"theme": "dark", "text_scale": 100}, application)


@pytest.mark.parametrize("theme", ["dark", "light"])
@pytest.mark.parametrize("scale", [100, 125])
@pytest.mark.parametrize("size", [(1280, 860), (960, 640)])
def test_lists_keep_capacity_and_actions_outside_overflow(app, tmp_path, theme, scale, size):
    apply_appearance({"theme": theme, "text_scale": scale}, app)
    home = HomePage()
    mods = UmmPage(Settings(tmp_path / "settings.json"))
    for page in (home, mods):
        page.resize(*size)
        page.show()
    for _ in range(10):
        app.processEvents()
    before = (mods.mods_card.height(), mods.tools_viewport.height())
    for index in range(60):
        mods._add_mod_row(index, {"id": str(index), "display_name": f"合成模组 {index}", "installed": True})
        mods.tools_list.addWidget(QLabel(f"在线资源 {index}"))
    for _ in range(8):
        app.processEvents()
    assert (mods.mods_card.height(), mods.tools_viewport.height()) == before
    assert mods.mods_viewport.verticalScrollBar().maximum() > 0
    mods.show_tab(1)
    for _ in range(8):
        app.processEvents()
    assert mods.tools_viewport.verticalScrollBar().maximum() > 0
    mods.mods_viewport.verticalScrollBar().setValue(mods.mods_viewport.verticalScrollBar().maximum())
    assert mods.mods_card.install_button.isEnabled()
    assert not mods.mods_viewport.isAncestorOf(mods.mods_card.install_button)
    assert home.recent_records.height() == round(210 * scale / 100)
    assert home.recent_records.height() == home.recent_charts.height()
    for page in (home, mods):
        page.close()
        page.deleteLater()
    app.processEvents()


def test_font_change_reflows_without_window_resize(app, tmp_path):
    apply_appearance({"theme": "dark", "text_scale": 100}, app)
    page = UmmPage(Settings(tmp_path / "settings.json"))
    page.resize(1000, 800)
    page.show()
    app.processEvents()
    assert page._adaptive_layouts[0].direction() == QBoxLayout.Direction.LeftToRight
    apply_appearance({"theme": "light", "text_scale": 125}, app)
    app.processEvents()
    assert page._adaptive_layouts[0].direction() == QBoxLayout.Direction.TopToBottom
    assert page.mods_viewport.height() == 350
    page.close()
    page.deleteLater()


@pytest.mark.parametrize("scale", [100, 125])
def test_detail_metadata_reflows_and_keeps_full_title(app, scale):
    apply_appearance({"theme": "dark", "text_scale": scale}, app)
    level = LevelInfo(song="合成曲名 " * 12, tuf_id=123)
    dialog = ChartDetailDialog(ChartItem(level=level, source="tuf"))
    dialog.resize(600, 640)
    dialog.show()
    app.processEvents()
    assert dialog._title_label.wordWrap()
    for index, (label, value) in enumerate(dialog._metadata_cells):
        assert dialog._metadata_grid.getItemPosition(dialog._metadata_grid.indexOf(label))[:2] == (index, 0)
        assert dialog._metadata_grid.getItemPosition(dialog._metadata_grid.indexOf(value))[:2] == (index, 1)
    assert dialog.width() <= 600
    dialog.close()
    dialog.deleteLater()


def test_actual_resource_rows_keep_first_last_actions_visible_and_keyboard_usable(app, tmp_path):
    apply_appearance({"theme": "light", "text_scale": 125}, app)
    page = UmmPage(Settings(tmp_path / "settings.json"))
    page.resize(960, 640)
    page.show_tab(1)
    page.show()
    requests = []
    page.toolsDetailRequested.connect(requests.append)
    rows = []
    for index in range(30):
        row = page._tools_row({"slug": str(index), "display_name": "LongSyntheticModName" * 12})
        page.tools_list.addWidget(row)
        rows.append(row)
    for _ in range(15):
        app.processEvents()
    viewport = page.tools_viewport
    for index in (0, 29):
        button = rows[index].findChild(QPushButton)
        viewport.ensureWidgetVisible(button)
        for _ in range(5):
            app.processEvents()
        pos = button.mapTo(viewport.viewport(), QPoint())
        assert viewport.viewport().rect().contains(button.rect().translated(pos))
        button.setFocus()
        QTest.keyClick(button, Qt.Key.Key_Space)
        assert requests[-1]["slug"] == str(index)
    assert viewport.widget().width() <= viewport.viewport().width()
    page.close()
    page.deleteLater()


def test_long_detail_tags_wrap_inside_and_last_tag_is_reachable(app):
    apply_appearance({"theme": "light", "text_scale": 125}, app)
    level = LevelInfo(song="合成曲名", tuf_id=123,
                      tags=[{"name": "LongTag" * 40 + str(index)} for index in range(25)])
    dialog = ChartDetailDialog(ChartItem(level=level, source="tuf"))
    dialog.resize(600, 640)
    dialog.show()
    for _ in range(10):
        app.processEvents()
    from PySide6.QtWidgets import QScrollArea
    area = dialog.findChild(QScrollArea)
    last = dialog._tag_chips[-1]
    area.ensureWidgetVisible(last)
    for _ in range(5):
        app.processEvents()
    assert last.width() < dialog.width()
    assert last.heightForWidth(last.width()) > last.fontMetrics().height()
    assert last.height() >= last.heightForWidth(last.width())
    assert area.widget().width() <= area.viewport().width()
    assert area.verticalScrollBar().value() > 0
    dialog.close()
    dialog.deleteLater()


def test_issue_list_replaces_old_rows_before_deferred_deletion(app):
    from adofai_publisher.compliance import Issue
    from adofai_publisher.ui.widgets import IssueList
    panel = IssueList()
    panel.show()
    panel.set_issues([Issue("error", "title", "合成错误 A")])
    app.processEvents()
    old_labels = list(panel.findChildren(QLabel))
    panel.set_issues([Issue("warn", "title", "合成警告 B")])
    assert all(label.isHidden() for label in old_labels)
    app.processEvents()
    assert [label.text() for label in panel.findChildren(QLabel) if label.isVisible()] == ["!", "合成警告 B"]
    panel.set_issues([])
    app.processEvents()
    assert [label.text() for label in panel.findChildren(QLabel) if label.isVisible()] == ["没有发现问题"]
    panel.close()
    panel.deleteLater()
