import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QScrollArea

from adofai_publisher.modules import ACTIONS, MODULES, PRESETS
from adofai_publisher.ui.home_page import HomePage
from adofai_publisher.ui.theme import apply_appearance


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    app = QApplication.instance() or QApplication([])
    page = HomePage()
    page.show()
    yield page
    page.close()
    page.deleteLater()
    apply_appearance({"theme": "dark", "text_scale": 100}, app)


def test_all_disabled_keeps_tasks_and_management(home):
    home.guide_toggle.click()
    home.set_modules(set(), [])
    for widget in (home.library_orbit, home.new_draft_button, home.pending_chip,
                   home.records_card, home.charts_card, home.guide_card,
                   home.guide_toggle, home.more_tools_button, home.launch_tool):
        assert not widget.isVisible()
    assert home._stats_layout.count() == home._tool_grid.count() == 0
    assert home.continuation_card.isVisible()
    requested = []
    home.actionRequested.connect(requested.append)
    for button in (home._action_buttons["tasks"], home.modules_button):
        assert button.isVisible()
        button.click()
    assert requested == ["tasks", "modules"]


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("scale", [100, 125])
def test_local_and_online_reflow_and_restore(home, theme, scale):
    apply_appearance({"theme": theme, "text_scale": scale}, QApplication.instance())
    home.set_modules({"online"}, ["online"])
    assert home._tool_grid.count() == 1
    assert home.more_tools_button.isVisible()
    assert [a.text() for a in home.more_tools_button.menu().actions() if a.isVisible()] == ["谱面分析"]
    assert not home.library_heading.isVisible()
    home.set_modules({"local", "online"}, ["settings", "library", "online"])
    home.set_data(local_count=2, matched_count=1, pending_count=1, submitted_count=1,
                  collection_count=1, recent_records=[{"title": "合成记录"}], recent_charts=[])
    assert home.library_orbit.isVisible() and not home.library_unmatched.isVisible()
    assert not home.records_card.isVisible() and not home.queue_tool.isVisible()
    assert home.more_tools_button.isVisible()
    assert home._stats_layout.count() == 2
    for width, height in ((1280, 860), (960, 640), (600, 640), (1280, 860)):
        home.resize(width, height)
        for _ in range(4):
            QApplication.processEvents()
        assert home.findChild(QScrollArea).horizontalScrollBar().maximum() == 0
        assert home.charts_card.width() == home.hero.width()
        assert home._stat_frames[0].x() == home.hero.x()
        assert home._stat_frames[-1].geometry().right() == home.hero.geometry().right()
    requested = []
    home.actionRequested.connect(requested.append)
    for actions in (["settings", "library", "online"], list(reversed(ACTIONS))[:6]):
        if len(actions) == 6:
            home.set_modules(set(MODULES), actions)
        assert home._action_grid.count() == len(actions)
        home.modules_button.setFocus()
        QApplication.processEvents()
        for index, key in enumerate(actions):
            button = home._action_grid.itemAt(index).widget()
            assert button.isVisible() and button.text() == ACTIONS[key]
            QTest.keyClick(home.focusWidget(), Qt.Key.Key_Tab)
            assert home.focusWidget() is button
            QTest.keyClick(button, Qt.Key.Key_Space)
        assert requested == actions
        requested.clear()
    assert home.records_card.isVisible() and home.queue_tool.isVisible()
    assert home._stats_layout.count() == 4
    assert home._tool_grid.count() == 3


def test_player_and_creator_presets(home):
    home.set_modules(PRESETS["轻量游玩"], ["game"])
    visible = [a.text() for a in home.more_tools_button.menu().actions() if a.isVisible()]
    assert visible == ["磁盘整理", "打开谱面目录"]
    assert home.launch_tool.isVisible() and not home._mods_tool.isVisible()
    assert not home.new_draft_button.isVisible()
    assert home.modules_button.text() == "功能与个性化"
    home.set_modules(PRESETS["谱面探索"], ["mods", "online"])
    assert home._mods_tool.isVisible() and home._online_tool.isVisible()
    assert not home._action_buttons["game"].isVisible()
    home.set_modules(PRESETS["视频创作"], ["workspace", "preview"])
    home.set_has_draft(True)
    assert home.resume_draft_button.isVisible() and home.resume_draft_button.isEnabled()
    assert home.new_draft_button.text() == "新建草稿"
    assert not home.records_card.isVisible() and not home.guide_toggle.isVisible()
    assert not home.queue_tool.isVisible() and not home.pending_chip.isVisible()
