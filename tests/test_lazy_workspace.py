from unittest.mock import Mock

import pytest
from PySide6.QtWidgets import QApplication

from adofai_publisher.config import Settings
from adofai_publisher.models import Draft, LevelInfo
from adofai_publisher.modules import DEFAULT_ACTIONS, MODULES, ModuleManager
from adofai_publisher.ui.main_window import MainWindow, WorkspacePage
from adofai_publisher.wizard_state import load_draft, save_draft


@pytest.fixture
def profile(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    monkeypatch.setattr(MainWindow, "_ensure_online_browse", lambda self: None)
    app = QApplication.instance() or QApplication([])
    settings = Settings(tmp_path / "settings.json")
    settings.update({
        "auto_check_updates": False, "game_hotkey_enabled": False,
        "reduce_motion": True, "umm_game_dir": str(tmp_path),
        "restore_last_draft": True,
    })
    ModuleManager(settings).apply(set(MODULES), DEFAULT_ACTIONS)
    yield settings
    app.processEvents()


def assert_unopened(win):
    assert not win.findChildren(WorkspacePage)
    assert win._workspace_page is None


def test_background_download_updates_unopened_draft(profile, monkeypatch):
    level = LevelInfo(tuf_id=42, song="合成谱面")
    save_draft(Draft(title="合成草稿", level=level))
    win = MainWindow(profile)
    try:
        monkeypatch.setattr(win, "_level_root", lambda: profile.path.parent)
        chart = profile.path.parent / "synthetic.adofai"
        chart.write_text("{}", encoding="utf-8")
        win._on_chart_downloaded({"level": level.to_dict(), "path": str(chart)})
        assert_unopened(win)
        assert win.draft.chart_path == str(chart)
        assert win._save_timer.isActive()
        win.open_page("workspace")
        assert win.workspace.collect().chart_path == str(chart)
        assert win.workspace.title_input.text() == "合成草稿"
    finally:
        win.close()
    assert load_draft().chart_path == str(chart)


def test_browsing_module_changes_and_close_preserve_unopened_draft(profile, monkeypatch):
    save_draft(Draft(title="合成草稿", description="保留正文"))
    win = MainWindow(profile)
    try:
        assert_unopened(win)
        for key in ("history", "library", "preview", "settings", "home"):
            win.open_page(key)
            assert win.stack.currentWidget() is win.pages[key]
            assert_unopened(win)
        win._change_modules({"local"}, DEFAULT_ACTIONS)
        assert win.modules.enabled == {"local"}
        manage = Mock()
        monkeypatch.setattr(win, "_manage_modules", manage)
        win.open_page("workspace")
        manage.assert_called_once_with()
        assert_unopened(win)
        win._change_modules(set(MODULES), DEFAULT_ACTIONS)
        assert "create" in win.modules.enabled
        win._apply_theme()
        assert_unopened(win)
    finally:
        closed = win.close()
    assert closed
    assert_unopened(win)
    saved = load_draft()
    assert (saved.title, saved.description) == ("合成草稿", "保留正文")


def test_home_continuation_restores_draft_and_reuses_editor(profile):
    save_draft(Draft(title="合成草稿", description="保留正文"))
    win = MainWindow(profile)
    try:
        [entry] = win._build_home_continuations([])
        assert entry.kind == "draft" and entry.title == "合成草稿"
        assert_unopened(win)
        win._open_continuation_item(entry)
        page = win._workspace_page
        assert isinstance(page, WorkspacePage)
        assert win.stack.currentWidget() is page
        assert page.title_input.text() == "合成草稿"
        assert page.collect().description == "保留正文"
        page.title_input.setText("继续编辑")
        win.open_page("home")
        win.open_page("workspace")
        assert win.stack.currentWidget() is page
        assert win.findChildren(WorkspacePage) == [page]
        assert page.title_input.text() == "继续编辑"
    finally:
        win.close()
    assert load_draft().title == "继续编辑"


@pytest.mark.parametrize("first", ["workspace", "publish_panel", "navigation"])
def test_first_access_replays_latest_session_state(profile, first):
    win = MainWindow(profile)
    try:
        win._on_session_checked({"bili": True, "tuf": True})
        win._on_session_checked({"bili": True, "tuf": False, "tuf_error": "合成故障"})
        win._on_browser_job_finished()
        win._refresh_history()
        assert_unopened(win)
        if first == "navigation":
            win.open_page("workspace")
            assert win.stack.currentWidget() is win._workspace_page
        else:
            widget = getattr(win, first)
            assert win.stack.currentWidget() is win.home
            assert win._workspace_page is not None
            assert widget is (win._workspace_page if first == "workspace"
                              else win._workspace_page.publish_panel)
        page = win._workspace_page
        assert page._account_state == (True, False, "合成故障")
        assert "TUF 服务暂不可用" in page.publish_panel.account_status.text()
        win._on_session_checked({"bili": True, "tuf": True})
        assert page._account_state == (True, True, "")
        assert "双站已登录" in page.publish_panel.account_status.text()
        assert win.workspace is page and win.publish_panel is page.publish_panel
    finally:
        win.close()
