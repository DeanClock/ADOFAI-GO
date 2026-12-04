"""首页、谱面库、模组页的离线交互和自适应布局回归。"""

import re

import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QBoxLayout,
    QHBoxLayout,
    QLabel,
    QSpacerItem,
)

from adofai_publisher.config import Settings
from adofai_publisher.models import LevelInfo
from adofai_publisher.ui.chart_library import ChartItem, ChartLibraryPage
from adofai_publisher.ui.home_page import HomePage
from adofai_publisher.ui.theme import active_palette, apply_appearance, tokens_for
from adofai_publisher.ui.umm_page import UmmPage


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    application = QApplication.instance() or QApplication([])
    from adofai_publisher.main import _load_fonts
    _load_fonts()
    apply_appearance({"theme": "dark", "text_scale": 100}, application)
    yield application
    apply_appearance({"theme": "dark", "text_scale": 100}, application)


def test_home_draft_actions_and_disclosure(app):
    page = HomePage()
    resumed, created = [], []
    page.resumeDraftRequested.connect(lambda: resumed.append(True))
    page.newDraftRequested.connect(lambda: created.append(True))
    assert not page.resume_draft_button.isEnabled()
    page.new_draft_button.click()
    page.set_has_draft(True)
    page.resume_draft_button.click()
    assert created == [True] and resumed == [True]
    assert page.guide_card.isHidden()
    page.guide_toggle.click()
    assert not page.guide_card.isHidden()
    page.guide_toggle.click()
    assert page.guide_card.isHidden()
    assert len(page.more_tools_button.menu().actions()) == 4


def test_home_stat_cards_use_clear_cards_and_put_values_right(app):
    page = HomePage()
    expected = [
        ("本地谱面", "0"),
        ("待投稿", "0"),
        ("已投稿", "0"),
        ("合集", "0"),
    ]

    assert len(page._stat_frames) == 4
    for frame, (label_text, value_text) in zip(page._stat_frames, expected):
        assert frame.objectName() == "StatCard"
        assert frame.minimumHeight() >= 54
        assert frame.styleSheet() == ""

        layout = frame.layout()
        assert isinstance(layout, QHBoxLayout)
        label = layout.itemAt(0).widget()
        value = layout.itemAt(2).widget()
        assert isinstance(label, QLabel)
        assert isinstance(value, QLabel)
        assert isinstance(layout.itemAt(1), QSpacerItem)
        assert label.objectName() == "StatLabel"
        assert label.text() == label_text
        assert value.objectName() == "StatValue"
        assert value.text() == value_text

    for theme in ("light", "dark"):
        apply_appearance({"theme": theme, "text_scale": 100}, app)
        match = re.search(
            r"QFrame#StatCard\s*\{(?P<body>.*?)\}",
            app.styleSheet(),
            flags=re.DOTALL,
        )
        assert match is not None
        rule = match.group("body")
        tokens = tokens_for(theme)
        assert f"background: {tokens.surface};" in rule
        assert f"border: 1px solid {tokens.line};" in rule

    page.show()
    page.resize(1200, 900)
    app.processEvents()
    assert [page._stats_layout.getItemPosition(index)[:2] for index in range(4)] == [
        (0, 0),
        (0, 1),
        (0, 2),
        (0, 3),
    ]
    page.resize(800, 900)
    app.processEvents()
    assert [page._stats_layout.getItemPosition(index)[:2] for index in range(4)] == [
        (0, 0),
        (0, 1),
        (1, 0),
        (1, 1),
    ]


@pytest.mark.parametrize("color", ["black", "white"])
def test_home_hero_uses_opaque_surface_at_full_background_strength(app, tmp_path, color):
    source = QImage(8, 8, QImage.Format.Format_RGB32)
    source.fill(QColor(color))
    path = tmp_path / f"{color}.png"
    source.save(str(path))
    page = HomePage()
    page.set_appearance({"background_path": str(path), "background_strength": 100})
    page.resize(1120, 900)
    page.show()
    app.processEvents()
    shot = page.hero.grab().toImage()
    surface_point = page.hero_surface.mapTo(page.hero, QPoint(10, 10))
    assert shot.pixelColor(surface_point).name() == QColor(active_palette()["surface"]).name()
    assert shot.pixelColor(5, 5).name() == QColor(color).name()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_home_hero_has_no_extra_dark_layer_without_custom_background(app, theme):
    apply_appearance({"theme": theme, "text_scale": 100}, app)
    page = HomePage()
    page.resize(1120, 900)
    page.show()
    app.processEvents()
    shot = page.hero.grab().toImage()
    sample_y = shot.height() - 5
    assert page.hero_surface.geometry().bottom() < sample_y
    assert (
        shot.pixelColor(5, sample_y).name()
        == QColor(active_palette()["bg"]).name()
    )


