import json

import pytest
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt, QPoint
from PySide6.QtTest import QTest

from adofai_publisher.chart_analyzer import analyze_chart_data
from adofai_publisher.ui.chart_analyzer import ChartAnalyzerDialog
from adofai_publisher.ui.segment_view import SegmentDialog
from adofai_publisher.ui.theme import apply_appearance


def sample():
    return dict(settings=dict(song="Demo", bpm=120), angleData=[999, 0, 999, 0] + [90]*44,
                actions=[dict(floor=16, eventType="SetSpeed", beatsPerMinute=420),
                         dict(floor=32, eventType="SetSpeed", beatsPerMinute=180),
                         dict(floor=36, eventType="SetSpeed", beatsPerMinute=120),
                         dict(floor=39, eventType="Twirl")])


@pytest.mark.parametrize("floor", [float("nan"), float("inf"), "-inf", "1e500"])
def test_nonfinite_autoplay_floor_does_not_block_analysis(floor):
    data = sample()
    data["actions"].append(dict(floor=floor, eventType="AutoPlayTiles"))
    result = analyze_chart_data(data)
    assert result.ok and result.segments[0].hits == 14


@pytest.mark.parametrize("theme", ["dark", "light"])
@pytest.mark.parametrize("scale", [100, 125])
def test_peak_and_selection(tmp_path, monkeypatch, theme, scale):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    apply_appearance(dict(theme=theme, text_scale=scale), app)
    analysis = analyze_chart_data(sample())
    assert len(analysis.segments) == 3
    d = SegmentDialog(analysis.segments)
    try:
        d.show()
        for size in [(880, 660), (650, 460), (880, 660)]:
            d.resize(*size)
            app.processEvents()
            assert not d.grab().isNull()
            assert d.width() == size[0]
        assert d.slider.value() == 1 and "7.00" in d.summary.text()
        d.jump.setCurrentIndex(1)
        d.peak.click()
        assert d.slider.value() == 0 and "中旋 2" in d.summary.text()
        d.jump.setCurrentIndex(2)
        d.peak.click()
        assert d.slider.value() == 2 and "Twirl" in d.events.toPlainText()
        QTest.mouseClick(d.plot, Qt.LeftButton, pos=QPoint(12, 50))
        assert d.slider.value() == 0
        QTest.keyClick(d.slider, Qt.Key_Right)
        assert d.slider.value() == 1
        QTest.mouseClick(d.plot, Qt.LeftButton, pos=QPoint(d.plot.width()-2, 20))
        assert d.slider.value() == 2
    finally:
        d.close()
        d.deleteLater()
        apply_appearance({}, app)


def test_analyzer_invalidates_stale_segments(tmp_path):
    app = QApplication.instance() or QApplication([])
    w = ChartAnalyzerDialog()
    path = tmp_path / "level.adofai"
    path.write_text(json.dumps(sample()), encoding="utf-8")
    assert w.load_path(path).ok
    assert w.segment_button.isEnabled()
    w.request_online(100)
    assert not w.segment_button.isEnabled()
    w.present_online(analyze_chart_data(sample(), tuf_id=100))
    assert w.segment_button.isEnabled()
    path.write_text("{", encoding="utf-8")
    assert not w.load_path(path).ok and not w.segment_button.isEnabled()
    w.close()
    w.deleteLater()
