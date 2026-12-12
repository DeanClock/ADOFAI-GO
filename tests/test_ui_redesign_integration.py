"""三阶段、外观预览与主窗口的接线回归；只使用隔离合成资料。"""

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QCloseEvent

from adofai_publisher.config import Settings
from adofai_publisher.ui.main_window import MainWindow, NAV_ITEMS
from adofai_publisher.ui.theme import active_theme, tokens
from adofai_publisher.ui.design_tokens import STUDIO


@pytest.fixture
def window(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    # 此组只核对窗口接线，不自动探测真实游戏、触发浏览或后台请求。
    monkeypatch.setattr("adofai_publisher.ui.umm_page.UmmPage.refresh", lambda self: None)
    monkeypatch.setattr(MainWindow, "_ensure_online_browse", lambda self: None)
    app = QApplication.instance() or QApplication([])
    settings = Settings(tmp_path / "settings.json")
    settings.set("auto_check_updates", False)
    result = MainWindow(settings)
    result.show()
    app.processEvents()
    yield result
    result.deleteLater()
    app.processEvents()


def test_stellar_shell_stays_consistent_across_pages(window):
    chrome = (window._top_bar, window.status_line, window.sidebar)
    original = [w.styleSheet() for w in chrome]
    for destination in ("preview", "workspace", "home"):
        window.open_page("workspace", stage="publish")
        QApplication.processEvents()
        assert tokens().paper_bottom == STUDIO[active_theme()].canvas
        assert tokens().sidebar == STUDIO[active_theme()].bar
        assert [w.styleSheet() for w in chrome] == original
        window.open_page(destination, stage="video" if destination == "workspace" else "")
        QApplication.processEvents()
        assert tokens().paper_bottom == STUDIO[active_theme()].canvas
        assert tokens().sidebar == STUDIO[active_theme()].bar
        assert [w.styleSheet() for w in chrome] == original


def test_stage_argument_parses_both_forms(monkeypatch):
    from adofai_publisher.main import _stage_argument

    monkeypatch.setattr(sys, "argv", ["run.py", "--stage=performance"])
    assert _stage_argument() == "performance"
    monkeypatch.setattr(sys, "argv", ["run.py", "--stage", "publish"])
    assert _stage_argument() == "publish"


def test_new_and_legacy_stage_routes_preserve_seven_pages(window):
    for stage, index in (("video", 0), ("performance", 1), ("publish", 2)):
        window.open_page("workspace", stage=stage)
        assert window.workspace.current_step == index
        assert window.workspace.current_stage == stage
    for tab, index in (("1", 0), ("2", 0), ("3", 1), ("4", 2), ("5", 2)):
        window.open_page("workspace", tab)
        assert window.workspace.current_step == index
    assert len(NAV_ITEMS) == window.stack.count() == 7
    window._edit_draft()
    assert window.workspace.current_stage == "publish"


def test_appearance_preview_does_not_persist_and_leaving_restores(window):
    window.open_page("settings", "appearance")
    assert window.settings_page.isVisible()
    before = window.settings.get("theme")
    preview = {"theme": "light", "text_scale": 125, "background_path": ""}
    window.settings_page.appearancePreviewRequested.emit(preview)
    assert active_theme() == "light"
    assert window.settings.get("theme") == before == "dark"
    assert not window.settings.path.exists()
    window._navigate("home")
    assert active_theme() == "dark"
    assert window._appearance_preview is None


def test_failed_settings_save_keeps_user_on_settings(window, monkeypatch):
    window.open_page("settings", "appearance")
    window.settings_page.tags_input.setText("尚未保存")
    monkeypatch.setattr(window, "_ask_save_settings", lambda: "save")
    monkeypatch.setattr(window.settings_page, "save", lambda: False)
    window.nav_buttons["home"].click()
    assert window.stack.currentWidget() is window.settings_page
    assert window.nav_buttons["settings"].isChecked()
    assert not window.nav_buttons["home"].isChecked()


def test_compact_sidebar_does_not_change_selection(window):
    app = QApplication.instance()
    window.open_page("workspace", stage="performance")
    window.resize(960, 640)
    app.processEvents()
    assert window.sidebar.width() == 64
    assert window.nav_buttons["workspace"].isChecked()
    window.resize(1280, 860)
    app.processEvents()
    assert window.sidebar.width() == 216
    assert window.workspace.current_stage == "performance"


def test_preview_and_workspace_share_current_draft(window):
    window.workspace.title_input.setText("合成投稿标题")
    window._open_preview()
    assert window.draft.title == "合成投稿标题"
    assert window.preview.copy_preview.preview_title.text() == window.draft.title
    window._open_publish()
    assert window.workspace.current_stage == "publish"
    assert window.workspace.title_input.text() == window.draft.title


def test_settings_write_failure_does_not_commit_memory_or_baseline(window, monkeypatch):
    window.open_page("settings", "appearance")
    window.settings_page.tags_input.setText("仍未保存")
    previous_tags = list(window.settings.get("default_tags"))
    baseline = dict(window.settings_page._baseline)

    def fail_write():
        raise OSError("synthetic disk failure")

    monkeypatch.setattr(window.settings, "save", fail_write)
    assert window.settings_page.save() is False
    assert window.settings.get("default_tags") == previous_tags
    assert window.settings_page._baseline == baseline
    assert window.settings_page.is_dirty()


def test_close_with_failed_or_cancelled_settings_save_stops_before_other_work(window, monkeypatch):
    window.open_page("settings", "appearance")
    window.settings_page.tags_input.setText("关闭前尚未保存")
    monkeypatch.setattr(window, "_prepare_close", lambda: pytest.fail("设置未处理就开始关闭"))
    monkeypatch.setattr(window, "_ask_save_settings", lambda: "cancel")
    event = QCloseEvent()
    window.closeEvent(event)
    assert not event.isAccepted()
    monkeypatch.setattr(window, "_ask_save_settings", lambda: "save")
    monkeypatch.setattr(window.settings_page, "save", lambda: False)
    event = QCloseEvent()
    window.closeEvent(event)
    assert not event.isAccepted()
    assert window.settings_page.is_dirty()


def test_reselecting_settings_preserves_unsaved_form_and_preview(window):
    window.open_page("settings", "appearance")
    window.settings_page.tags_input.setText("不要被同页导航清空")
    window.settings_page.appearancePreviewRequested.emit({"theme": "light"})
    window.open_page("settings")
    assert window.settings_page.tags_input.text() == "不要被同页导航清空"
    assert window.settings_page.is_dirty()
    assert active_theme() == "light"
    window.settings_page.discard_changes()
    assert active_theme() == "dark"


def test_settings_close_question_is_covered_by_reentry_guard(window, monkeypatch):
    window.open_page("settings", "appearance")
    window.settings_page.tags_input.setText("关闭询问期间保留修改")
    calls = []

    def cancel_after_nested_close():
        calls.append("ask")
        nested = QCloseEvent()
        window.closeEvent(nested)
        assert not nested.isAccepted()
        return "cancel"

    monkeypatch.setattr(window, "_ask_save_settings", cancel_after_nested_close)
    event = QCloseEvent()
    window.closeEvent(event)
    assert not event.isAccepted()
    assert calls == ["ask"]
    assert not window._close_decision_active


def test_large_text_compact_window_keeps_working_area_and_account_actions(window):
    from adofai_publisher.ui.theme import apply_appearance

    try:
        apply_appearance({"theme": "light", "text_scale": 200}, QApplication.instance())
        window.resize(960, 640)
        window.open_page("workspace", stage="publish")
        for _ in range(5):
            QApplication.instance().processEvents()
        assert window.workspace.stack_scroll.viewport().height() >= 240
        assert not window.page_subtitle.isVisible()
        assert window.account_menu_button.isVisible()
        assert window.check_button in [
            action.defaultWidget() for action in window.account_menu_button.menu().actions()
            if hasattr(action, "defaultWidget")
        ]
    finally:
        apply_appearance(window.settings, QApplication.instance())
