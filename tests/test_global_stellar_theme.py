"""全局星轨语义：选择可读、主要操作保持暖色，原生与 QSS 同步。"""

import re

import pytest
from PySide6.QtGui import QColor, QPalette

from adofai_publisher.ui.design_tokens import STUDIO, tokens_for
from adofai_publisher.ui.theme import build_qpalette, build_qss


def _contrast(foreground, background):
    def luminance(value):
        channels = QColor(value).getRgbF()[:3]
        linear = [v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4 for v in channels]
        return sum(v * weight for v, weight in zip(linear, (.2126, .7152, .0722)))

    values = sorted((luminance(foreground), luminance(background)))
    return (values[1] + .05) / (values[0] + .05)


def _block(qss, selector):
    return re.search(re.escape(selector) + r" \{([^}]+)\}", qss).group(1)


@pytest.mark.parametrize("name", ["dark", "light"])
def test_stellar_selection_and_primary_actions_have_readable_distinct_roles(name):
    t = tokens_for(name)
    studio = STUDIO[name]
    assert (t.paper_top, t.paper_bottom, t.surface, t.field, t.line) == (
        studio.bar, studio.canvas, studio.surface, studio.field, studio.line)
    assert t.selection == studio.violet
    assert t.clay == studio.accent
    assert t.data == studio.ice
    for foreground, background in (
        (t.on_selection, t.selection), (t.selection, t.selection_soft),
        (t.on_accent, t.clay), (t.on_accent, t.clay_hover),
        (t.on_accent, t.clay_pressed), (t.data, t.surface),
        (t.ink_muted, t.field),
    ):
        assert _contrast(foreground, background) >= 4.5, (name, foreground, background)

    qss = build_qss(name)
    assert f"background: {t.clay};" in _block(qss, "QPushButton#PrimaryButton")
    assert t.selection in _block(qss, "QPushButton#PrimaryButton:focus")
    assert t.selection in _block(qss, "QPushButton#SegmentButton:checked")
    for selector in ("QProgressBar::chunk", "QProgressBar#TaskProgress::chunk"):
        chunk = _block(qss, selector)
        assert "background: rgba(" in chunk
        assert f"border: 1px solid {t.data}" in chunk
        assert "border-radius:" in chunk
        # The completed region retains the data hue at a lower fill opacity;
        # labels therefore remain legible over both completed and remaining areas.
        from PySide6.QtGui import QColor
        match = re.search(r"background: rgba\((\d+), (\d+), (\d+), ([\d.]+)\);", chunk)
        assert match
        red, green, blue = (int(match.group(i)) for i in (1, 2, 3))
        alpha = float(match.group(4))
        assert alpha == pytest.approx(.4)
        fill = QColor(red, green, blue, round(alpha * 255))
        background = QColor(t.field)
        bg = background.getRgbF()[:3]
        fg = fill.getRgbF()[:3]
        composite = QColor.fromRgbF(*(a * alpha + b * (1 - alpha) for a, b in zip(fg, bg)))
        assert _contrast(t.ink, composite.name()) >= 4.5
        # The remaining 75% data hue makes progress amount visible without
        # creating a solid region behind centered progress text.
        assert _contrast(t.data, t.field) >= 3.0
    palette = build_qpalette(name)
    assert palette.color(QPalette.ColorRole.Highlight) == QColor(t.selection)
    assert palette.color(QPalette.ColorRole.HighlightedText) == QColor(t.on_selection)
