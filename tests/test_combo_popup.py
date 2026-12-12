"""全局下拉弹层的可读多行与边界回归。"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QMainWindow, QVBoxLayout, QWidget

from adofai_publisher.ui.theme import apply_appearance
from adofai_publisher.ui.widgets import ChoiceCombo


def _bounds(host):
    return QRect(host.mapToGlobal(QPoint()), host.size()).intersected(
        host.screen().availableGeometry()
    )


def _assert_row_visible(view, index):
    row = view.visualRect(index)
    assert row.isValid()
    assert row.top() >= 0
    assert row.bottom() < view.viewport().height()


@pytest.mark.parametrize("position", ["top", "bottom"])
@pytest.mark.parametrize("scale", [100, 200])
@pytest.mark.parametrize("editable", [False, True])
def test_popup_shows_complete_rows_inside_owner(position, scale, editable):
    app = QApplication.instance() or QApplication([])
    apply_appearance({"theme": "dark", "text_scale": scale}, app)
    host = QDialog()
    host.setGeometry(140, 80, 640, 520)
    layout = QVBoxLayout(host)
    if position == "bottom":
        layout.addStretch(1)
    combo = ChoiceCombo()
    combo.setEditable(editable)
    combo.addItems([f"合成版本 {index}" for index in range(40)])
    layout.addWidget(combo)
    if position == "top":
        layout.addStretch(1)
    host.show()
    app.processEvents()
    try:
        combo.showPopup()
        app.processEvents()
        view = combo.view()
        popup = view.window()
        assert popup.isVisible()
        assert combo.maxVisibleItems() == 8
        assert _bounds(host).contains(popup.geometry())
        assert popup.width() <= combo.width()
        assert view.viewport().height() >= view.sizeHintForRow(0) * 8
        assert view.viewport().height() < view.sizeHintForRow(0) * 9
        for row in range(8):
            _assert_row_visible(view, combo.model().index(row, 0))
        assert view.verticalScrollBar().maximum() > 0
        view.setFocus()
        QTest.keyClick(view, Qt.Key.Key_End)
        app.processEvents()
        assert view.currentIndex().row() == 39
        _assert_row_visible(view, view.currentIndex())
        QTest.keyClick(view, Qt.Key.Key_Return)
        app.processEvents()
        assert combo.currentIndex() == 39
    finally:
        combo.hidePopup()
        host.close()
        host.deleteLater()
        app.processEvents()
        apply_appearance({"theme": "dark", "text_scale": 100}, app)


def test_popup_recalculates_after_model_and_window_changes():
    app = QApplication.instance() or QApplication([])
    host = QMainWindow()
    body = QWidget()
    host.setCentralWidget(body)
    layout = QVBoxLayout(body)
    combo = ChoiceCombo()
    combo.addItem("单个版本")
    layout.addWidget(combo)
    layout.addStretch(1)
    host.resize(640, 520)
    host.show()
    app.processEvents()
    try:
        combo.showPopup()
        app.processEvents()
        single_height = combo.view().window().height()
        combo.hidePopup()
        combo.clear()
        combo.addItems([f"版本 {index}" for index in range(40)])
        combo.showPopup()
        app.processEvents()
        view = combo.view()
        assert view.window().height() > single_height
        _assert_row_visible(view, combo.model().index(7, 0))
        combo.hidePopup()
        host.resize(320, 240)
        available = host.screen().availableGeometry()
        host.move(available.right() - host.width(), available.bottom() - host.height())
        app.processEvents()
        combo.showPopup()
        app.processEvents()
        assert _bounds(host).contains(view.window().geometry())
        assert view.viewport().height() >= view.sizeHintForRow(0)
        combo.hidePopup()
        combo.clear()
        combo.addItems(["版本甲", "版本乙"])
        combo.showPopup()
        app.processEvents()
        assert view.window().height() < single_height * 3
        for row in range(2):
            _assert_row_visible(view, combo.model().index(row, 0))
    finally:
        combo.hidePopup()
        host.close()
        host.deleteLater()
        app.processEvents()
