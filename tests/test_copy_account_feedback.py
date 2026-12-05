"""文案卡片位置与账号状态文案回归，全部使用隔离合成资料。"""

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QBoxLayout

from adofai_publisher.config import Settings
from adofai_publisher.ui.pages import SettingsPage, WorkspacePage


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path / "isolated-profile"))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    return QApplication.instance() or QApplication([])


@pytest.fixture
def workspace(app, tmp_path):
    page = WorkspacePage(Settings(tmp_path / "settings.json"))
    yield page
    page.close()
    page.deleteLater()
    app.processEvents()


@pytest.fixture
def settings_page(app, tmp_path):
    page = SettingsPage(Settings(tmp_path / "settings.json"))
    yield page
    page.close()
    page.deleteLater()
    app.processEvents()


@pytest.mark.parametrize("widths", ((1280, 800, 1280), (800, 1280, 800)))
def test_copy_cards_swap_wide_and_keep_compact_editor_preview(app, workspace, widths):
    page = workspace
    page.show()
    page.open_stage("publish")
    page.title_input.setText("合成标题")
    page.desc_input.setPlainText("合成简介")
    page.tags_input.setText("合成标签")
    copy_card = page.title_input.parentWidget()
    checks_card = page.issue_list.parentWidget()
    for width in widths:
        page.resize(width, 900)
        page.set_publish_view("edit")
        app.processEvents()
        copy_layout = page.step_four.layout()
        review_layout = page.publish_review.layout()
        assert copy_layout.itemAt(0).widget() is copy_card
        assert page.step_five.layout().itemAt(0).widget() is checks_card
        assert page.step_five.layout().itemAt(1).widget() is page.publish_panel
        assert page.publish_stage.layout().indexOf(page.step_five) > 1
        assert page.step_four.isVisible()
        if width >= 900:
            assert page.publish_columns.direction() == QBoxLayout.Direction.LeftToRight
            assert copy_layout.itemAt(1).widget() is page.preview_card
            assert review_layout.itemAt(0).widget() is page.snippet_card
            assert page.preview_card.isVisible() and page.snippet_card.isVisible()
            assert page.preview_card.mapTo(page, QPoint()).y() > copy_card.mapTo(page, QPoint()).y()
            assert page.snippet_card.mapTo(page, QPoint()).x() > page.preview_card.mapTo(page, QPoint()).x()
            assert not page.publish_view_buttons.isVisible()
        else:
            assert page.publish_columns.direction() == QBoxLayout.Direction.TopToBottom
            assert copy_layout.itemAt(1).widget() is page.snippet_card
            assert review_layout.itemAt(0).widget() is page.preview_card
            assert page.publish_view_buttons.isVisible()
            assert page.snippet_card.isVisible()
            assert not page.preview_card.isVisible()
            page.preview_view_button.click()
            app.processEvents()
            assert page.preview_card.isVisible()
            assert not page.step_four.isVisible()
            page.edit_view_button.click()
            app.processEvents()
            assert page.title_input.isVisible() and page.snippet_card.isVisible()
        assert page.copy_preview.preview_title.text() == "合成标题"
        assert page.copy_preview.preview_desc.text() == "合成简介"
        assert page._snapshot().tags == ["合成标签"]


@pytest.mark.parametrize("width", (1280, 800))
def test_snippet_insertion_keeps_selection_and_refreshes_swapped_preview(app, workspace, width):
    page = workspace
    page.settings.set("copy_snippets", [{"text": "合成词条", "group": "自定义"}])
    page.refresh_snippets()
    page.resize(width, 900)
    page.show()
    page.windowHandle().requestActivate()
    page.open_stage("publish")
    page.title_input.setText("替换 保留")
    page.title_input.setSelection(0, 2)
    page.title_input.setFocus()
    app.processEvents()
    button = page._snippet_buttons[0]
    button.setFocus(Qt.FocusReason.TabFocusReason)
    app.processEvents()
    QTest.keyClick(button, Qt.Key.Key_Space)
    app.processEvents()
    assert page.title_input.text() == "合成词条 保留"
    assert page.copy_preview.preview_title.text() == page.title_input.text()
    assert page.title_input.hasFocus()


@pytest.mark.parametrize(
    ("bili", "tuf", "text", "tone"),
    (
        (True, True, "B 站与 TUF 均已登录", "ok"),
        (True, False, "B 站已登录，TUF 未登录", "warn"),
        (False, True, "TUF 已登录，B 站未登录", "warn"),
        (False, False, "双站均未登录", "bad"),
    ),
)
def test_login_status_names_each_platform(settings_page, bili, tuf, text, tone):
    page = settings_page
    page.set_login_status(bili, tuf)
    assert page.login_status.text() == text
    assert page.login_status.property("tone") == tone
