import json
import os
from pathlib import Path
import threading
import time

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication

from adofai_publisher.ui.art_cache import (
    ArtCache,
    DEFAULT_DECLARATION_CAPACITY,
    DEFAULT_IMAGE_BYTES,
    DEFAULT_IMAGE_CAPACITY,
    FileStamp,
    MemoryLRU,
)
from adofai_publisher.ui import selection_media as media_module


_QT_APP = None


@pytest.fixture(scope="module", autouse=True)
def _qt_application():
    global _QT_APP
    _QT_APP = QApplication.instance() or QApplication([])
    yield _QT_APP


@pytest.fixture(autouse=True)
def _clear_media_cache():
    media_module._MEDIA_CACHE.clear()
    yield
    media_module._MEDIA_CACHE.clear()


def _write_chart(path, **settings):
    path.write_text(json.dumps({"settings": settings}), encoding="utf-8")


def _save_image(path, color, width=32, height=16):
    image = QImage(width, height, QImage.Format_RGB32)
    image.fill(QColor(color))
    assert image.save(str(path))


def _bump_mtime(path, delta=1_000_000):
    before = path.stat()
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + delta))
    after = path.stat()
    assert after.st_mtime_ns != before.st_mtime_ns


def _counting_reader(monkeypatch):
    real_reader = media_module.QImageReader

    class CountingReader:
        constructed = []
        sizes = []
        reads = []

        def __init__(self, path):
            self.path = str(path)
            self._reader = real_reader(path)
            type(self).constructed.append(self.path)

        def __getattr__(self, name):
            return getattr(self._reader, name)

        def size(self):
            type(self).sizes.append(self.path)
            return self._reader.size()

        def read(self):
            type(self).reads.append(self.path)
            return self._reader.read()

    monkeypatch.setattr(media_module, "QImageReader", CountingReader)
    return CountingReader


def _counting_loader(monkeypatch, before=None):
    real_loader = media_module.load_adofai_data
    parsed = []

    def load(path):
        parsed.append(str(path))
        if before is not None:
            before(str(path))
        return real_loader(path)

    monkeypatch.setattr(media_module, "load_adofai_data", load)
    return parsed


