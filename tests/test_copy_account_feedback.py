"""文案卡片位置与账号状态文案回归，全部使用隔离合成资料。"""

import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QGridLayout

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
def test_publish_resize_keeps_hero_editor_and_review_together(app, workspace, widths):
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
        assert copy_layout.itemAt(0).widget() is copy_card
        assert [copy_layout.itemAt(index).widget() for index in range(copy_layout.count())
                if copy_layout.itemAt(index).widget() is not None] == [copy_card]
        review_layout = page.publish_review.layout()
        assert [review_layout.itemAt(index).widget() for index in range(review_layout.count())
                if review_layout.itemAt(index).widget() is not None] == [page.snippet_card]
        assert page.step_five.layout().itemAt(0).widget() is checks_card
        assert page.step_five.layout().itemAt(1).widget() is page.publish_panel
        assert page.step_five.parentWidget() is page.publish_stage
        assert page.step_four.isVisible() and page.publish_review.isVisible()
        assert page.copy_preview.isVisible()
        assert page.copy_preview.mapTo(page, QPoint()).y() < page.step_four.mapTo(page, QPoint()).y()
        assert not page.step_four.isAncestorOf(page.copy_preview)
        assert page.publish_review.isAncestorOf(page.snippet_card)
        assert all(page.copy_preview.checklist.isAncestorOf(value) for value in page.copy_preview.tuf_values.values())
        switches = getattr(page, "publish_view_buttons", None)
        assert switches is None or not switches.isVisible()
        grid = page.publish_grid
        assert isinstance(grid, QGridLayout)
        widgets = (page.step_four, page.publish_review,
                   page.copy_preview.details, page.copy_preview.checklist)
        positions = []
        for widget in widgets:
            index = grid.indexOf(widget)
            assert index >= 0
            positions.append(grid.getItemPosition(index))
        cards = [QRect(widget.mapTo(page.publish_stage, QPoint()), widget.size())
                 for widget in (copy_card, page.snippet_card, *widgets[2:])]
        if width >= 900:
            assert positions == [(0, 0, 1, 1), (0, 1, 1, 1),
                                 (1, 0, 1, 1), (1, 1, 1, 1)]
            for left, right in ((cards[0], cards[1]), (cards[2], cards[3])):
                assert left.top() == right.top()
                assert left.bottom() == right.bottom()
                assert left.right() < right.left()
            for upper, lower in ((cards[0], cards[2]), (cards[1], cards[3])):
                assert upper.left() == lower.left()
                assert upper.right() == lower.right()
                assert upper.bottom() < lower.top()
        else:
            assert positions == [(row, 0, 1, 1) for row in range(4)]
            assert all(card.left() == cards[0].left() for card in cards)
            assert all(card.right() == cards[0].right() for card in cards)
            assert all(after.top() > before.bottom() for before, after in zip(cards, cards[1:]))
        for view in ("preview", "edit"):
            page.set_publish_view(view)
            app.processEvents()
            assert page.title_input.isVisible() and page.snippet_card.isVisible()
            assert page.copy_preview.isVisible() and page.publish_review.isVisible()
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


@pytest.mark.parametrize("widths", ((1280, 800), (800, 1280)))
@pytest.mark.parametrize("field", ("desc_input", "tags_input"))
def test_snippet_mouse_click_replaces_selection_after_layout_change(app, workspace, widths, field):
    page = workspace
    page.settings.set("copy_snippets", [{"text": "合成词条", "group": "自定义"}])
    page.refresh_snippets()
    page.resize(widths[0], 900)
    page.show()
    page.windowHandle().requestActivate()
    page.open_stage("publish")
    editor = getattr(page, field)
    if field == "desc_input":
        editor.setPlainText("前文 替换 后文")
        cursor = editor.textCursor()
        cursor.setPosition(3)
        cursor.setPosition(5, QTextCursor.MoveMode.KeepAnchor)
        editor.setTextCursor(cursor)
    else:
        editor.setText("前文 替换 后文")
        editor.setSelection(3, 2)
    editor.setFocus()
    app.processEvents()
    page.resize(widths[1], 900)
    app.processEvents()
    button = page._snippet_buttons[0]
    page.stack_scroll.ensureWidgetVisible(page.snippet_scroll, 0, 0)
    page.snippet_scroll.ensureWidgetVisible(button, 0, 0)
    app.processEvents()
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    app.processEvents()
    snapshot = page._snapshot()
    if field == "desc_input":
        assert editor.toPlainText() == "前文 合成词条 后文"
        assert page.copy_preview.preview_desc.text() == snapshot.description == editor.toPlainText()
    else:
        assert editor.text() == "前文 合成词条 后文"
        assert snapshot.tags == ["前文 合成词条 后文"]
    assert editor.hasFocus()
    assert button.isChecked()


@pytest.mark.parametrize("width", (1280, 800))
def test_many_snippets_scroll_without_growing_card_and_last_item_inserts(app, workspace, width):
    page = workspace
    page.resize(width, 900)
    page.show()
    page.windowHandle().requestActivate()
    page.open_stage("publish")
    page.settings.set("copy_snippets", [{"text": "首个合成词条", "group": "自定义"}])
    page.refresh_snippets()
    for _ in range(4):
        app.processEvents()
    cards = (page.title_input.parentWidget(), page.snippet_card,
             page.copy_preview.details, page.copy_preview.checklist)
    heights = [card.height() for card in cards]
    scroll_height = page.snippet_scroll.height()
    snippets = [{"text": f"合成词条{index:03d}", "group": "自定义"} for index in range(100)]
    snippets[1]["text"] = "很长的自定义词条" * 3
    page.settings.set("copy_snippets", snippets)
    page.refresh_snippets()
    for _ in range(4):
        app.processEvents()
    assert len(page._snippet_buttons) == len(snippets)
    assert [card.height() for card in cards] == heights
    assert page.snippet_scroll.height() == scroll_height
    assert page.snippet_scroll.horizontalScrollBar().maximum() == 0
    long_button = page._snippet_buttons[1]
    assert long_button.height() > page._snippet_buttons[0].height()
    assert page.snippet_scroll.widget().rect().contains(long_button.geometry())
    assert not long_button.geometry().intersects(page._snippet_buttons[2].geometry())
    scrollbar = page.snippet_scroll.verticalScrollBar()
    assert scrollbar.maximum() > 0

    for button in (page._snippet_buttons[0], page._snippet_buttons[-1]):
        page.title_input.setText("替换 保留")
        page.title_input.setSelection(0, 2)
        page.title_input.setFocus()
        app.processEvents()
        page.stack_scroll.ensureWidgetVisible(page.snippet_scroll, 0, 0)
        page.snippet_scroll.ensureWidgetVisible(button, 0, 0)
        for _ in range(4):
            app.processEvents()
        viewport = page.snippet_scroll.viewport()
        assert viewport.rect().contains(QRect(button.mapTo(viewport, QPoint()), button.size()))
        assert page.stack_scroll.viewport().rect().contains(
            button.mapTo(page.stack_scroll.viewport(), button.rect().center())
        )
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert page.title_input.text() == f"{button.text()} 保留"
        assert page.copy_preview.preview_title.text() == page.title_input.text()
        assert page.title_input.hasFocus()
        assert button.isChecked()
        assert [card.height() for card in cards] == heights

    page.settings.set("copy_snippets", [])
    page.refresh_snippets()
    for _ in range(4):
        app.processEvents()
    assert not page._snippet_buttons
    assert [card.height() for card in cards] == heights
    assert page.snippet_scroll.verticalScrollBar().maximum() == 0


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
