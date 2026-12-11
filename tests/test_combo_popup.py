"""全局下拉弹层边界回归。"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QVBoxLayout

from adofai_publisher.ui.widgets import ChoiceCombo


def test_popup_stays_inside_dialog_and_matches_control_height():
    app = QApplication.instance() or QApplication([])
    host = QDialog()
    host.setGeometry(140, 80, 640, 520)
    layout = QVBoxLayout(host)
    layout.addStretch(1)
    combo = ChoiceCombo()
    combo.addItems([f"合成版本 {index}" for index in range(40)])
    layout.addWidget(combo)
    layout.addStretch(1)
    host.show()
    app.processEvents()

    combo.showPopup()
    app.processEvents()
    popup = combo.view().window()
    bounds = host.frameGeometry().adjusted(0, 0, -1, -1)

    assert popup.isVisible()
    assert popup.geometry().width() <= combo.width()
    assert popup.geometry().height() <= combo.height()
    assert bounds.contains(popup.geometry())
    assert combo.view().verticalScrollBarPolicy() != Qt.ScrollBarPolicy.ScrollBarAlwaysOff


def test_popup_stays_small_when_model_changes_and_keyboard_scrolls():
    app = QApplication.instance() or QApplication([])
    host = QDialog()
    host.setGeometry(140, 80, 640, 520)
    layout = QVBoxLayout(host)
    combo = ChoiceCombo()
    combo.addItems([f"合成版本 {index}" for index in range(40)])
    layout.addWidget(combo)
    host.show()
    app.processEvents()

    combo.showPopup()
    app.processEvents()
    original = combo.view().window().geometry()
    combo.hidePopup()
    combo.addItems([f"补充版本 {index}" for index in range(40, 80)])
    combo.showPopup()
    app.processEvents()

    assert combo.view().window().geometry() == original
    view = combo.view()
    view.setFocus()
    for _ in range(11):
        QTest.keyClick(view, Qt.Key.Key_Down)
    app.processEvents()
    assert view.currentIndex().row() > 1
    assert view.verticalScrollBar().isVisible()