def _wait_until(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(5)
    return predicate()


def _assert_color(image, color):
    assert image.pixelColor(0, 0).rgb() == QColor(color).rgb()


def test_memory_lru_and_art_cache_are_bounded():
    lru = MemoryLRU(2)
    lru.put("a", 1)
    lru.put("b", 2)
    assert lru.get("a") == 1
    lru.put("c", 3)
    assert lru.get("b") is None
    assert lru.get("a") == 1 and lru.get("c") == 3
    assert len(lru) == 2
    for invalid in (0, -1, True):
        with pytest.raises(ValueError):
            MemoryLRU(invalid)

    cache = ArtCache(declaration_capacity=2, image_capacity=3, image_bytes=2048)
    assert (cache.declaration_capacity, cache.image_capacity, cache.image_byte_limit) == (2, 3, 2048)
    stamp_a = FileStamp(1, 10, 100, 1000, 2000)
    stamp_b = FileStamp(1, 11, 100, 1000, 2000)
    assert cache.put_declaration("a", stamp_a, "first")
    assert cache.put_declaration("b", stamp_b, "second")
    assert cache.get_declaration("a", stamp_a) == "first"
    assert cache.put_declaration("c", stamp_a, "third")
    assert cache.get_declaration("b", stamp_b) is None
    assert cache.get_declaration("a", stamp_a) == "first"
    assert cache.declaration_count == 2
    assert cache.get_declaration("a", stamp_b) is None
    assert cache.get_declaration("a", stamp_a) is None
    assert cache.declaration_count == 1

    first = QImage(16, 16, QImage.Format_RGB32)
    second = QImage(16, 16, QImage.Format_RGB32)
    third = QImage(16, 16, QImage.Format_RGB32)
    oversized = QImage(64, 64, QImage.Format_RGB32)
    tile_bytes = first.sizeInBytes()
    assert cache.put_image("one", stamp_a, first)
    assert cache.put_image("two", stamp_b, second)
    assert cache.get_image("one", stamp_a) is first
    assert cache.put_image("three", stamp_a, third)
    assert cache.get_image("two", stamp_b) is None
    assert cache.get_image("one", stamp_a) is first
    assert cache.get_image("three", stamp_a) is third
    assert cache.image_count == 2
    assert cache.image_bytes == 2 * tile_bytes <= cache.image_byte_limit
    assert not cache.put_image("large", stamp_a, oversized)
    assert cache.get_image("one", stamp_a) is first
    assert cache.get_image("large", stamp_a) is None
    assert cache.image_bytes == 2 * tile_bytes


def test_local_media_reuses_scaled_image_and_declaration(tmp_path, monkeypatch):
    folder = tmp_path / "pack"
    folder.mkdir()
    chart = folder / "level.adofai"
    audio = folder / "sound.wav"
    art = folder / "art.png"
    audio.write_bytes(b"synthetic")
    _save_image(art, Qt.red, width=1600, height=800)
    _write_chart(
        chart,
        songFilename=audio.name,
        previewImage=art.name,
        previewSongStart=3,
        previewSongDuration=9,
    )
    parsed = _counting_loader(monkeypatch)
    reader = _counting_reader(monkeypatch)
    assert media_module._MEDIA_CACHE.declaration_capacity == DEFAULT_DECLARATION_CAPACITY
    assert media_module._MEDIA_CACHE.image_capacity == DEFAULT_IMAGE_CAPACITY
    assert media_module._MEDIA_CACHE.image_byte_limit == DEFAULT_IMAGE_BYTES

    first = media_module.local_media(chart)
    second = media_module.local_media(chart)

    assert not first[0].isNull() and first[0].size().width() == 1280 and first[0].size().height() == 640
    _assert_color(first[0], Qt.red)
    assert second[0].cacheKey() == first[0].cacheKey()
    assert first[1] == audio and second[1] == audio
    assert (first[2], first[3]) == (3, 9) and (second[2], second[3]) == (3, 9)
    assert parsed == [str(chart)]
    assert reader.reads == [str(art)]
    assert reader.constructed == [str(art)]
    assert len(reader.sizes) == 1
    assert media_module._MEDIA_CACHE.declaration_count == 1
    assert media_module._MEDIA_CACHE.image_count == 1
    assert media_module._MEDIA_CACHE.image_bytes == first[0].sizeInBytes()


def test_local_media_invalidates_declarations_and_images_by_file_stamp(tmp_path, monkeypatch):
    folder = tmp_path / "pack"
    folder.mkdir()
    chart = folder / "level.adofai"
    audio = folder / "sound.wav"
    art = folder / "art.png"
    audio.write_bytes(b"synthetic")
    _save_image(art, Qt.red)
    _write_chart(
        chart,
        songFilename=audio.name,
        previewImage=art.name,
        previewSongStart=3,
        previewSongDuration=9,
    )
    parsed = _counting_loader(monkeypatch)
    reader = _counting_reader(monkeypatch)
    assert not media_module.local_media(chart)[0].isNull()
    assert len(parsed) == 1 and len(reader.reads) == 1

    _bump_mtime(chart)
    untouched_art = media_module.local_media(chart)
    _assert_color(untouched_art[0], Qt.red)
    assert len(parsed) == 2 and len(reader.reads) == 1

    _write_chart(
        chart,
        songFilename=audio.name,
        previewImage=art.name,
        previewSongStart=17,
        previewSongDuration=42,
    )
    _bump_mtime(chart)
    changed_chart = media_module.local_media(chart)
    assert (changed_chart[2], changed_chart[3]) == (17, 42)
    assert len(parsed) == 3 and len(reader.reads) == 1

    _bump_mtime(art)
    touched_art = media_module.local_media(chart)
    _assert_color(touched_art[0], Qt.red)
    assert len(parsed) == 3 and len(reader.reads) == 2

    _save_image(art, Qt.green, width=48, height=24)
    _bump_mtime(art)
    changed_art = media_module.local_media(chart)
    assert changed_art[0].size().width() == 48 and changed_art[0].size().height() == 24
    _assert_color(changed_art[0], Qt.green)
    assert len(parsed) == 3 and len(reader.reads) == 3
    assert media_module._MEDIA_CACHE.declaration_count == 1
    assert media_module._MEDIA_CACHE.image_count == 1


def test_missing_resources_do_not_stick_after_files_appear(tmp_path, monkeypatch):
    folder = tmp_path / "pack"
    folder.mkdir()
    chart = folder / "level.adofai"
    audio = folder / "sound.wav"
    art = folder / "art.png"
    parsed = _counting_loader(monkeypatch)
    reader = _counting_reader(monkeypatch)

    absent = media_module.local_media(chart)
    assert absent[0].isNull() and absent[1] is None and (absent[2], absent[3]) == (0, 15)
    assert parsed == [] and reader.reads == []

    _write_chart(
        chart,
        songFilename=audio.name,
        previewImage=art.name,
        previewSongStart=4,
        previewSongDuration=11,
    )
    missing = media_module.local_media(chart)
    assert missing[0].isNull() and missing[1] is None and (missing[2], missing[3]) == (4, 11)
    assert len(parsed) == 1 and reader.reads == []

    audio.write_bytes(b"synthetic")
    _save_image(art, Qt.blue)
    appeared = media_module.local_media(chart)
    _assert_color(appeared[0], Qt.blue)
    assert appeared[1] == audio and (appeared[2], appeared[3]) == (4, 11)
    assert len(parsed) == 1 and reader.reads == [str(art)]


def test_invalid_art_is_not_cached(tmp_path, monkeypatch):
    folder = tmp_path / "pack"
    folder.mkdir()
    chart = folder / "level.adofai"
    art = folder / "art.png"
    _write_chart(chart, previewImage=art.name)
    art.write_bytes(b"not an image")
    parsed = _counting_loader(monkeypatch)
    reader = _counting_reader(monkeypatch)

    first = media_module.local_media(chart)
    assert first[0].isNull()
    assert len(parsed) == 1 and len(reader.constructed) == 1 and reader.reads == []
    assert media_module._MEDIA_CACHE.image_count == 0

    _save_image(art, Qt.magenta)
    second = media_module.local_media(chart)
    _assert_color(second[0], Qt.magenta)
    assert len(parsed) == 1 and reader.reads == [str(art)]
    assert media_module._MEDIA_CACHE.image_count == 1


def test_missing_cached_art_is_invalidated_then_redecoded(tmp_path, monkeypatch):
    folder = tmp_path / "pack"
    folder.mkdir()
    chart = folder / "level.adofai"
    art = folder / "art.png"
    _save_image(art, Qt.yellow)
    _write_chart(chart, previewImage=art.name)
    parsed = _counting_loader(monkeypatch)
    reader = _counting_reader(monkeypatch)
    assert not media_module.local_media(chart)[0].isNull()
    assert len(parsed) == 1 and len(reader.reads) == 1

    real_checked = media_module._checked_file_info
    hidden = True

    def checked(path):
        if hidden and path.name == art.name:
            return None
        return real_checked(path)

    monkeypatch.setattr(media_module, "_checked_file_info", checked)
    missing = media_module.local_media(chart)
    assert missing[0].isNull()
    assert len(parsed) == 1 and len(reader.reads) == 1
    assert media_module._MEDIA_CACHE.image_count == 0

    hidden = False
    restored = media_module.local_media(chart)
    _assert_color(restored[0], Qt.yellow)
    assert len(parsed) == 1 and len(reader.reads) == 2
    assert media_module._MEDIA_CACHE.image_count == 1


def test_cached_declaration_still_checks_resource_paths(tmp_path, monkeypatch):
    folder = tmp_path / "pack"
    folder.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_art = outside / "outside.png"
    outside_audio = outside / "outside.wav"
    _save_image(outside_art, Qt.red)
    outside_audio.write_bytes(b"synthetic")
    cover = folder / "cover.png"
    _save_image(cover, Qt.blue)
    chart = folder / "level.adofai"
    _write_chart(
        chart,
        songFilename="../outside.wav",
        previewImage="../outside.png",
        bgImage=str(outside_art),
    )
    parsed = _counting_loader(monkeypatch)
    real_check = media_module._check_ancestors
    checked = []

    def check_ancestors(path):
        checked.append(path)
        return real_check(path)

    monkeypatch.setattr(media_module, "_check_ancestors", check_ancestors)
    first = media_module.local_media(chart)
    _assert_color(first[0], Qt.blue)
    assert first[1] is None
    first_check_count = len(checked)

    second = media_module.local_media(chart)
    _assert_color(second[0], Qt.blue)
    assert second[1] is None
    assert parsed == [str(chart)]
    assert len(checked) > first_check_count
    assert len(parsed) == 1


def test_process_cache_capacity_evicts_oldest_local_media(tmp_path, monkeypatch):
    folder = tmp_path / "pack"
    folder.mkdir()
    capacity = media_module._MEDIA_CACHE.image_capacity
    reader = _counting_reader(monkeypatch)
    charts = []
    for index in range(capacity + 2):
        chart = folder / f"level-{index}.adofai"
        art = folder / f"art-{index}.png"
        audio = folder / f"sound-{index}.wav"
        audio.write_bytes(b"synthetic")
        _save_image(art, QColor.fromHsv((index * 17) % 360, 180, 200), width=8, height=8)
        _write_chart(chart, songFilename=audio.name, previewImage=art.name)
        charts.append(chart)
        assert not media_module.local_media(chart)[0].isNull()

    assert media_module._MEDIA_CACHE.image_count == capacity
    assert media_module._MEDIA_CACHE.image_bytes <= media_module._MEDIA_CACHE.image_byte_limit
    assert media_module._MEDIA_CACHE.declaration_count == capacity + 2
    reads_before = len(reader.reads)
    assert not media_module.local_media(charts[0])[0].isNull()
    assert len(reader.reads) == reads_before + 1
    assert media_module._MEDIA_CACHE.image_count == capacity


def test_selection_media_delivers_only_latest_request(tmp_path, monkeypatch):
    folder = tmp_path / "pack"
    folder.mkdir()
    charts = []
    for name in ("a", "b"):
        chart = folder / f"{name}.adofai"
        audio = folder / f"{name}.wav"
        art = folder / f"{name}.png"
        audio.write_bytes(b"synthetic")
        _save_image(art, Qt.red if name == "a" else Qt.green)
        _write_chart(chart, songFilename=audio.name, previewImage=art.name)
        charts.append(chart)
    real_media = media_module.local_media
    started = threading.Event()
    release = threading.Event()
    calls = []

    def controlled_media(source):
        calls.append(Path(source).name)
        if Path(source).name == "a.adofai":
            started.set()
            release.wait(3)
        return real_media(source)

    monkeypatch.setattr(media_module, "local_media", controlled_media)
    media = media_module.SelectionMedia(None)
    spy = QSignalSpy(media.loaded)
    try:
        assert media.pool.maxThreadCount() == 1
        media.request(charts[0])
        assert media.delay.isActive()
        assert _wait_until(started.is_set)
        media.request(charts[1])
        assert media.delay.isActive()
        release.set()
        assert _wait_until(lambda: spy.count() >= 1)
        QTest.qWait(40)
        assert spy.count() == 1
        emitted = spy.at(0)[0]
        _assert_color(emitted[0], Qt.green)
        assert emitted[1] == folder / "b.wav"
        assert calls == ["a.adofai", "b.adofai"]
    finally:
        release.set()
        media.shutdown()


def test_stale_request_cancels_before_parse_and_decode(tmp_path, monkeypatch):
    folder = tmp_path / "pack"
    folder.mkdir()
    charts = []
    for name in ("a", "b"):
        chart = folder / f"{name}.adofai"
        audio = folder / f"{name}.wav"
        art = folder / f"{name}.png"
        audio.write_bytes(b"synthetic")
        _save_image(art, Qt.red)
        _write_chart(chart, songFilename=audio.name, previewImage=art.name)
        charts.append(chart)
    parsed = _counting_loader(monkeypatch)
    reader = _counting_reader(monkeypatch)
    real_file_info = media_module._file_info
    started = threading.Event()
    release = threading.Event()

    def blocking_file_info(folder_path, name, extensions):
        found = real_file_info(folder_path, name, extensions)
        if name == "a.adofai" and not started.is_set():
            started.set()
            release.wait(3)
        return found

    monkeypatch.setattr(media_module, "_file_info", blocking_file_info)
    media = media_module.SelectionMedia(None)
    spy = QSignalSpy(media.loaded)
    try:
        media.request(charts[0])
        assert _wait_until(started.is_set)
        media.request(charts[1])
        release.set()
        assert _wait_until(lambda: spy.count() >= 1)
        assert parsed == [str(charts[1])]
        assert reader.reads == [str(folder / "b.png")]
        assert spy.count() == 1
    finally:
        release.set()
        media.shutdown()


def test_stale_request_cancels_after_parse_before_image_decode(tmp_path, monkeypatch):
    folder = tmp_path / "pack"
    folder.mkdir()
    charts = []
    for name in ("a", "b"):
        chart = folder / f"{name}.adofai"
        audio = folder / f"{name}.wav"
        art = folder / f"{name}.png"
        audio.write_bytes(b"synthetic")
        _save_image(art, Qt.red)
        _write_chart(chart, songFilename=audio.name, previewImage=art.name)
        charts.append(chart)
    started = threading.Event()
    release = threading.Event()

    def blocking_load(path):
        if Path(path).name == "a.adofai" and not started.is_set():
            started.set()
            release.wait(3)

    parsed = _counting_loader(monkeypatch, before=blocking_load)
    reader = _counting_reader(monkeypatch)
    media = media_module.SelectionMedia(None)
    spy = QSignalSpy(media.loaded)
    try:
        media.request(charts[0])
        assert _wait_until(started.is_set)
        media.request(charts[1])
        release.set()
        assert _wait_until(lambda: spy.count() >= 1)
        assert parsed[:2] == [str(charts[0]), str(charts[1])]
        assert reader.constructed == [str(folder / "b.png")]
        assert reader.reads == [str(folder / "b.png")]
        assert media_module._MEDIA_CACHE.declaration_count == 1
        assert media_module._MEDIA_CACHE.image_count == 1
        assert spy.count() == 1
    finally:
        release.set()
        media.shutdown()


def test_selection_media_shutdown_waits_and_discards_inflight_result(tmp_path, monkeypatch):
    folder = tmp_path / "pack"
    folder.mkdir()
    chart = folder / "level.adofai"
    art = folder / "art.png"
    _save_image(art, Qt.cyan)
    _write_chart(chart, previewImage=art.name)
    real_loader = media_module.load_adofai_data
    started = threading.Event()
    release = threading.Event()
    wait_results = []

    def slow_load(path):
        started.set()
        wait_results.append(release.wait(3))
        return real_loader(path)

    monkeypatch.setattr(media_module, "load_adofai_data", slow_load)
    media = media_module.SelectionMedia(None)
    spy = QSignalSpy(media.loaded)
    timer = None
    try:
        media.request(chart)
        assert _wait_until(started.is_set)
        timer = threading.Timer(0.15, release.set)
        timer.start()
        before = time.monotonic()
        media.shutdown()
        elapsed = time.monotonic() - before
        timer.join()
        assert elapsed < 2.0
        assert elapsed >= 0.08
        assert wait_results == [True]
        assert media.pool.activeThreadCount() == 0
        QTest.qWait(30)
        assert spy.count() == 0
        media.shutdown()
        media.cancel()
    finally:
        if timer is not None:
            timer.cancel()
        release.set()
        media.shutdown()
