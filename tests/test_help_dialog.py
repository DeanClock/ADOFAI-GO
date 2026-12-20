"""快捷帮助、反馈内容边界和首次使用入口的离线回归。"""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QEvent, QPoint, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from adofai_publisher.config import Settings
from adofai_publisher.modules import MODULES, ModuleManager
from adofai_publisher.ui import help_dialog as help_ui
from adofai_publisher.ui.main_window import MainWindow
from adofai_publisher.ui.theme import apply_appearance


@pytest.fixture
def shell(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    monkeypatch.setattr(MainWindow, "_ensure_online_browse", lambda *_: None)
    monkeypatch.setattr(MainWindow, "_start_worker", lambda *a, **k: pytest.fail("帮助禁止启动任务"))
    app = QApplication.instance() or QApplication([])
    settings = Settings(tmp_path / "settings.json")
    settings.update({"auto_check_updates": False, "game_hotkey_enabled": False,
                     "reduce_motion": True, "restore_last_draft": False,
                     "umm_game_dir": str(tmp_path), "obs_password": "NEVER_SEND"})
    ModuleManager(settings).apply(set(MODULES), ["library", "settings"])
    window = MainWindow(settings)
    window.show()
    window.activateWindow()
    app.processEvents()
    opened, copied = [], []
    monkeypatch.setattr(help_ui, "QDesktopServices", SimpleNamespace(openUrl=lambda url: opened.append(url.toString()) or True))
    monkeypatch.setattr(help_ui, "QGuiApplication", SimpleNamespace(clipboard=lambda: SimpleNamespace(setText=copied.append)))
    yield app, window, opened, copied
    for dialog in window.findChildren(help_ui.HelpDialog):
        dialog.reject()
    window.close()
    window.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    apply_appearance({"theme": "dark", "text_scale": 100}, app)


def show_help(app, window):
    window.help_button.click()
    for _ in range(3):
        app.processEvents()
    dialog = window.findChild(help_ui.HelpDialog)
    assert dialog is not None and dialog.isVisible()
    return dialog


def test_manual_feedback_only(shell):
    app, window, opened, copied = shell
    window.open_page("settings", "about")
    window.page_title.setText("私人标题 NEVER_SEND")
    window.status_line.show_message("私人错误 NEVER_SEND")
    dialog = show_help(app, window)
    assert dialog.topic.currentData() == "update"
    dialog.tabs.button(1).click()
    initial = dialog.preview.toPlainText()
    assert "设置" in initial and "更新与关于" in initial and "复现步骤" in initial
    assert not dialog.diagnostics.isChecked() and "Python" not in initial
    assert dialog.preview.isReadOnly()
    assert not copied and not opened
    dialog.diagnostics.click()
    enriched = dialog.preview.toPlainText()
    assert "Python" in enriched and "NEVER_SEND" not in enriched
    assert not copied and not opened
    dialog.copy.click()
    assert copied == [enriched] and not opened
    dialog.issues.click()
    assert opened == ["https://github.com/DeanClock/ADOFAI-GO/issues"] and copied == [enriched]
    dialog.diagnostics.click()
    assert dialog.preview.toPlainText() == initial
    dialog.tabs.button(2).click()
    dialog.copy.click()
    assert "希望改进" in copied[-1] and "复现步骤" not in copied[-1]
    assert "NEVER_SEND" not in repr(copied) and str(window.settings.path) not in repr(copied)
    assert not window._workspace_page and not window._library_page and not window._umm_page


def test_f1_is_available_with_no_optional_modules(shell, monkeypatch):
    app, window, opened, copied = shell
    window.modules.apply(set(), ["settings"])
    window._apply_module_views()
    window.open_page("home")
    app.processEvents()
    assert window.help_button.isVisible() and not window._accounts.isVisible()
    QTest.keyClick(window, Qt.Key.Key_F1)
    app.processEvents()
    dialog = window.findChild(help_ui.HelpDialog)
    assert dialog and dialog.isVisible()
    dialog.topic.setCurrentIndex(dialog.topic.findData("online"))
    manage = Mock()
    monkeypatch.setattr(window, "_manage_modules", manage)
    dialog.go.click()
    manage.assert_called_once_with()
    assert window._library_page is None
    assert not opened and not copied


@pytest.mark.parametrize("theme", ["dark", "light"])
@pytest.mark.parametrize("scale", [100, 125])
def test_theme_compact_layout_and_reset(shell, theme, scale):
    app, window, opened, copied = shell
    apply_appearance({"theme": theme, "text_scale": scale}, app)
    for width, height in ((1280, 860), (960, 640), (1280, 860)):
        window.resize(width, height)
        for _ in range(3):
            app.processEvents()
        help_box = QRect(window.help_button.mapTo(window, QPoint()), window.help_button.size())
        assert window.rect().contains(help_box)
        assert not help_box.intersects(QRect(window._accounts.mapTo(window, QPoint()), window._accounts.size()))
        assert window.help_button.width() >= window.help_button.fontMetrics().horizontalAdvance(window.help_button.text())
    dialog = show_help(app, window)
    for size in ((660, 560), (480, 410), (660, 560)):
        dialog.resize(*size)
        for tab in (0, 1, 2):
            dialog.tabs.button(tab).click()
            for _ in range(3):
                app.processEvents()
            controls = [dialog.close_button] + ([dialog.copy, dialog.issues] if tab else [])
            boxes = []
            for button in controls:
                box = QRect(button.mapTo(dialog, QPoint()), button.size())
                assert dialog.rect().contains(box) and button.isVisible()
                assert not any(b.intersects(box) for b in boxes)
                assert button.width() >= button.fontMetrics().horizontalAdvance(button.text())
                boxes.append(box)
            assert dialog.scroll.horizontalScrollBar().maximum() == 0
    dialog.diagnostics.click()
    dialog.reject()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    fresh = show_help(app, window)
    assert fresh.tabs.checkedId() == 0 and not fresh.diagnostics.isChecked()
    assert not opened and not copied


def test_help_navigation_uses_existing_page_route(shell):
    app, window, opened, copied = shell
    dialog = show_help(app, window)
    dialog.topic.setCurrentIndex(dialog.topic.findData("data"))
    dialog.go.click()
    app.processEvents()
    assert window.stack.currentWidget() is window.settings_page
    assert window.settings_page.current_tab == "data"
    assert not opened and not copied


@pytest.mark.parametrize("page,section,expected", [
    ("workspace", "performance", "谱面与成绩"),
    ("library", "local", "本地谱面"),
    ("library", "online", "在线"),
])
def test_help_reads_current_tab_only(shell, page, section, expected):
    app, window, *_ = shell
    window.open_page(page, section if page == "library" else "", stage=section)
    app.processEvents()
    dialog = show_help(app, window)
    dialog.tabs.button(1).click()
    assert expected in dialog.preview.toPlainText()
