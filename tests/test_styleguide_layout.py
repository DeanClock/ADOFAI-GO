"""控件样张页的窄窗、大字号与滚动回归；全部使用合成离屏控件。"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication, QAbstractButton, QComboBox, QLineEdit, QSpinBox, QWidget

from adofai_publisher.ui.styleguide_page import StyleGuidePage
from adofai_publisher.ui.theme import active_theme, apply_appearance, text_scale


@pytest.fixture
def page(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    app = QApplication.instance() or QApplication([])
    previous = {"theme": active_theme(), "text_scale": text_scale()}
    result = StyleGuidePage()
    yield app, result
    result.deleteLater()
    app.processEvents()
    apply_appearance(previous, app)


def _settle(app):
    for _ in range(4):
        app.processEvents()


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("scale", [100, 200])
@pytest.mark.parametrize("width", [872, 899])
def test_narrow_samples_fit_and_last_card_is_reachable(page, theme, scale, width):
    app, widget = page
    apply_appearance({"theme": theme, "text_scale": scale}, app)
    widget.refresh_theme()
    widget.resize(width, 472)
    widget.show()
    _settle(app)

    area = widget._scroll_area
    content = area.widget()
    assert widget._columns == 1
    assert content.width() <= area.viewport().width()
    assert area.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    assert area.verticalScrollBar().maximum() > 0
    for index, card in enumerate(widget._cards):
        assert widget._grid.getItemPosition(widget._grid.indexOf(card)) == (index, 0, 1, 1)
        assert card.x() >= 0
        assert card.geometry().right() < content.width()
        for control in card.findChildren(QWidget):
            if not isinstance(control, (QAbstractButton, QComboBox, QLineEdit, QSpinBox)) or control.isHidden():
                continue
            top_left = control.mapTo(card, QPoint())
            assert top_left.x() >= 0
            assert top_left.x() + control.width() <= card.width(), control.objectName()
            assert top_left.y() >= 0
            assert top_left.y() + control.height() <= card.height(), control.objectName()

    last = widget._cards[-1]
    area.ensureWidgetVisible(last, 0, 0)
    _settle(app)
    last_bottom = last.mapTo(area.viewport(), last.rect().bottomRight())
    assert last_bottom.y() < area.viewport().height()


def test_wide_layout_restores_two_columns_and_theme_resize_reflows(page):
    app, widget = page
    apply_appearance({"theme": "dark", "text_scale": 100}, app)
    widget.resize(1500, 700)
    widget.show()
    widget.refresh_theme()
    _settle(app)
    assert widget._columns == 2
    assert widget._grid.getItemPosition(widget._grid.indexOf(widget._cards[1])) == (0, 1, 1, 1)
    assert widget._grid.getItemPosition(widget._grid.indexOf(widget._cards[-1])) == (3, 0, 1, 2)
    widget.resize(872, 472)
    _settle(app)
    assert widget._columns == 1
    widget.resize(1040, 700)
    apply_appearance({"theme": "light", "text_scale": 200}, app)
    widget.refresh_theme()
    _settle(app)
    assert widget._scroll_area.widget().width() <= widget._scroll_area.viewport().width()
    widget.resize(1500, 700)
    apply_appearance({"theme": "dark", "text_scale": 100}, app)
    widget.refresh_theme()
    _settle(app)
    assert widget._columns == 2
