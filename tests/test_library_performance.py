"""大型合成谱面库。用解析次数衡量工作量，避免 CI 机器速度影响断言。"""
import json

from PySide6.QtCore import QBuffer, QIODevice, Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from adofai_publisher import thumbnails
from adofai_publisher.models import LevelInfo
from adofai_publisher.ui.chart_library import ChartLibraryPage
from adofai_publisher.ui.scan_report import ScanReportDialog
from adofai_publisher.workers import LevelScanWorker


def test_repeated_filter_builds_levels_only_for_matches(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    page = ChartLibraryPage()
    page.set_modules({"local"})
    try:
        entries = [dict(key=str(i), song=f"Track {i}", personal_note=f"memo-{i:05}",
                        path=str(tmp_path / f"{i}.adofai")) for i in range(10000)]
        page.set_local_entries(entries)
        assert page.local_model.rowCount() == 10000
        original = LevelInfo.from_dict
        calls = []

        def counted(entry):
            calls.append(entry["key"])
            return original(entry)

        monkeypatch.setattr(LevelInfo, "from_dict", staticmethod(counted))
        page.local_search.setText("MEMO-09999")
        assert page.local_model.rowCount() == 1
        assert page.local_model.item_at(0).entry["key"] == "9999"
        page.local_search.setText("memo-00000")
        assert page.local_model.item_at(0).entry["key"] == "0"
        assert calls == ["9999", "0"]
        page._refresh_local_item(dict(entries[0], personal_note="changed"))
        assert page.local_model.rowCount() == 0
        page.local_search.setText("changed")
        assert page.local_model.item_at(0).entry["key"] == "0"
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()


def test_thumbnail_lru_bounds_negative_and_positive_results(monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(thumbnails, "MAX_MEMORY_ITEMS", 3)
    loader = thumbnails.ThumbnailLoader()
    buffer = QBuffer()
    buffer.open(QIODevice.WriteOnly)
    image = QImage(12, 12, QImage.Format_RGB32)
    image.fill(Qt.green)
    assert image.save(buffer, "PNG")
    loader._on_finished(1, bytes(buffer.data()))
    loader._on_finished(2, None)
    loader._on_finished(3, None)
    assert not loader.pixmap(1).isNull()
    loader._on_finished(4, None)
    assert loader.is_loaded(1) and not loader.is_loaded(2)
    assert len(loader._cache) == 3


def test_removed_art_does_not_survive_reselection(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    page = ChartLibraryPage()
    page.set_modules({"local"})
    page.set_local_entries([dict(key="a", song="A", path=str(tmp_path / "a.adofai"))])
    page.show()
    page.local_view_combo.setCurrentIndex(2)
    app.processEvents()
    selector = page.immersive
    try:
        image = QImage(100, 100, QImage.Format_RGB32)
        image.fill(Qt.green)
        selector._loaded((image, None, 0, 15))
        assert len(selector.images) == 1
        selector._loaded((QImage(), None, 0, 15))
        assert not selector.images
        assert selector.art.current.cacheKey() == selector.thumbnail(selector.item()).cacheKey()
    finally:
        selector.media.shutdown()
        page.close()
        page.deleteLater()


def test_worker_cache_across_restarts_and_forced_scan(tmp_path):
    app = QApplication.instance() or QApplication([])
    root = tmp_path / "tree"
    root.mkdir()
    for i in range(32):
        path = root / str(i) / "level.adofai"
        path.parent.mkdir()
        path.write_text(json.dumps({"settings": {"song": f"Track {i}", "bpm": 120},
                                    "angleData": [0, 90, 180]}), encoding="utf-8")
    for forced, expected in [(False, 0), (False, 32), (True, 0), (False, 32)]:
        worker = LevelScanWorker(str(tmp_path / "index.json"), str(root),
                                 extract_archives=True, force_rescan=forced)
        results, errors = [], []
        worker.finished.connect(results.append)
        worker.failed.connect(errors.append)
        worker.run()
        assert not errors
        report, = results
        assert report["count"] == 32 and report["failed"] == 0
        assert report["cached"] == expected
        dialog = ScanReportDialog(report)
        if forced:
            assert "忽略缓存" in dialog.hint.text()
        if expected:
            assert "复用 32" in dialog.hint.text()
        dialog.deleteLater()
        app.processEvents()
