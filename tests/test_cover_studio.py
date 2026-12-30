"""合成静帧验证取帧筛选、构图与草稿提交，不读取真实视频。"""
import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QImage, QColor
from PySide6.QtWidgets import QApplication

from adofai_publisher.config import Settings
from adofai_publisher.ui import cover_studio as studio, theme
from adofai_publisher.ui.video_frames import FrameReader, local_video, sample_points, fingerprint, distinct
from adofai_publisher.ui.pages import WorkspacePage


def image(color, w=640, h=360):
    frame = QImage(w, h, QImage.Format_RGB32)
    frame.fill(QColor(color))
    return frame


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(FrameReader, "open", lambda *args: None)
    yield app
    theme.apply_appearance({}, app)
    app.processEvents()


def test_frames_skip_black_duplicates_and_limit_count(tmp_path):
    assert fingerprint(image("#030303")) is None
    first = fingerprint(image("#b070ff"))
    assert distinct(first, [])
    assert not distinct(fingerprint(image("#b273fe")), [first])
    assert distinct(fingerprint(image("#225511")), [first])
    assert len(sample_points(900000)) == 12
    assert len(sample_points(150)) == 1
    assert all(0 < p < 20000 for p in sample_points(20000))
    for source in ("https://example.invalid/a.mp4", "file:///a.mp4", "../test.mov", "x.m3u8"):
        assert local_video(source) is None
    path = tmp_path / "sample.mp4"
    path.write_bytes(b"sample")
    assert local_video(path) == path
    assert local_video(tmp_path / "other" / ".." / path.name) is None


@pytest.mark.parametrize("size", [(640, 360), (321, 511), (900, 260)])
def test_independent_crops_stay_inside_source(size):
    frame = image("green", *size)
    for w, h in [(16, 9), (4, 3)]:
        first, last = [studio.crop_rect(frame, (w, h), i) for i in [0, 100]]
        assert frame.rect().contains(first) and frame.rect().contains(last)
        assert first.size() == last.size()
        assert first.width()*h == first.height()*w
        if first.size() != frame.size():
            assert first != last


@pytest.mark.parametrize("mode", ["dark", "light"])
@pytest.mark.parametrize("scale", [100, 125])
def test_candidate_selection_manual_seek_and_apply(app, mode, scale, tmp_path, monkeypatch):
    theme.apply_appearance({"theme":mode,"text_scale":scale}, app)
    d = studio.CoverStudio("")
    d.show()
    try:
        d.timeline.setRange(0, 8000)
        for stamp, color in enumerate(["black", "red", "red", "blue"]):
            d._received(stamp*1000, image(color))
        assert len(d.frames) == 2 and d.current.pixelColor(0, 0) == QColor("red")
        d.candidates.setCurrentRow(1)
        assert d.current.pixelColor(0, 0) == QColor("blue")
        for size in [(960, 640), (730, 465), (960, 640)]:
            d.resize(*size)
            app.processEvents()
            assert d.width() == size[0] and d.height() == size[1]
            assert d.apply_button.isVisible()
            assert not d.primary.geometry().intersects(d.alternate.geometry())
        d.timeline.setValue(5000)
        assert not d.apply_button.isEnabled()
        d._received(5000, image("black"))
        assert d.current.pixelColor(0, 0) == QColor("black")
        save = tmp_path / "frame.png"
        monkeypatch.setattr(studio.QFileDialog, "getSaveFileName", lambda *a: (str(save),""))
        d.save_button.click()
        assert QImage(str(save)).size() == d.current.size()
        d.candidates.setCurrentRow(0)
        d.apply_button.click()
        main, alt = map(QImage, d.paths)
        assert main.width() == 640 and main.height() == 360
        assert alt.width() == 480 and alt.height() == 360
        assert d.reader.closed and not d.seek_timer.isActive()
    finally:
        d.reject()
        d.deleteLater()


def test_workspace_applies_pair_together_and_preserves_on_failure(app, tmp_path, monkeypatch):
    w = WorkspacePage(Settings(tmp_path / "settings.json"))
    assert not w.cover_studio.isEnabled()
    w._on_video_selected(str(tmp_path / "synthetic.mp4"))
    assert w.cover_studio.isEnabled()
    results = []
    w.changed.connect(lambda: results.append((w.draft.cover_path, w.draft.cover_path_43)))
    def apply():
        dialog = app.activeModalWidget()
        dialog._received(400, image("yellow"))
        dialog.apply_button.click()
        if dialog.isVisible():
            dialog.reject()
    QTimer.singleShot(0, apply)
    w.cover_studio.click()
    assert len(results) == 1 and all(results[0])
    assert QImage(results[0][0]).width() == 640 and QImage(results[0][1]).width() == 480
    original = studio.save_png
    def fail_second(img, path):
        if "4x3" in path.name:
            raise OSError()
        original(img, path)
    monkeypatch.setattr(studio, "save_png", fail_second)
    QTimer.singleShot(0, apply)
    w.cover_studio.click()
    assert len(results) == 1 and results[0] == (w.draft.cover_path, w.draft.cover_path_43)
    w.close()
    w.deleteLater()
