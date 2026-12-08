from __future__ import annotations

from copy import deepcopy
import socket

import pytest
from PySide6.QtCore import QEvent, QRect, Qt, QTimer
from PySide6.QtGui import QColor, QPalette, QTextCursor
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QPlainTextEdit,
)

from adofai_publisher.config import Settings
from adofai_publisher.disclaimer import DISCLAIMER_TEXT, DISCLAIMER_TITLE
from adofai_publisher.ui.pages import SettingsPage
from adofai_publisher.ui.theme import apply_appearance, tokens_for


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    application = QApplication.instance() or QApplication([])
    apply_appearance({"theme": "dark", "text_scale": 100}, application)
    yield application
    apply_appearance({"theme": "dark", "text_scale": 100}, application)


@pytest.fixture
def page(app, tmp_path):
    settings = Settings(tmp_path / "settings.json")
    settings.save()
    widget = SettingsPage(settings)
    widget.resize(1000, 800)
    widget.show_tab("about")
    widget.show()
    widget.activateWindow()
    app.processEvents()
    widget._scroll_area.ensureWidgetVisible(widget.disclaimer_button)
    app.processEvents()
    yield widget
    widget.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def _open_disclaimer(app, page, inspect, activation="mouse"):
    errors = []
    opened = []
    timer = QTimer()

    def inspect_modal():
        dialog = app.activeModalWidget()
        if dialog is None:
            return
        timer.stop()
        opened.append(dialog)
        try:
            assert isinstance(dialog, QDialog)
            assert dialog.objectName() == "DisclaimerDialog"
            assert dialog.isVisible()
            app.processEvents()
            inspect(dialog)
        except BaseException as error:
            errors.append(error)
        finally:
            if dialog.isVisible():
                dialog.reject()

    timer.timeout.connect(inspect_modal)
    timer.start(0)
    try:
        if activation == "mouse":
            QTest.mouseClick(page.disclaimer_button, Qt.MouseButton.LeftButton)
        else:
            page.disclaimer_button.setFocus(Qt.FocusReason.TabFocusReason)
            app.processEvents()
            assert page.disclaimer_button.hasFocus()
            QTest.keyClick(page.disclaimer_button, activation)
        app.processEvents()
    finally:
        timer.stop()
    assert len(opened) == 1
    if errors:
        raise errors[0]
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def _text(dialog):
    editor = dialog.findChild(QPlainTextEdit, "DisclaimerText")
    assert editor is not None
    return editor


def _close_button(dialog):
    buttons = dialog.findChild(QDialogButtonBox)
    assert buttons is not None
    button = buttons.button(QDialogButtonBox.StandardButton.Close)
    assert button is not None
    return button


def test_about_keeps_version_author_order_and_exact_test_acknowledgements(page):
    card = page.about_acknowledgements.parentWidget()
    assert card is page.about_author_links.parentWidget()
    assert [card.body.itemAt(index).layout().itemAt(0).widget().text() for index in range(3)] == [
        "版本", "原作者", "鸣谢",
    ]
    assert page.about_acknowledgements.text() == (
        "感谢 usr-5F、无可救药sensei、阿门天天祷、月正向山倾 参与测试，"
        "为问题发现与体验改进提供宝贵反馈。"
    )
    assert page.about_acknowledgements.wordWrap()
    assert any(
        label.text() == "本地管理资料，按所用功能连接相应平台。"
        for label in card.findChildren(QLabel)
    )
    assert page.disclaimer_button.text() == "免责声明与使用须知"
    assert page.disclaimer_button.objectName() == "GhostButton"
    assert page.disclaimer_button.focusPolicy() & Qt.FocusPolicy.TabFocus
    assert page.findChildren(QDialog, "DisclaimerDialog") == []


