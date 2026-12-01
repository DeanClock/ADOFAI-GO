"""Deterministic Qt geometry regressions, not native Windows DPI acceptance."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("ADOFAI_NO_AUTOLOGIN", "1")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from adofai_publisher.config import Settings
from adofai_publisher.ui.main_window import MainWindow
from adofai_publisher.ui.window_placement import Rect


@pytest.fixture
def small_window(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    screen = Rect(0, 0, 1225, 690)
    monkeypatch.setattr(MainWindow, "_screen_rects", lambda self: ([screen], 0))
    app = QApplication.instance() or QApplication([])
    settings = Settings(tmp_path / "settings.json")
    settings.set("auto_check_updates", False)
    settings.set("game_hotkey_enabled", False)
    window = MainWindow(settings)
    window.show()
    QTest.qWait(180)
    yield app, window, screen
    window.close()
    app.processEvents()


def test_small_screen_minimum_reserves_frame(small_window):
    _, window, screen = small_window
    extra = window.frameGeometry().height() - window.height()
    assert window.minimumHeight() <= screen.height - extra
    assert window.frameGeometry().height() <= screen.height


def test_runtime_move_above_screen_recovers_title(small_window):
    _, window, screen = small_window
    window.move(50, -180)
    QTest.qWait(250)
    assert window.frameGeometry().top() >= screen.y
    assert window.frameGeometry().bottom() < screen.bottom
    QTest.qWait(180)
    assert not window._visibility_timer.isActive()


def test_runtime_valid_position_is_not_recentred(small_window):
    _, window, _ = small_window
    window.resize(1100, 600)
    window.move(75, 35)
    before = window.geometry()
    QTest.qWait(250)
    assert window.geometry() == before


def test_runtime_visible_span_is_not_resized_by_guard(small_window, monkeypatch):
    _, window, _ = small_window
    screens = [Rect(0, 0, 1920, 1080), Rect(1920, 0, 1920, 1080)]
    monkeypatch.setattr(window, "_screen_rects", lambda: (screens, 0))
    window.resize(2200, 800)
    window.move(800, 100)
    before = window.frameGeometry()
    QTest.qWait(300)
    assert window.frameGeometry() == before
    assert not window._visibility_timer.isActive()


def test_recovery_stays_on_negative_secondary(small_window, monkeypatch):
    _, window, screen = small_window
    secondary = Rect(-1600, -900, 1280, 800)
    monkeypatch.setattr(window, "_screen_rects", lambda: ([screen, secondary], 0))
    window.move(-1500, -1030)
    QTest.qWait(250)
    frame = window.frameGeometry()
    assert frame.x() < 0
    assert frame.y() >= secondary.y
    assert frame.bottom() < secondary.bottom


@pytest.mark.parametrize("state", ["showMaximized", "showMinimized", "showFullScreen"])
def test_guard_does_not_change_special_window_states(small_window, state):
    app, window, _ = small_window
    getattr(window, state)()
    app.processEvents()
    before = window.geometry()
    window._enforce_window_visible()
    assert window.geometry() == before


def test_work_area_change_rechecks_minimum_and_size(small_window, monkeypatch):
    _, window, _ = small_window
    smaller = Rect(0, 40, 1225, 620)
    monkeypatch.setattr(window, "_screen_rects", lambda: ([smaller], 0))
    window._schedule_window_visibility_check()
    QTest.qWait(250)
    extra = window.frameGeometry().height() - window.height()
    assert window.minimumHeight() <= smaller.height - extra
    assert window.frameGeometry().height() <= smaller.height
    assert window.frameGeometry().top() >= smaller.y


def test_guard_waits_for_mouse_release(small_window, monkeypatch):
    _, window, _ = small_window
    monkeypatch.setattr(QApplication, "mouseButtons", lambda: Qt.MouseButton.LeftButton)
    window.move(50, -180)
    # Let the platform deliver the move/frame notification before measuring.
    QTest.qWait(30)
    before = window.frameGeometry()
    QTest.qWait(250)
    assert window.frameGeometry() == before
    assert window._visibility_timer.isActive()
    monkeypatch.setattr(QApplication, "mouseButtons", lambda: Qt.MouseButton.NoButton)
    QTest.qWait(250)
    assert window.frameGeometry().top() >= 0


def test_closing_guard_does_not_move_window(small_window):
    _, window, _ = small_window
    window._closing = True
    window.move(50, -180)
    before = window.geometry()
    window._enforce_window_visible()
    assert window.geometry() == before
    window._closing = False
