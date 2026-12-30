import pytest

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QFocusEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QLineEdit, QMenu, QScrollArea, QWidget

from adofai_publisher.ui import interactions, motion, shell, widgets
from adofai_publisher.ui.theme import theme_bus


@pytest.fixture
def app(monkeypatch, tmp_path):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    application = QApplication.instance() or QApplication([])
    yield application
    application.processEvents()


def test_switch_is_immediate_and_discards_snapshot_on_resize(app, monkeypatch):
    monkeypatch.setattr(shell, "animations_enabled", lambda: True)
    stack = shell.AnimatedStack()
    for _ in range(3):
        stack.addWidget(QWidget())
    stack.show()
    app.processEvents()
    stack.setCurrentIndex(1)
    assert stack.currentIndex() == 1
    assert stack._animation.duration() == motion.PAGE_MS
    overlay = stack._overlay
    assert overlay.testAttribute(Qt.WA_TransparentForMouseEvents)
    stack.setCurrentIndex(2)
    assert stack.currentIndex() == 2 and overlay.isHidden()
    stack.resize(stack.width() + 24, stack.height())
    assert stack._overlay is None and stack._animation is None
    stack.close()


@pytest.mark.parametrize("widget_type", [QMenu, QDialog])
def test_popup_finishes_on_hide_and_motion_change(app, monkeypatch, widget_type):
    monkeypatch.setattr(interactions, "animations_enabled", lambda: True)
    popup = widget_type()
    popup.setObjectName("ScanReportDialog")
    handler = interactions.PointerCursorFilter()
    handler.eventFilter(popup, QEvent(QEvent.Show))
    anim = popup._stellar_fade
    assert anim.duration() == (motion.HOVER_MS if widget_type is QMenu else motion.POPUP_MS)
    handler.eventFilter(popup, QEvent(QEvent.Hide))
    assert not anim.state() == anim.State.Running
    assert popup.windowOpacity() == 1
    handler.eventFilter(popup, QEvent(QEvent.Show))
    assert popup._stellar_fade is anim
    monkeypatch.setattr(interactions, "animations_enabled", lambda: False)
    theme_bus().changed.emit("dark")
    assert popup.windowOpacity() == 1
    assert anim.state() == anim.State.Stopped
    popup.close()


def test_no_fade_in_reduced_mode_or_for_custom_opacity(app, monkeypatch):
    dialog = QDialog()
    dialog.setObjectName("ChartDetailDialog")
    handler = interactions.PointerCursorFilter()
    monkeypatch.setattr(interactions, "animations_enabled", lambda: False)
    handler.eventFilter(dialog, QEvent(QEvent.Show))
    assert not hasattr(dialog, "_stellar_fade")
    dialog.setWindowOpacity(0.7)
    monkeypatch.setattr(interactions, "animations_enabled", lambda: True)
    handler.eventFilter(dialog, QEvent(QEvent.Show))
    assert not hasattr(dialog, "_stellar_fade")
    assert dialog.windowOpacity() == pytest.approx(0.7, abs=0.01)


def test_repeat_during_exit_keeps_toast_and_reduced_mode_stays_visible(app, monkeypatch):
    host = QWidget()
    host.show()
    toast = widgets.Toast(host)
    monkeypatch.setattr(widgets, "animations_enabled", lambda: True)
    toast.show_message("完成", "ok")
    toast.animation.setCurrentTime(toast.animation.duration())
    toast._fade_out()
    toast.animation.setCurrentTime(50)
    toast.show_message("完成", "ok")
    assert toast.animation is None and toast._effect.opacity() == 1
    toast.show_message("警告", "warn")
    toast._fade_out()
    monkeypatch.setattr(widgets, "animations_enabled", lambda: False)
    theme_bus().changed.emit("dark")
    assert toast.animation is None and toast._effect.opacity() == 1
    assert toast.isVisible() and toast.text() == "警告"
    host.close()


def test_keyboard_focus_reveals_field_without_moving_on_mouse_focus(app):
    panel = QScrollArea()
    panel.resize(320, 160)
    content = QWidget()
    content.resize(260, 900)
    control = QLineEdit(content)
    control.setFixedSize(200, 42)
    control.move(8, 812)
    panel.setWidget(content)
    panel.show()
    app.processEvents()
    handler = interactions.PointerCursorFilter()
    panel.verticalScrollBar().setValue(0)
    handler.eventFilter(control, QFocusEvent(QEvent.FocusIn, Qt.MouseFocusReason))
    assert panel.verticalScrollBar().value() == 0
    handler.eventFilter(control, QFocusEvent(QEvent.FocusIn, Qt.BacktabFocusReason))
    assert panel.verticalScrollBar().value() > 0
    assert control.visibleRegion().boundingRect() == control.rect()
    panel.close()


def test_settings_shortcuts_keep_form_values(app, tmp_path, monkeypatch):
    from adofai_publisher.config import Settings
    from adofai_publisher.ui.main_window import MainWindow
    settings = Settings(tmp_path / "settings.json")
    settings.update({"auto_check_updates": False, "restore_last_draft": False,
                     "reduce_motion": True, "game_hotkey_enabled": False,
                     "umm_game_dir": str(tmp_path)})
    monkeypatch.setattr(MainWindow, "_start_worker", lambda *args, **kwargs: None)
    w = MainWindow(settings)
    try:
        w.show()
        w.activateWindow()
        app.processEvents()
        QTest.keyClick(w, Qt.Key_Comma, Qt.ControlModifier)
        app.processEvents()
        page = w.settings_page
        assert w.stack.currentWidget() is page
        field = app.focusWidget()
        assert isinstance(field, QLineEdit) and page.isAncestorOf(field)
        assert not page.is_dirty()
        page.reduce_motion_check.toggle()
        page.reduce_motion_check.setFocus()
        QTest.keyClick(page.reduce_motion_check, Qt.Key_F, Qt.ControlModifier)
        assert field.hasFocus()
        assert not page.reduce_motion_check.isChecked() and page.is_dirty()
    finally:
        w.settings_page.discard_changes()
        w.close()
