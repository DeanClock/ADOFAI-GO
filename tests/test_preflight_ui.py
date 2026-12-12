from pathlib import Path

import pytest
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QApplication, QPushButton

from adofai_publisher.config import Settings
from adofai_publisher.models import Draft, LevelInfo, empty_judgements
from adofai_publisher.ui.pages import WorkspacePage


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _workspace(tmp_path: Path, app) -> WorkspacePage:
    page = WorkspacePage(Settings(tmp_path / "settings.json"))
    page.resize(1080, 820)
    page.show()
    app.processEvents()
    return page


def _item(page: WorkspacePage, key: str):
    for item in page.preflight_list.items:
        if item.key == key:
            return item
    return None


def _button_texts(page: WorkspacePage) -> list[str]:
    return [button.text() for button in page.preflight_list.findChildren(QPushButton)]


def test_workspace_shows_checklist_and_navigates_to_fix_targets(tmp_path, app):
    page = _workspace(tmp_path, app)
    try:
        page.open_stage("publish")
        app.processEvents()
        keys = [item.key for item in page.preflight_list.items]
        assert keys[:3] == ["video", "cover", "level"]
        assert "performance" in keys and "copy" in keys and "login" in keys
        assert "去处理" in _button_texts(page)

        assert page._handle_preflight_fix("video")
        assert page.current_stage == "video"
        assert page._handle_preflight_fix("level")
        assert page.current_stage == "performance"
        assert page._handle_preflight_fix("performance:feeling")
        assert page.feeling_input.hasFocus()
        assert page._handle_preflight_fix("copy")
        assert page.current_stage == "publish"
        assert page._handle_preflight_fix("copy:tags")
        assert page.tags_input.hasFocus()
        assert not page._handle_preflight_fix("unknown")
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()


def test_checklist_fix_button_emits_navigation_and_login_request(tmp_path, app):
    page = _workspace(tmp_path, app)
    try:
        page.open_stage("publish")
        app.processEvents()
        navigation = QSignalSpy(page.preflight_list.fixRequested)
        login = QSignalSpy(page.loginCheckRequested)

        button = next(
            item for item in page.preflight_list.findChildren(QPushButton)
            if item.accessibleName().endswith("去处理")
        )
        button.click()
        assert navigation.count() == 1

        assert page._handle_preflight_fix("login")
        assert login.count() == 1
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()


def test_video_selection_refreshes_checklist_immediately(tmp_path, app):
    page = _workspace(tmp_path, app)
    try:
        assert _item(page, "video").state == "error"
        video = tmp_path / "clear.mp4"
        video.write_bytes(b"synthetic")
        page._on_video_selected(str(video))
        app.processEvents()
        item = _item(page, "video")
        assert item.state == "ok"
        assert video.name in item.detail
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()


def test_account_state_updates_login_item_and_summary(tmp_path, app):
    page = _workspace(tmp_path, app)
    try:
        assert _item(page, "login").state == "warn"
        page.set_account_state(True, True)
        app.processEvents()
        assert _item(page, "login").state == "ok"
        assert "登录态正常" in _item(page, "login").detail

        page.set_account_state(True, False, "TUF 会话检查失败")
        app.processEvents()
        login = _item(page, "login")
        assert login.state == "error"
        assert "TUF" in login.detail and "会话检查失败" in login.detail
        assert "必须处理" in page.publish_check_summary.text()
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()


def test_bili_only_removes_tuf_only_checklist_rows(tmp_path, app):
    page = _workspace(tmp_path, app)
    try:
        page.set_publish_mode("bili_only")
        app.processEvents()
        keys = {item.key for item in page.preflight_list.items}
        assert "level" not in keys
        assert "performance" not in keys
        assert {"video", "cover", "copy", "login"} <= keys
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()


def test_loaded_valid_draft_can_be_fully_ready_with_known_accounts(tmp_path, app):
    page = _workspace(tmp_path, app)
    try:
        video = tmp_path / "ready.mp4"
        video.write_bytes(b"synthetic")
        judgements = empty_judgements()
        judgements["perfect"] = 100
        draft = Draft(
            video_path=str(video),
            level=LevelInfo(tuf_id=17, song="Synthetic", tilecount=100),
            judgements=judgements,
            feeling_rating="G12",
            title="合成投稿标题",
            description="合成简介",
            tags=["ADOFAI"],
        )
        page.set_account_state(True, True)
        page.load_draft(draft)
        app.processEvents()
        assert [item.state for item in page.preflight_list.items] == ["ok"] * 6
        assert "0 项必须处理" not in page.publish_check_summary.text()
        assert "已就绪" in page.publish_check_summary.text()
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()