def test_mouse_opens_full_read_only_copyable_text_with_independent_scroll(app, page):
    outer_scroll = page._scroll_area.verticalScrollBar().value()

    def inspect(dialog):
        assert dialog.windowTitle() == DISCLAIMER_TITLE
        editor = _text(dialog)
        assert editor.toPlainText() == DISCLAIMER_TEXT
        assert editor.isReadOnly()
        assert editor.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByMouse
        assert editor.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByKeyboard
        editor.setFocus()
        QTest.keyClicks(editor, "must not replace disclaimer")
        assert editor.toPlainText() == DISCLAIMER_TEXT
        QTest.keyClick(editor, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        assert editor.textCursor().hasSelection()
        QTest.keyClick(editor, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
        assert app.clipboard().text() == DISCLAIMER_TEXT
        QTest.keyClick(editor, Qt.Key.Key_End, Qt.KeyboardModifier.ControlModifier)
        assert editor.textCursor().atEnd()
        assert editor.verticalScrollBar().maximum() > 0
        assert editor.cursorRect().intersects(editor.viewport().rect())
        QTest.keyClick(editor.verticalScrollBar(), Qt.Key.Key_End)
        assert editor.verticalScrollBar().value() == editor.verticalScrollBar().maximum()
        assert page._scroll_area.verticalScrollBar().value() == outer_scroll
        button = _close_button(dialog)
        assert button.text() == "关闭"
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        assert not dialog.isVisible()

    _open_disclaimer(app, page, inspect)


@pytest.mark.parametrize("key", [Qt.Key.Key_Space, Qt.Key.Key_Return])
def test_keyboard_opens_dialog_and_escape_closes_from_text(app, page, key):
    def inspect(dialog):
        editor = _text(dialog)
        editor.setFocus()
        assert editor.hasFocus()
        QTest.keyClick(editor, Qt.Key.Key_Escape)
        assert not dialog.isVisible()
        assert dialog.result() == QDialog.DialogCode.Rejected

    _open_disclaimer(app, page, inspect, activation=key)


def test_repeated_open_close_destroys_dialog_and_editor(app, page):
    initial_editors = len(page.findChildren(QPlainTextEdit))
    destroyed_dialogs = []
    destroyed_editors = []

    def inspect(dialog):
        assert len(page.findChildren(QDialog, "DisclaimerDialog")) == 1
        dialog.destroyed.connect(lambda: destroyed_dialogs.append(True))
        _text(dialog).destroyed.connect(lambda: destroyed_editors.append(True))
        QTest.mouseClick(_close_button(dialog), Qt.MouseButton.LeftButton)

    for index in range(5):
        _open_disclaimer(app, page, inspect)
        assert len(destroyed_dialogs) == index + 1
        assert len(destroyed_editors) == index + 1
        assert page.findChildren(QDialog, "DisclaimerDialog") == []
        assert len(page.findChildren(QPlainTextEdit)) == initial_editors


@pytest.mark.parametrize("dirty", [False, True])
def test_reading_does_not_save_connect_or_change_settings_and_dirty_state(
    app, page, monkeypatch, dirty
):
    if dirty:
        page.title_template.setText("尚未保存的合成标题 {song}")
        page._refresh_dirty_hint()
    baseline_values = deepcopy(page.collect())
    baseline_settings = deepcopy(page.settings._data)
    baseline_file = page.settings.path.read_bytes()
    baseline_hint = page.dirty_hint.text()
    baseline_dirty = page.is_dirty()
    saves = []
    page.persist_settings_callback = lambda values: saves.append(values) or True
    saved = QSignalSpy(page.saved)
    updates = QSignalSpy(page.updateCheckRequested)
    logins = QSignalSpy(page.loginRequested)

    def forbidden_network(*args, **kwargs):
        raise AssertionError("阅读免责声明不应联网")

    def forbidden_save(*args, **kwargs):
        raise AssertionError("阅读免责声明不应保存设置")

    monkeypatch.setattr(socket.socket, "connect", forbidden_network)
    monkeypatch.setattr(socket, "create_connection", forbidden_network)
    monkeypatch.setattr(page.settings, "save", forbidden_save)

    def inspect(dialog):
        editor = _text(dialog)
        editor.moveCursor(QTextCursor.MoveOperation.End)
        editor.selectAll()
        editor.copy()
        QTest.keyClick(editor, Qt.Key.Key_Escape)

    _open_disclaimer(app, page, inspect)
    assert page.collect() == baseline_values
    assert page.settings._data == baseline_settings
    assert page.settings.path.read_bytes() == baseline_file
    assert page.is_dirty() is baseline_dirty is dirty
    assert page.dirty_hint.text() == baseline_hint
    assert saves == []
    assert saved.count() == updates.count() == logins.count() == 0


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("scale", [100, 200])
def test_dialog_inherits_theme_and_fits_available_screen(app, page, monkeypatch, theme, scale):
    apply_appearance({"theme": theme, "text_scale": scale}, app)
    available = QRect(80, 40, 640, 480)

    class Screen:
        def availableGeometry(self):
            return available

    monkeypatch.setattr(page, "screen", lambda: Screen())

    def inspect(dialog):
        editor = _text(dialog)
        assert dialog.styleSheet() == editor.styleSheet() == ""
        assert editor.palette().color(QPalette.ColorRole.Text) == QColor(tokens_for(theme).ink)
        assert available.contains(dialog.geometry())
        assert dialog.minimumSizeHint().height() < available.height()
        assert dialog.minimumSizeHint().width() < available.width()
        assert editor.verticalScrollBar().maximum() > 0
        assert editor.viewport().height() > 0
        editor.moveCursor(QTextCursor.MoveOperation.End)
        assert editor.textCursor().atEnd()
        assert editor.cursorRect().intersects(editor.viewport().rect())
        QTest.keyClick(editor.verticalScrollBar(), Qt.Key.Key_End)
        assert editor.verticalScrollBar().value() == editor.verticalScrollBar().maximum()
        QTest.mouseClick(_close_button(dialog), Qt.MouseButton.LeftButton)

    _open_disclaimer(app, page, inspect)
