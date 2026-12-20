"""CNB / GitHub 更新结果的隔离界面回归，不连接网络或启动更新 worker。"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("ADOFAI_NO_AUTOLOGIN", "1")

from copy import deepcopy

import pytest
import requests
from PySide6.QtCore import QPoint, QRect
from PySide6.QtWidgets import QApplication

from adofai_publisher.config import Settings
from adofai_publisher.ui import theme
from adofai_publisher.ui.pages import SettingsPage
from adofai_publisher.ui.theme import apply_appearance


CNB_RESULT = {
    "source": "cnb",
    "has_update": True,
    "latest": "v0.18.1",
    "current": "0.18.0",
    "body": "修复更新",
    "html_url": "https://cnb.cool/DeanClock/ADOFAI-GO/-/releases",
    "assets": [
        {
            "source": "cnb",
            "name": "ADOFAI-GO-v0.18.1.zip",
            "url": "https://cnb.cool/...",
        }
    ],
}

GITHUB_RESULT = {
    "source": "github",
    "has_update": True,
    "latest": "v0.18.1",
    "current": "0.18.0",
    "body": "GitHub 备用更新",
    "html_url": "https://github.com/DeanClock/ADOFAI-GO/releases/tag/v0.18.1",
    "assets": [
        {
            "source": "github",
            "name": "ADOFAI-GO-v0.18.1.exe",
            "url": (
                "https://github.com/DeanClock/ADOFAI-GO/releases/download/"
                "v0.18.1/ADOFAI-GO-v0.18.1.exe"
            ),
        },
        {
            "source": "github",
            "name": "ADOFAI-GO-v0.18.1.exe.sha256",
            "url": (
                "https://github.com/DeanClock/ADOFAI-GO/releases/download/"
                "v0.18.1/ADOFAI-GO-v0.18.1.exe.sha256"
            ),
        },
    ],
}

SOURCE_CASES = [
    pytest.param(CNB_RESULT, "cnb", "CNB", " · 国内 CNB", id="cnb"),
    pytest.param(GITHUB_RESULT, "github", "GitHub", " · GitHub", id="github"),
]

APPEARANCE_CASES = [
    pytest.param(
        theme_name,
        scale,
        size,
        id=f"{theme_name}-{scale}-{size[0]}x{size[1]}",
    )
    for theme_name in ("dark", "light")
    for scale in (100, 125)
    for size in ((1280, 860), (960, 640))
]


@pytest.fixture(scope="module")
def app():
    application = QApplication.instance() or QApplication([])
    apply_appearance({"theme": "dark", "text_scale": 100}, application)
    yield application
    apply_appearance({"theme": "dark", "text_scale": 100}, application)


@pytest.fixture(autouse=True)
def block_network(monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("CNB 界面回归禁止访问网络")

    monkeypatch.setattr(requests.sessions.Session, "request", forbidden)
    monkeypatch.setattr(requests, "request", forbidden)


@pytest.fixture
def make_page(app, tmp_path):
    pages = []

    def create(theme_name: str, scale: int, size: tuple[int, int]) -> SettingsPage:
        apply_appearance({"theme": theme_name, "text_scale": scale}, app)
        assert theme.active_theme() == theme_name
        assert theme.text_scale() == scale
        settings = Settings(tmp_path / f"settings-{len(pages)}.json")
        page = SettingsPage(settings)
        page.resize(*size)
        assert page.show_tab("about") is True
        page.show()
        for _ in range(4):
            app.processEvents()
        assert page.isVisible()
        assert page.size().width() == size[0]
        assert page.size().height() == size[1]
        pages.append(page)
        return page

    yield create
    for page in pages:
        page.close()
        page.deleteLater()
    for _ in range(4):
        app.processEvents()
    apply_appearance({"theme": "dark", "text_scale": 100}, app)


def _rect_in(widget, ancestor) -> QRect:
    return QRect(widget.mapTo(ancestor, QPoint(0, 0)), widget.size())


def _assert_reachable(app, page: SettingsPage, widget) -> None:
    page._scroll_area.ensureWidgetVisible(widget, 0, 12)
    for _ in range(3):
        app.processEvents()
    visible = _rect_in(widget, page._scroll_area.viewport())
    assert page._scroll_area.viewport().rect().contains(visible)


def _assert_download_controls_fit(app, page: SettingsPage) -> None:
    card_rect = page.update_card.rect()
    progress_rect = _rect_in(page.update_progress_panel, page.update_card)
    assert card_rect.contains(progress_rect)
    assert page.update_progress.width() > 0
    assert page.update_progress.height() > 0
    assert page.update_cancel_button.width() > 0
    assert page.update_cancel_button.height() > 0
    progress_bar = _rect_in(page.update_progress, page.update_progress_panel)
    cancel = _rect_in(page.update_cancel_button, page.update_progress_panel)
    assert page.update_progress_panel.rect().contains(progress_bar)
    assert page.update_progress_panel.rect().contains(cancel)
    assert not progress_bar.intersects(cancel)
    assert progress_bar.right() < cancel.left()
    _assert_reachable(app, page, page.update_progress)
    _assert_reachable(app, page, page.update_cancel_button)


@pytest.mark.parametrize("theme_name,scale,size", APPEARANCE_CASES)
@pytest.mark.parametrize("result,source,source_label,origin", SOURCE_CASES)
def test_update_result_shows_source_actions_and_reachable_layout(
    app, make_page, theme_name, scale, size, result, source, source_label, origin
):
    page = make_page(theme_name, scale, size)
    result = deepcopy(result)
    page.show_update_result(result)
    for _ in range(3):
        app.processEvents()

    assert page.update_status.text() == (
        f"发现新版本 {result['latest']}（当前 v{result['current']}）{origin}"
    )
    assert page.update_status.property("tone") == "warn"
    assert page.update_status.isVisibleTo(page)
    assert page.update_status.wordWrap() is True
    assert page.update_notes.text() == result["body"]
    assert page.update_notes.isVisibleTo(page)
    assert not page.update_notes_scroll.isHidden()
    assert not page.update_notes.isHidden()

    assert page.update_check_button.isVisibleTo(page)
    assert page.update_check_button.isEnabled()
    assert page.update_check_button.text() == "检查更新"
    assert page.update_repo_input.isEnabled()
    assert page.update_download_button.isVisibleTo(page)
    assert page.update_download_button.isEnabled()
    assert page.update_download_button.text() == "打开发布页"
    assert page.update_download_button.property("url") == result["html_url"]
    assert page.update_install_button.isVisibleTo(page)
    assert page.update_install_button.isEnabled()
    assert page.update_install_button.text() == "下载并安装更新"
    assert page.update_progress_panel.isHidden()
    assert page.update_progress.value() == 0
    assert page.update_cancel_button.isEnabled()

    card_rect = page.update_card.rect()
    download_rect = _rect_in(page.update_download_button, page.update_card)
    install_rect = _rect_in(page.update_install_button, page.update_card)
    assert card_rect.contains(download_rect)
    assert card_rect.contains(install_rect)
    assert not download_rect.intersects(install_rect)
    assert page.update_card.width() <= page._scroll_area.viewport().width()
    assert page._scroll_area.horizontalScrollBar().maximum() == 0
    for button in (
        page.update_check_button,
        page.update_download_button,
        page.update_install_button,
    ):
        _assert_reachable(app, page, button)

    checked: list[str] = []
    opened: list[str] = []
    installed: list[bool] = []
    page.updateCheckRequested.connect(checked.append)
    page.updateOpenRequested.connect(opened.append)
    page.updateInstallRequested.connect(lambda: installed.append(True))
    page.update_check_button.click()
    page.update_download_button.click()
    page.update_install_button.click()
    assert checked == ["DeanClock/ADOFAI-GO"]
    assert opened == [result["html_url"]]
    assert installed == [True]
    assert page.update_github_button.isVisibleTo(page) == (source == "cnb")
    if source == "cnb":
        _assert_reachable(app, page, page.update_github_button)
        backup = _rect_in(page.update_github_button, page.update_card)
        assert not (backup.intersects(install_rect) or backup.intersects(download_rect))
        page.update_github_button.click()
        assert opened[-1] == "https://github.com/DeanClock/ADOFAI-GO/releases/latest"

    page.show_update_result(
        {
            "source": source,
            "has_update": False,
            "latest": "v0.18.1",
            "current": "0.18.1",
            "body": "不应显示的更新说明",
            "html_url": result["html_url"],
            "assets": deepcopy(result["assets"]),
        }
    )
    assert page.update_status.text() == (
        "未发现新版本（当前 v0.18.1，最新 Release v0.18.1）"
        f"{origin}"
    )
    assert page.update_status.property("tone") == "ok"
    assert page.update_notes_scroll.isHidden()
    assert page.update_notes.isHidden()
    assert page.update_download_button.isHidden()
    assert page.update_github_button.isHidden()
    assert page.update_install_button.isHidden()
    assert page.update_progress_panel.isHidden()
    assert page.update_progress.value() == 0
    assert page.update_check_button.isEnabled()
    assert page.update_check_button.text() == "检查更新"
    assert page.update_repo_input.isEnabled()
    assert page.update_install_button.isEnabled()
    assert page.update_install_button.text() == "下载并安装更新"
    assert source_label in page.update_status.text()


@pytest.mark.parametrize("theme_name,scale,size", APPEARANCE_CASES)
@pytest.mark.parametrize("result,source,source_label,origin", SOURCE_CASES)
def test_progress_cancel_and_verified_source_remain_attributed(
    app, make_page, theme_name, scale, size, result, source, source_label, origin
):
    page = make_page(theme_name, scale, size)
    result = deepcopy(result)
    cancelled: list[bool] = []
    page.updateCancelRequested.connect(lambda: cancelled.append(True))
    page.show_update_result(result)

    page.set_update_download_started()
    for _ in range(3):
        app.processEvents()
    assert not page.update_progress_panel.isHidden()
    assert page.update_progress_panel.isVisibleTo(page)
    assert page.update_progress.value() == 0
    assert page.update_install_button.text() == "下载中…"
    assert not page.update_install_button.isEnabled()
    assert not page.update_check_button.isEnabled()
    assert not page.update_repo_input.isEnabled()
    assert page.update_cancel_button.isEnabled()
    assert page.update_status.text() == "正在下载更新包…"
    _assert_download_controls_fit(app, page)

    page.set_update_download_progress(5 * 1024 * 1024, 10 * 1024 * 1024)
    assert page.update_progress.value() == 50
    assert "正在下载更新包：50%" in page.update_status.text()
    assert "MB" in page.update_status.text()
    page.set_update_download_progress(2 * 1024 * 1024, 0)
    assert page.update_progress.value() == 50
    assert "正在下载更新包：2.0 MB" == page.update_status.text()
    page.set_update_download_stage("checksum")
    assert page.update_status.text() == "正在校验 SHA256…"
    assert page.update_progress.value() == 50

    _assert_reachable(app, page, page.update_cancel_button)
    page.update_cancel_button.click()
    assert cancelled == [True]
    assert not page.update_cancel_button.isEnabled()
    assert page.update_status.text() == "正在取消下载…"
    page.set_update_download_cancelled()
    assert page.update_progress_panel.isHidden()
    assert page.update_progress.value() == 0
    assert page.update_cancel_button.isEnabled()
    assert page.update_install_button.isEnabled()
    assert page.update_install_button.text() == "下载并安装更新"
    assert page.update_check_button.isEnabled()
    assert page.update_repo_input.isEnabled()
    assert page.update_status.text() == "已取消下载更新"

    page.show_update_result(result)
    assert f"发现新版本 {result['latest']}" in page.update_status.text()
    assert origin in page.update_status.text()
    page.set_update_download_started()
    page.set_update_download_progress(1024, 1024)
    assert page.update_progress.value() == 100
    page.set_update_download_stage("checksum")
    page.set_update_download_finished(
        {"source": source, "checksum_verified": True}
    )
    assert page.update_status.text() == (
        f"更新包已下载并通过 SHA256 校验（{source_label}），"
        "关闭窗口时可选择安装或保留"
    )
    assert page.update_status.property("tone") == "ok"
    assert page.update_progress.value() == 100
    assert page.update_progress_panel.isHidden()
    assert page.update_cancel_button.isEnabled()
    assert page.update_install_button.text() == "已下载"
    assert not page.update_install_button.isEnabled()
    assert page.update_check_button.isEnabled()
    assert page.update_repo_input.isEnabled()

    if source == "cnb":
        page.show_update_result(result)
        page.set_update_download_started()
        page.set_update_download_progress(50, 100)
        assert page.update_progress.value() == 50
        page.set_update_download_stage("github")
        assert page.update_progress.value() == 0
        assert page.update_status.text() == (
            "国内源暂不可用，正在从 GitHub 下载同一版本…"
        )
        assert page.update_install_button.text() == "下载中…"
        assert not page.update_check_button.isEnabled()
        page.set_update_download_progress(75, 100)
        assert page.update_progress.value() == 75
        page.set_update_download_stage("checksum")
        page.set_update_download_finished(
            {"source": "github", "checksum_verified": True}
        )
        assert "（GitHub）" in page.update_status.text()
        assert "（CNB）" not in page.update_status.text()
        assert "SHA256" in page.update_status.text()
        assert page.update_status.property("tone") == "ok"



@pytest.mark.parametrize("theme_name,scale,size", APPEARANCE_CASES)
def test_long_notes_and_manual_fallback(app, make_page, theme_name, scale, size):
    page = make_page(theme_name, scale, size)
    page.show_update_result(dict(CNB_RESULT, body="国内更新支持取消下载。" * 700))
    for area in (size, (1280, 860), (960, 640), size):
        page.resize(*area)
        app.processEvents()
        _assert_reachable(app, page, page.update_install_button)
        _assert_reachable(app, page, page.update_github_button)
        assert page._scroll_area.horizontalScrollBar().maximum() == 0
    page.show_update_result(dict(GITHUB_RESULT, assets=[], manual_only=True))
    assert "手动下载" in page.update_status.text()
    assert page.update_install_button.isHidden() and not page.update_download_button.isHidden()
    page.set_update_error("两个来源暂不可用")
    assert not page.update_github_button.isHidden()
    page.update_repo_input.setText("example/custom")
    page.set_update_error("自定义仓库不可用")
    assert page.update_github_button.isHidden()


def test_short_viewport_reveals_active_button_without_manual_scroll(app, make_page):
    page = make_page("light", 125, (960, 640))
    page._scroll_area.setFixedHeight(377)
    page.show_update_result(deepcopy(CNB_RESULT))
    page.focus_update_section()
    viewport = page._scroll_area.viewport()
    for _ in range(4):
        app.processEvents()
    assert viewport.rect().contains(_rect_in(page.update_install_button, viewport))
    page.set_update_download_started()
    for _ in range(4):
        app.processEvents()
    assert viewport.rect().contains(_rect_in(page.update_cancel_button, viewport))
