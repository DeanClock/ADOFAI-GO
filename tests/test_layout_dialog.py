"""隔离验证布局草稿、列表移动和窄窗。"""

import pytest
from PySide6.QtCore import QModelIndex, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QPushButton

from adofai_publisher.modules import HOME_SECTIONS, MODULES, NAV_LABELS
from adofai_publisher.ui import theme
from adofai_publisher.ui.module_dialog import ModuleDialog


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def test_save_layout_with_disabled_modules(app):
    nav = list(reversed(NAV_LABELS))
    home = list(reversed(HOME_SECTIONS))
    dialog = ModuleDialog([], ["game"], nav_order=nav, home_order=home,
                          hidden_sections=["hero"])
    dialog.tabs.button(1).click()
    page = dialog.nav
    assert not page.up.isEnabled()
    page.down.click()
    nav[0], nav[1] = nav[1], nav[0]
    assert page.items.currentRow() == 1
    # 拖放和按钮共用列表模型，移动选中项后边界按钮必须同步。
    root = QModelIndex()
    assert page.items.dragDropMode() == page.items.DragDropMode.InternalMove
    assert page.items.model().moveRow(root, 1, root, len(nav))
    nav.append(nav.pop(1))
    assert not page.down.isEnabled()
    dialog.tabs.button(0).click()
    dialog.checks["local"].click()
    dialog.tabs.button(2).click()
    page = dialog.home
    page.items.setCurrentRow(home.index("hero"))
    assert page.items.currentItem().checkState() == Qt.CheckState.Unchecked
    assert page.items.currentItem().text().endswith("（隐藏）")
    page.up.click()
    home.insert(len(home) - 2, home.pop())
    assert page.items.currentItem().checkState() == Qt.CheckState.Unchecked
    page.items.setCurrentRow(0)
    QTest.keyClick(page.items, Qt.Key.Key_Space)
    dialog.save.click()
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert dialog.nav_order == tuple(nav)
    assert dialog.home_order == tuple(home)
    assert dialog.hidden_sections == (home[0], "hero")
    assert dialog.enabled == {"local"} and dialog.actions == ("game",)


def test_hide_all_sections_and_keep_shortcuts(app):
    dialog = ModuleDialog(MODULES, ["game"])
    dialog.tabs.button(2).click()
    items = dialog.home.items
    assert items.dragDropMode() == items.DragDropMode.InternalMove
    for row in range(items.count()):
        items.setCurrentRow(row)
        QTest.keyClick(items, Qt.Key.Key_Space)
    dialog.save.click()
    assert dialog.hidden_sections == dialog.home_order == tuple(HOME_SECTIONS)
    assert dialog.actions == ("game",)
    assert dialog.nav_order == tuple(NAV_LABELS)


def test_cancel_and_page_defaults(app):
    nav, home = tuple(reversed(NAV_LABELS)), tuple(reversed(HOME_SECTIONS))
    dialog = ModuleDialog([], [], nav_order=nav, home_order=home, hidden_sections=home)
    dialog.tabs.button(1).click()
    dialog.restore.click()
    dialog.tabs.button(2).click()
    dialog.restore.click()
    dialog.cancel.click()
    assert (dialog.nav_order, dialog.home_order, dialog.hidden_sections) == (nav, home, home)
    dialog = ModuleDialog([], [], nav_order=nav, home_order=home, hidden_sections=home)
    dialog.tabs.button(1).click()
    dialog.restore.click()
    dialog.save.click()
    assert dialog.nav_order == tuple(NAV_LABELS)
    assert dialog.home_order == dialog.hidden_sections == home
    dialog = ModuleDialog([], [], nav_order=nav, home_order=home, hidden_sections=home)
    dialog.tabs.button(2).click()
    dialog.restore.click()
    dialog.save.click()
    assert dialog.home_order == tuple(HOME_SECTIONS) and dialog.hidden_sections == ()
    assert dialog.nav_order == nav and not dialog.enabled and not dialog.actions


@pytest.mark.parametrize("mode", ["dark", "light"])
@pytest.mark.parametrize("scale", [100, 125])
def test_layout_pages_reflow(app, mode, scale):
    previous = theme.text_scale()
    try:
        theme.set_text_scale(scale)
        dialog = ModuleDialog(MODULES, [])
        dialog.setStyleSheet(theme.build_qss(mode))
        dialog.show()
        for size in [(1280, 860), (960, 640), (420, 480), (1280, 860)]:
            dialog.resize(*size)
            for index, page in enumerate((dialog.nav, dialog.home), 1):
                dialog.tabs.button(index).click()
                for _ in range(4):
                    app.processEvents()
                assert (dialog.width(), dialog.height()) == size
                assert page.isVisible()
                assert page.items.sizeHintForColumn(0) <= page.items.viewport().width()
                assert page.items.viewport().height() >= page.items.sizeHintForRow(0)
                assert page.hint.height() >= page.hint.heightForWidth(page.hint.width())
                page.items.setCurrentRow(page.items.count() - 1)
                page.items.scrollToItem(page.items.currentItem())
                assert page.items.viewport().rect().contains(page.items.visualItemRect(page.items.currentItem()))
                assert not page.down.isEnabled()
                for button in dialog.findChildren(QPushButton):
                    if button.isVisible():
                        assert button.width() >= button.minimumSizeHint().width()
                        assert button.parentWidget().rect().contains(button.geometry())
            dialog.tabs.button(0).click()
            for _ in range(4):
                app.processEvents()
            assert dialog.scroll.horizontalScrollBar().maximum() == 0
    finally:
        theme.set_text_scale(previous)