def test_home_recent_items_activate_from_keyboard(app):
    page = HomePage()
    record = {"title": "合成投稿"}
    chart = ChartItem(level=LevelInfo(tuf_id=1, song="合成谱面"), source="local")
    page.set_data(local_count=1, matched_count=1, pending_count=1,
                  submitted_count=1, collection_count=0,
                  recent_records=[record], recent_charts=[chart])
    opened_records, opened_charts = [], []
    page.recordRequested.connect(opened_records.append)
    page.chartRequested.connect(opened_charts.append)
    page.show()
    for view in (page.recent_records, page.recent_charts):
        view.setCurrentRow(0)
        view.setFocus()
        QTest.keyClick(view, Qt.Key.Key_Return)
    assert opened_records == [record]
    assert opened_charts == [chart]


def test_library_enter_opens_details_and_download_requires_explicit_action(app):
    page = ChartLibraryPage()
    item = ChartItem(level=LevelInfo(tuf_id=7, song="合成谱面"), source="tuf")
    page.online_model.set_items([item])
    details, downloads = [], []
    page.detailRequested.connect(details.append)
    page.downloadRequested.connect(downloads.append)
    page.show()
    page.online_list.setCurrentIndex(page.online_model.index(0, 0))
    page.online_list.setFocus()
    QTest.keyClick(page.online_list, Qt.Key.Key_Return)
    assert details == [item]
    assert downloads == []
    assert page.online_list.actions()[1].shortcut().isEmpty()
    page.online_list.actions()[1].trigger()
    assert downloads == [item.level]


def test_library_keyboard_menu_preserves_ctrl_shift_selection(app):
    page = ChartLibraryPage()
    entries = [{"key": f"synthetic:{index}", "song": f"合成谱面 {index}",
                "path": f"synthetic-{index}.adofai"} for index in range(3)]
    page.set_local_entries(entries)
    page.show_tab("local")
    page.resize(1120, 900)
    page.show()
    app.processEvents()
    view = page.local_list
    indexes = [page.local_model.index(index, 0) for index in range(3)]
    QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton,
                     Qt.KeyboardModifier.NoModifier, view.visualRect(indexes[0]).center())
    QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton,
                     Qt.KeyboardModifier.ControlModifier, view.visualRect(indexes[1]).center())
    assert len(page.selected_local_keys()) == 2
    QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton,
                     Qt.KeyboardModifier.ShiftModifier, view.visualRect(indexes[2]).center())
    assert len(page.selected_local_keys()) == 3
    assert page.local_remove_action.isEnabled()
    removed = []
    page.deleteManyRequested.connect(removed.append)
    page.local_remove_action.trigger()
    assert set(removed[0]) == {entry["key"] for entry in entries}
    assert all(view.indexWidget(index) is None for index in indexes)


def test_difficulty_range_is_keyboard_operable(app):
    page = ChartLibraryPage()
    slider = page.difficulty_slider
    slider.set_range(10, 20)
    page.show()
    slider.setFocus()
    QTest.keyClick(slider, Qt.Key.Key_Right)
    QTest.keyClick(slider, Qt.Key.Key_Left, Qt.KeyboardModifier.ShiftModifier)
    assert (slider.low, slider.high) == (11, 19)


