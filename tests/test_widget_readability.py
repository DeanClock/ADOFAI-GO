"""Actual polished Qt widget readability for shared theme states."""

from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import (
    QApplication, QComboBox, QLineEdit, QProgressBar, QPushButton, QWidget,
)

from adofai_publisher.ui.design_tokens import tokens_for
from adofai_publisher.ui.theme import apply_theme


@pytest.fixture(autouse=True)
def _production_font_and_style():
    app = QApplication.instance() or QApplication([])
    app.setStyle("Fusion")
    from adofai_publisher.main import _load_fonts
    _load_fonts()
    yield app


def _contrast(foreground: QColor, background: QColor) -> float:
    def luminance(color: QColor) -> float:
        values = color.getRgbF()[:3]
        linear = [v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4 for v in values]
        return sum(v * weight for v, weight in zip(linear, (.2126, .7152, .0722)))

    low, high = sorted((luminance(foreground), luminance(background)))
    return (high + .05) / (low + .05)


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_disabled_actual_action_variants_have_disabled_appearance(theme):
    app = QApplication.instance() or QApplication([])
    apply_theme(theme, app, force=True)
    root = QWidget()
    widgets = []
    for name in ("DangerButton", "SegmentButton", "TaskAction", "TaskActionDanger"):
        widget = QPushButton("合成操作")
        widget.setObjectName(name)
        widgets.append(widget)
    from PySide6.QtWidgets import QVBoxLayout
    layout = QVBoxLayout(root)
    for widget in widgets:
        layout.addWidget(widget)
        widget.setEnabled(False)
    root.show()
    app.processEvents()
    t = tokens_for(theme)
    try:
        for widget in widgets:
            palette = widget.palette()
            actual = palette.color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText)
            assert actual.name().upper() == t.ink_faint.upper(), widget.objectName()
            image = widget.grab().toImage()
            background = image.pixelColor(8, image.height() // 2)
            assert background.name() == t.surface.lower(), widget.objectName()
    finally:
        root.deleteLater()
        app.processEvents()


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_polished_input_disabled_placeholder_and_native_selection(theme):
    app = QApplication.instance() or QApplication([])
    apply_theme(theme, app, force=True)
    root = QWidget()
    from PySide6.QtWidgets import QVBoxLayout
    layout = QVBoxLayout(root)
    edit = QLineEdit()
    edit.setPlaceholderText("占位示例")
    disabled = QLineEdit("禁用值")
    disabled.setEnabled(False)
    combo = QComboBox()
    combo.addItems(["甲", "乙"])
    layout.addWidget(edit)
    layout.addWidget(disabled)
    layout.addWidget(combo)
    root.show()
    app.processEvents()
    t = tokens_for(theme)
    try:
        p = edit.palette()
        assert _contrast(p.color(QPalette.ColorRole.PlaceholderText),
                         p.color(QPalette.ColorRole.Base)) >= 3
        p = disabled.palette()
        assert p.color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text).name().upper() == t.ink_faint.upper()
        assert _contrast(p.color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text),
                         p.color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Base)) >= 3
        combo.showPopup()
        app.processEvents()
        view = combo.view()
        p = view.palette()
        assert _contrast(p.color(QPalette.ColorRole.HighlightedText),
                         p.color(QPalette.ColorRole.Highlight)) >= 4.5
        combo.hidePopup()
    finally:
        root.deleteLater()
        app.processEvents()


@pytest.mark.parametrize("theme", ["dark", "light"])
def test_actual_progress_text_contrast_across_completed_and_remaining_regions(theme):
    app = QApplication.instance() or QApplication([])
    apply_theme(theme, app, force=True)
    t = tokens_for(theme)
    for object_name in ("", "TaskProgress"):
        bar = QProgressBar()
        bar.setObjectName(object_name)
        bar.setRange(0, 100)
        bar.setTextVisible(True)
        bar.setFormat("50%")
        bar.resize(320, 34)
        bar.setValue(50)
        bar.show()
        app.processEvents()
        image = bar.grab().toImage()
        # Sample the center label's background away from glyph pixels; the
        # chunk now composites lightly over the field so one text color works.
        foreground = bar.palette().color(QPalette.ColorRole.Text)
        for x in (30, 290):
            background = image.pixelColor(x, image.height() // 2)
            assert _contrast(foreground, background) >= 4.5, (theme, object_name, background.name())
        completed = image.pixelColor(30, image.height() // 2)
        remaining = image.pixelColor(290, image.height() // 2)
        assert completed != remaining
        bar.deleteLater()
        app.processEvents()
