"""模块切换只改变可用入口，保留草稿和设置。"""
import pytest
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QApplication

from adofai_publisher.config import Settings
from adofai_publisher.models import Draft
from adofai_publisher.ui.pages import PreviewPage, SettingsPage, WorkspacePage


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path / "profile"))
    app = QApplication.instance() or QApplication([])
    yield Settings(tmp_path / "settings.json")
    app.processEvents()


def test_copy_without_publish(settings):
    page = WorkspacePage(settings)
    page.set_modules({"create"})
    page.draft.video_path = "sample.mp4"
    page.go_step(2)
    assert page.current_step == 2
    page.title_input.setText("保留文案")
    page.set_account_state(False, False)
    page.set_recent([{"title": "合成记录"}])
    assert page.publish_jump_button.isHidden()
    assert page.step_five.isHidden()
    assert page.copy_preview.fix_button.isHidden()
    assert page.recent_card.isHidden()
    assert not page.resume_draft_button.isHidden()
    assert not page.open_step_argument("review")
    login = QSignalSpy(page.loginCheckRequested)
    assert not page._handle_preflight_fix("login")
    assert login.count() == 0
    lookup = QSignalSpy(page.lookupRequested)
    page.search_input.setText("sample")
    page._emit_lookup()
    assert lookup.count() == 0
    page.set_modules({"create", "online"})
    page._emit_lookup()
    assert lookup.count() == 1
    assert page.step_five.isHidden()
    page.set_modules({"create", "online", "publish"})
    assert not page.publish_jump_button.isHidden()
    assert not page.recent_card.isHidden()
    assert not page.step_five.isHidden()
    assert page.title_input.text() == "保留文案"
    page.close()


def test_preview_refresh(settings):
    page = PreviewPage(settings)
    page.set_modules({"create"})
    page.refresh(Draft(title="文案"))
    assert page.copy_preview.preview_title.text() == "文案"
    assert page.publish_button.isHidden()
    assert page.issue_list.isHidden()
    page.set_modules({"create", "publish"})
    assert not page.publish_button.isHidden()
    assert not page.issue_list.isHidden()
    page.close()


def test_settings_switch(settings):
    page = SettingsPage(settings)
    page.show_tab("accounts")
    page.title_template.setText("保留模板")
    page.set_modules({"create"})
    assert page.current_tab == "appearance"
    assert not page.show_tab("browser")
    assert page.show_tab("copy")
    assert not page.title_template.isHidden()
    page.set_modules(set())
    assert page.current_tab == "appearance"
    assert not page.show_tab("publishing")
    assert not page.show_tab("game")
    assert not page.show_tab("obs")
    assert page.show_tab("data")
    spy = QSignalSpy(page.modulesRequested)
    assert not page.modules_button.isHidden()
    page.modules_button.click()
    assert spy.count() == 1
    page.set_modules({"publish", "create", "local", "online"})
    assert page.show_tab("accounts")
    assert page.show_tab("game")
    assert page.title_template.text() == "保留模板"
    assert page.is_dirty()
    page.close()


def test_presets_round_trip(settings):
    from adofai_publisher.modules import PRESETS

    workspace = WorkspacePage(settings)
    preview = PreviewPage(settings)
    options = SettingsPage(settings)
    pages = (workspace, preview, options)
    for page in pages:
        page.show()
    try:
        workspace.open_stage("publish")
        for name in ("轻量游玩", "谱面探索", "视频创作", "完整体验", "视频创作"):
            enabled = PRESETS[name]
            publish = name == "完整体验"
            for page in pages:
                page.set_modules(enabled)
            for size in ((1280, 860), (960, 640), (1280, 860)):
                for page in pages:
                    page.resize(*size)
                QApplication.processEvents()
                assert options.modules_button.isVisible()
                assert options.modules_button.text() == "功能与个性化"
                assert options.show_tab("game")
                assert options.organize_levels.isVisible() == ("online" in enabled)
                assert options.show_tab("accounts") == publish
                assert options.show_tab("publishing") == ("create" in enabled)
                assert workspace.publish_jump_button.isVisible() == publish
                assert workspace.publish_panel.isVisible() == publish
                assert workspace.title_input.isVisible()
                assert preview.publish_button.isVisible() == publish
                assert preview.copy_preview.tuf_card.isVisible() == publish
        for page in pages:
            page.set_modules({"publish"})
        assert not options.show_tab("accounts")
        assert not workspace.publish_jump_button.isVisible()
        assert not preview.publish_button.isVisible()
    finally:
        for page in pages:
            page.close()


def test_invalid_template_survives_disabling_create(settings):
    page = SettingsPage(settings)
    page.show_tab("copy")
    page.title_template.setText("{unknown}")
    page.set_modules({"local"})
    assert not page.save()
    assert page.current_tab == "appearance"
    assert "功能与个性化" in page.appearance_status.text()
    page.set_modules({"create"})
    assert page.show_tab("copy")
    assert page.title_template.text() == "{unknown}"
    page.close()


def test_detail_modules_and_late_cover(settings, monkeypatch):
    from PySide6.QtWidgets import QPushButton
    from adofai_publisher.models import LevelInfo
    from adofai_publisher.modules import PRESETS
    from adofai_publisher.ui.chart_library import ChartDetailDialog, ChartItem, shared_thumbnail_loader

    requests = []
    loader = shared_thumbnail_loader()
    monkeypatch.setattr(loader, "request", requests.append)
    level = LevelInfo(tuf_id=42, song="合成谱面", video_link="https://example.invalid/")
    entry = dict(level.to_dict(), key="sample", path="sample.adofai")
    item = ChartItem(level, source="local", entry=entry)
    dialog = ChartDetailDialog(item, records=[{"title": "合成记录"}])
    dialog.set_modules(PRESETS["轻量游玩"])
    dialog.show()
    try:
        dialog.refresh_entry(entry)
        loader.thumbnailReady.emit(42)
        assert not requests
        assert dialog.game_open_button.isVisible()
        assert not dialog.history_table.isVisible()
        assert not dialog.publish_button.isEnabled()
        buttons = {b.text(): b for b in dialog.findChildren(QPushButton)}
        for text in ("分析在线谱面", "打开 TUF 页面", "打开视频", "重新下载", "从 TUF 补齐信息"):
            assert not buttons[text].isVisible()
        dialog.set_modules(PRESETS["视频创作"])
        assert requests == [42]
        assert not dialog.publish_button.isVisible()
        assert buttons["重新下载"].isVisible()
        dialog.set_modules(PRESETS["完整体验"])
        assert dialog.history_table.isVisible()
        assert dialog.publish_button.isVisible()
        dialog.set_modules({"publish", "online"})
        assert not dialog.game_open_button.isVisible()
        assert not dialog.publish_button.isVisible()
    finally:
        dialog.close()
        dialog.deleteLater()
