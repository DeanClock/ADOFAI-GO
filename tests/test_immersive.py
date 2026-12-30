import json
import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest

from adofai_publisher.ui.chart_library import ChartLibraryPage
from adofai_publisher.ui.selection_media import local_media
from adofai_publisher.ui.theme import apply_appearance


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("scale", [100, 125])
def test_selector_tracks_local_model(tmp_path, monkeypatch, theme, scale):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    apply_appearance({"theme": theme, "text_scale": scale}, app)
    p = ChartLibraryPage()
    p.set_modules({"local"})
    p.set_local_entries([dict(key=str(i), song=f"Song {i}", path=str(tmp_path / f"{i}.adofai"),
                              difficulty="P12", starred=i==4) for i in range(18)])
    p.show()
    app.processEvents()
    assert p.immersive is None
    p.local_view_combo.setCurrentIndex(2)
    app.processEvents()
    s = p.immersive
    try:
        assert s.isVisible() and not s.publish.isVisible()
        for w,h in ((984, 710), (816, 510), (984, 710)):
            p.resize(w,h)
            app.processEvents()
            assert p.width() == w and p.height() == h
            assert s.rows.height() >= 66
            assert not s.hero.geometry().intersects(s.rows.geometry())
        s.rows.setCurrentIndex(p.local_model.index(17,0))
        assert s.item().entry["key"] == "17" and p.selected_local_keys()==["17"]
        events=[]
        p.personalRequested.connect(lambda *args: events.append(args))
        QTest.keyClick(s.rows, Qt.Key_Space)
        assert events == [(["17"],"star","")]
        s.star.click()
        s.pick.click()
        assert s.item().entry["key"] == "4"
        s.query.setText("nothing")
        assert s.empty.isVisible() and not s.pick.isEnabled()
        s.empty.click()
        assert p.local_model.rowCount() == 18 and s.query.text() == ""
        s.media._accept(s.media.generation-1, None)
        for mode in (1,0,2):
            p.local_view_combo.setCurrentIndex(mode)
            assert p.stack.currentIndex() == (2 if mode==2 else 1)
        p.set_modules({"online"})
        assert not s.isVisible() and not s.media.delay.isActive()
    finally:
        s.media.shutdown()
        p.close()
        p.deleteLater()
        apply_appearance({"theme":"dark","text_scale":100},app)


def test_local_assets_are_scoped_to_chart(tmp_path):
    folder = tmp_path / "pack"
    folder.mkdir()
    chart = folder / "level.adofai"
    def read(name):
        chart.write_text(json.dumps({"settings":{"songFilename":name,"previewImage":"art.png",
            "previewSongStart":3, "previewSongDuration":9}}),encoding="utf-8")
        return local_media(chart)
    (folder / "sound.wav").write_bytes(b"synthetic")
    (tmp_path / "outside.wav").write_bytes(b"synthetic")
    image = QImage(64,32,QImage.Format_RGB32)
    image.fill(Qt.green)
    assert image.save(str(folder / "art.png"))
    art, path, start, length = read("sound.wav")
    assert not art.isNull() and path == folder / "sound.wav" and (start,length)==(3,9)
    for name in ("../outside.wav", str(tmp_path/"outside.wav"), "https://example.invalid/a.mp3",
                 "file:///x.ogg", "stream.m3u8", "missing.wav"):
        assert read(name)[1] is None
