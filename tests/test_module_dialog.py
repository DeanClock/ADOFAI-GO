"""功能设置只编辑草稿，不访问实际配置。"""

import pytest
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QPushButton

from adofai_publisher.modules import ACTIONS, DEFAULT_ACTIONS, MODULES
from adofai_publisher.ui import theme
from adofai_publisher.ui.module_dialog import ModuleDialog
from adofai_publisher.ui.widgets import Card


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def test_dependencies_and_cancel(app, monkeypatch):
    dialog = ModuleDialog({"local"}, ["game"])
    assert dialog.windowTitle() == "功能与个性化"
    answers = iter([False, True, False, True])

    def confirm(*args):
        return QMessageBox.StandardButton.Yes if next(answers) else QMessageBox.StandardButton.No

    monkeypatch.setattr(QMessageBox, "question", confirm)
    create = dialog.checks["create"]
    publish = dialog.checks["publish"]
    publish.click()
    assert not create.isChecked() and not publish.isChecked()
    publish.click()
    assert create.isChecked() and publish.isChecked()
    assert dialog.preset.currentText() == "自定义"
    create.click()
    assert create.isChecked() and publish.isChecked()
    create.click()
    assert not create.isChecked() and not publish.isChecked()
    assert dialog.preset.currentText() == "轻量游玩"
    dialog.restore.click()
    dialog.cancel.click()
    assert dialog.result() == QDialog.DialogCode.Rejected
    assert dialog.enabled == {"local"} and dialog.actions == ("game",)


@pytest.mark.parametrize(("name", "keys"), [
    ("轻量游玩", {"local"}),
    ("谱面探索", {"local", "online", "mods"}),
    ("视频创作", {"local", "online", "create"}),
    ("完整体验", set(MODULES)),
])
def test_presets(app, name, keys):
    dialog = ModuleDialog([], [], onboarding=True)
    dialog.preset.setCurrentText(name)
    dialog.save.click()
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert isinstance(dialog.enabled, frozenset) and dialog.enabled == keys
    assert dialog.actions == ()


@pytest.mark.parametrize("onboarding", [True, False])
def test_skip_or_restore(app, onboarding):
    dialog = ModuleDialog([], ["history"], onboarding=onboarding)
    if onboarding:
        dialog.cancel.click()
    else:
        dialog.restore.click()
        dialog.save.click()
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert dialog.enabled == frozenset(MODULES)
    assert dialog.actions == tuple(DEFAULT_ACTIONS)


def test_order_capacity_and_hidden_actions(app):
    dialog = ModuleDialog(MODULES, [])
    assert not dialog.remove.isEnabled()
    keys = list(ACTIONS)[:6]
    for key in keys:
        dialog.available.setCurrentIndex(dialog.available.findData(key))
        dialog.add.click()
    assert not dialog.add.isEnabled() and not dialog.down.isEnabled()
    dialog.up.click()
    keys.insert(4, keys.pop())
    dialog.items.setCurrentRow(0)
    assert not dialog.up.isEnabled()
    dialog.down.click()
    keys.insert(1, keys.pop(0))
    dialog.remove.click()
    keys.pop(1)
    assert dialog.add.isEnabled()
    dialog.save.click()
    assert dialog.actions == tuple(keys)

    dialog = ModuleDialog(MODULES, ("game", "mods"))
    dialog.checks["local"].click()
    assert "已停用" in dialog.items.item(0).text()
    assert dialog.available.findData("library") == -1
    dialog.checks["local"].click()
    assert dialog.items.item(0).text() == ACTIONS["game"]
    dialog.checks["local"].click()
    dialog.save.click()
    assert dialog.actions == ("game", "mods")
    assert "local" not in dialog.enabled


@pytest.mark.parametrize("mode", ["dark", "light"])
@pytest.mark.parametrize("scale", [100, 125])
@pytest.mark.parametrize("onboarding", [True, False])
def test_reflow(app, mode, scale, onboarding):
    previous = theme.text_scale()
    try:
        theme.set_text_scale(scale)
        dialog = ModuleDialog(MODULES, ACTIONS, onboarding=onboarding)
        dialog.setStyleSheet(theme.build_qss(mode))
        dialog.show()
        for width, height in [(1280, 860), (960, 640), (420, 480), (1280, 860)]:
            dialog.resize(width, height)
            for _ in range(4):
                app.processEvents()
            first, second = [card.geometry() for card in dialog.findChildren(Card)]
            if width == 420:
                assert dialog.width() == width
                assert first.bottom() < second.top()
                assert first.left() == second.left() and first.right() == second.right()
                assert dialog.scroll.verticalScrollBar().maximum() > 0
            if width == 1280:
                assert first.right() < second.left()
                assert first.top() == second.top() and first.bottom() == second.bottom()
            assert dialog.scroll.horizontalScrollBar().maximum() == 0
            assert dialog.scroll.viewport().width() > max(first.right(), second.right())
            assert dialog.items.count() == 6
            for button in dialog.findChildren(QPushButton):
                assert button.width() >= button.minimumSizeHint().width()
            assert dialog.rect().contains(dialog.save.geometry())
    finally:
        theme.set_text_scale(previous)