@pytest.mark.parametrize("scale", [100, 200])
def test_supporting_pages_fit_compact_width(app, tmp_path, scale):
    apply_appearance({"theme": "dark", "text_scale": scale}, app)
    home = HomePage()
    library = ChartLibraryPage()
    mods = UmmPage(Settings(tmp_path / "settings.json"))
    for page in (home, library, mods):
        page.resize(800, 900)
        page.show()
        app.processEvents()
        assert page.width() == 800, (type(page).__name__, page.minimumSizeHint())
    assert home._recent_layout.direction() == QBoxLayout.Direction.TopToBottom
    controls = [library.special_button, library.q_button, library.curation_button,
                library.tags_button, library.reset_button, library.view_combo]
    rects = [QRect(control.mapTo(library, QPoint()), control.size()) for control in controls]
    for index, rect in enumerate(rects):
        assert rect.right() < library.width()
        assert all(not rect.intersects(other) for other in rects[index + 1:])
    library.show_tab("local")
    app.processEvents()
    assert library.width() == 800
    assert library.local_list.selectionMode() == library.local_list.SelectionMode.ExtendedSelection
    assert library.local_order_button.width() >= library.local_order_button.sizeHint().width()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_local_library_short_window_filters_do_not_overlap(app, theme):
    apply_appearance({"theme": theme, "text_scale": 200}, app)
    page = ChartLibraryPage()
    page.set_collection_names(["全部合成合集"])
    page.set_local_entries([{"key": f"synthetic:{index}", "tuf_id": 900001 + index,
                            "song": f"合成谱面 {index}", "difficulty": "P10",
                            "path": f"synthetic-{index}.adofai"} for index in range(8)])
    page.show_tab("local")
    # 960×640 主窗扣除外壳后，谱面库的实际可用区域。
    page.resize(880, 460)
    page.show()
    app.processEvents()
    assert page.size().width() == 880
    assert page.size().height() == 460
    assert not page.local_filters_button.isChecked()
    assert page.local_filters_area.isHidden()
    assert page.local_list.viewport().height() >= 180
    actions = {action.text(): action for action in page.local_tools_menu.actions()}
    assert {"随机抽谱", "待投稿队列", "重置筛选"} <= actions.keys()
    queued = []
    page.queueRequested.connect(lambda: queued.append(True))
    actions["待投稿队列"].trigger()
    assert queued == [True]

    page.local_filters_button.click()
    app.processEvents()
    assert page.local_filters_area.isVisible()
    assert page.local_filters_area.verticalScrollBar().maximum() > 0
    controls = [page.local_filter_combo, page.local_category_combo,
                page.local_collection_combo, page.local_difficulty_slider,
                page.local_sort_combo, page.local_order_button,
                page.local_random_button, page.queue_button]
    rects = [QRect(control.mapTo(page.local_filters_content, QPoint()), control.size())
             for control in controls]
    for index, rect in enumerate(rects):
        assert page.local_filters_content.rect().contains(rect)
        assert all(not rect.intersects(other) for other in rects[index + 1:])
    for control in controls:
        assert control.height() >= control.minimumSizeHint().height()
        if control is not page.local_difficulty_slider:
            assert control.width() >= control.sizeHint().width(), control
    # 展开后仍为列表保留可滚动空间；关闭筛选即恢复主要浏览区。
    assert page.local_list.viewport().height() >= 80
    page.local_filters_area.ensureWidgetVisible(page.queue_button)
    app.processEvents()
    point = page.queue_button.mapTo(page.local_filters_area.viewport(), QPoint())
    assert page.local_filters_area.viewport().rect().contains(point)
    page.local_filters_button.click()
    app.processEvents()
    assert page.local_list.viewport().height() >= 180


def test_mod_advanced_options_and_results_stay_with_item(app, tmp_path):
    page = UmmPage(Settings(tmp_path / "settings.json"))
    assert page.manager_advanced.isHidden()
    page.manager_advanced_button.click()
    assert not page.manager_advanced.isHidden()
    page._add_mod_row(0, {"id": "SyntheticMod", "display_name": "合成模组",
                          "installed": True, "enabled": False})
    page.show_action_result("set_mod_enabled", {"mod_id": "SyntheticMod",
                            "display_name": "合成模组", "enabled": True}, None)
    result = page._rows["SyntheticMod"]["result"]
    assert not result.isHidden()
    assert "已启用" in result.text() and "重启游戏" in result.text()
    page.show_action_result("install_bridge", {}, "合成目标")
    assert "Bridge 已安装" in page.bridge_result.text()


def test_mod_refresh_and_appearance_preview_never_save_settings(app, tmp_path, monkeypatch):
    import adofai_publisher.ui.umm_page as module

    settings = Settings(tmp_path / "settings.json")
    page = UmmPage(settings)
    saved = []
    monkeypatch.setattr(settings, "save", lambda: saved.append(True))
    monkeypatch.setattr(module, "get_umm_status", lambda _: {"game_dir": "synthetic-game"})
    monkeypatch.setattr(module, "umm_installer_source", lambda _: None)
    monkeypatch.setattr(module, "list_mods", lambda _: [])
    monkeypatch.setattr(page, "_refresh_bridge_status", lambda: None)
    page.dir_input.setText("unsaved-directory")
    page.refresh()
    assert settings.get("umm_game_dir") == ""
    assert saved == []
    # 主题刷新也不能借状态刷新触发目录扫描或保存。
    monkeypatch.setattr(page, "refresh", lambda: pytest.fail("theme refresh must not reload data"))
    for theme in ("light", "dark"):
        apply_appearance({"theme": theme, "text_scale": 125}, app)
        page.refresh_theme()
    assert saved == []


def test_mod_directory_edit_saves_only_when_changed(app, tmp_path, monkeypatch):
    settings = Settings(tmp_path / "settings.json")
    page = UmmPage(settings)
    saved = []
    monkeypatch.setattr(settings, "save", lambda: saved.append(True))
    # 本用例只验证编辑完成的保存接线，目录探测由状态刷新测试覆盖。
    monkeypatch.setattr("adofai_publisher.ui.umm_page.get_umm_status", lambda _: {})
    monkeypatch.setattr("adofai_publisher.ui.umm_page.umm_installer_source", lambda _: None)
    monkeypatch.setattr("adofai_publisher.ui.umm_page.list_mods", lambda _: [])
    monkeypatch.setattr(page, "_refresh_bridge_status", lambda: None)
    page.dir_input.setText("synthetic-game")
    page.dir_input.editingFinished.emit()
    assert settings.get("umm_game_dir") == "synthetic-game"
    assert saved == [True]
    page.dir_input.setText(" synthetic-game ")
    page._save_dir()
    assert saved == [True]
