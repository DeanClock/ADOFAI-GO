import pytest
from PySide6.QtCore import QTime, Qt
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QApplication

from adofai_publisher.ui import home_observatory as home
from adofai_publisher.ui import theme


@pytest.fixture
def clock(monkeypatch):
    app = QApplication.instance() or QApplication([])

    class FakeTime(QTime):
        now = QTime(7, 5)

        @staticmethod
        def currentTime():
            return FakeTime.now

    monkeypatch.setattr(home, "QTime", FakeTime)
    widget = home.LibraryOrbit()
    widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    yield widget, FakeTime
    widget.close()
    widget.deleteLater()
    app.processEvents()


def test_minute_timer_and_visibility(clock):
    widget, source = clock
    assert "07:05" in widget.accessibleName()
    assert not widget._timer.isActive()
    changed = QSignalSpy(widget.hourChanged)
    source.now = QTime(23, 59, 59, 990)
    widget.show()
    assert widget._timer.interval() == 10
    assert changed.count() == 1
    source.now = QTime(0, 0, 1, 250)
    assert changed.wait(1000)
    assert "00:00" in widget.toolTip()
    assert "00:00" in widget.accessibleName()
    assert widget._timer.interval() == 58750
    widget.hide()
    assert not widget._timer.isActive()
    source.now = QTime(0, 42)
    widget.show()
    assert "00:42" in widget.toolTip()
    assert changed.count() == 2
    assert widget._timer.interval() == 60000


@pytest.mark.parametrize("palette", ["dark", "light"])
@pytest.mark.parametrize("scale", [100, 125])
def test_clock_face(clock, monkeypatch, palette, scale):
    widget, source = clock
    colors = theme.tokens(palette)
    hours = []

    class RecordingPainter(home.QPainter):
        def drawText(self, rect, flags, text):
            hours.append(text)
            return super().drawText(rect, flags, text)

    monkeypatch.setattr(home, "QPainter", RecordingPainter)
    monkeypatch.setattr(home, "tokens", lambda: colors)
    monkeypatch.setattr(home, "text_scale", lambda: scale)
    widget._refresh()
    for hour, minute, dx, dy in [(0, 0, 0, -1), (7, 15, 1, 0), (17, 30, 0, 1), (23, 45, -1, 0)]:
        source.now = QTime(hour, minute)
        widget.show()
        image = widget.grab().toImage()
        assert hours[-1] == f"{hour:02d}"
        center = image.width() / 2
        radius = 49 * center / 58
        dot = image.pixelColor(round(center + dx * radius), round(center + dy * radius))
        assert dot == home.QColor(colors.clay)
        widget.hide()
