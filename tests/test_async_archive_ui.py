from __future__ import annotations

import json
import threading
import time
import zipfile
from copy import deepcopy
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QThread
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel

from adofai_publisher.config import Settings
from adofai_publisher.level_library import LevelLibraryDB, ScanCancelled
from adofai_publisher.models import LevelInfo
from adofai_publisher.ui import chart_library as chart_ui
from adofai_publisher.ui import main_window as ui
from adofai_publisher.ui.chart_library import ChartDetailDialog, ChartItem


def _wait_until(predicate, timeout=5000):
    deadline = time.monotonic() + timeout / 1000
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(10)
    assert predicate()


def _variant(member, tiles):
    return SimpleNamespace(
        member=member,
        error="",
        tile_count=tiles,
        midspin_count=0,
        auto_tile_count=0,
        playable_hits=tiles,
    )


@pytest.fixture
def window(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path / "profile"))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    app = QApplication.instance() or QApplication([])
    settings = Settings(tmp_path / "settings.json")
    settings.set("auto_check_updates", False)
    settings.set("restore_last_draft", False)
    result = ui.MainWindow(settings)
    yield result
    for thread, worker in list(result._jobs.items()):
        cancel = getattr(worker, "cancel", None)
        if callable(cancel):
            cancel()
        thread.quit()
        thread.wait(4000)
    result.close()
    result.deleteLater()
    app.processEvents()


def _heavy_item(window, tmp_path, name="Song.rar", variant="main.adofai"):
    archive = tmp_path / name
    with zipfile.ZipFile(archive, "w") as package:
        for member, angles, song in (
            ("main.adofai", [0, 90, 180, 270], "Main"),
            ("nerf.adofai", [0, 90], "Nerf"),
            ("backup.adofai", [0], "Backup"),
        ):
            package.writestr(member, json.dumps({
                "angleData": angles,
                "settings": {"song": song},
            }))
    entry = window.library_db.upsert(
        LevelInfo(song="Main", tilecount=4, playable_hits=4),
        archive,
        {
            "folder": str(tmp_path),
            "source": "scan",
            "variant": variant,
            "parse_error": "",
        },
    )
    window.library_db.save()
    return ChartItem(LevelInfo.from_dict(entry), source="local", entry=deepcopy(entry))


def test_detail_variant_listing_runs_off_ui_thread(window, tmp_path, monkeypatch):
    item = _heavy_item(window, tmp_path)
    app = QApplication.instance()
    started = threading.Event()
    release = threading.Event()
    worker_flags = []

    def blocking_list(_path, *, cancel_event=None):
        assert cancel_event is not None
        worker_flags.append(QThread.currentThread() is not app.thread())
        started.set()
        assert release.wait(3)
        return [_variant("main.adofai", 4), _variant("nerf.adofai", 2)]

    monkeypatch.setattr(chart_ui, "list_chart_variants", blocking_list)
    before = time.monotonic()
    dialog = ChartDetailDialog(item, parent=window)
    try:
        assert time.monotonic() - before < 1.0
        assert started.wait(1)
        assert dialog._variant_buttons == {}
        assert any(
            "正在" in label.text() and "变体" in label.text()
            for label in dialog.findChildren(QLabel)
        )
        release.set()
        _wait_until(lambda: set(dialog._variant_buttons) == {"main.adofai", "nerf.adofai"})
        assert worker_flags == [True]
    finally:
        release.set()
        dialog.close()
        dialog.deleteLater()
        app.processEvents()


def test_closing_detail_cancels_inflight_variant_listing(window, tmp_path, monkeypatch):
    item = _heavy_item(window, tmp_path)
    app = QApplication.instance()
    started = threading.Event()
    cancelled = threading.Event()
    returned = threading.Event()
    observed = []

    def cancellable_list(_path, *, cancel_event=None):
        observed.append(cancel_event)
        started.set()
        cancelled.wait(3) if cancel_event is None else cancel_event.wait(3)
        returned.set()
        return []

    monkeypatch.setattr(chart_ui, "list_chart_variants", cancellable_list)
    before = time.monotonic()
    dialog = ChartDetailDialog(item, parent=window)
    assert time.monotonic() - before < 1.0
    _wait_until(started.is_set)
    dialog.close()
    _wait_until(returned.is_set, 1000)
    assert isinstance(observed[0], threading.Event) and observed[0].is_set()
    cancelled.set()
    assert dialog._variant_buttons == {}
    dialog.deleteLater()
    app.processEvents()


def test_refresh_ignores_stale_variant_listing_result(window, tmp_path, monkeypatch):
    first = _heavy_item(window, tmp_path, "First.rar")
    second_path = tmp_path / "Second.rar"
    second_path.write_bytes((tmp_path / "First.rar").read_bytes())
    started = threading.Event()
    release_first = threading.Event()
    calls = []

    def staged_list(_path, *, cancel_event=None):
        calls.append(cancel_event)
        if len(calls) == 1:
            started.set()
            assert release_first.wait(3)
            return [_variant("old.adofai", 1), _variant("old2.adofai", 2)]
        return [_variant("new.adofai", 3), _variant("new2.adofai", 4)]

    monkeypatch.setattr(chart_ui, "list_chart_variants", staged_list)
    before = time.monotonic()
    dialog = ChartDetailDialog(first, parent=window)
    try:
        assert time.monotonic() - before < 1.0
        _wait_until(started.is_set)
        refreshed = dict(first.entry, path=str(second_path), variant="")
        dialog.refresh_entry(refreshed)
        _wait_until(lambda: set(dialog._variant_buttons) == {"new.adofai", "new2.adofai"})
        assert calls[0].is_set()
        release_first.set()
        QTest.qWait(100)
        assert set(dialog._variant_buttons) == {"new.adofai", "new2.adofai"}
    finally:
        release_first.set()
        dialog.close()
        dialog.deleteLater()
        QApplication.instance().processEvents()


def test_switch_variant_is_cancellable_background_work(window, tmp_path, monkeypatch):
    item = _heavy_item(window, tmp_path)
    app = QApplication.instance()
    monkeypatch.setattr(
        chart_ui,
        "list_chart_variants",
        lambda _path, *, cancel_event=None: [
            _variant("main.adofai", 4),
            _variant("nerf.adofai", 2),
        ],
    )
    dialog = ChartDetailDialog(item, parent=window)
    _wait_until(lambda: "nerf.adofai" in dialog._variant_buttons)
    dialog.variantRequested.connect(
        lambda member: window._apply_library_variant(dialog, item, member)
    )
    started = threading.Event()
    release = threading.Event()
    observed = []
    original = LevelLibraryDB.set_variant

    def slow_set_variant(self, key, member, *, cancel_event=None):
        observed.append((QThread.currentThread() is not app.thread(), cancel_event))
        started.set()
        assert release.wait(3)
        return original(self, key, member)

    monkeypatch.setattr(LevelLibraryDB, "set_variant", slow_set_variant)
    try:
        before = time.monotonic()
        dialog._variant_buttons["nerf.adofai"].click()
        assert time.monotonic() - before < 1.0
        _wait_until(started.is_set)
        assert observed[0][0] is True
        assert isinstance(observed[0][1], threading.Event)
        assert dialog._variants
        release.set()
        _wait_until(lambda: item.entry.get("variant") == "nerf.adofai")
        assert dialog._variant_marks["nerf.adofai"].isHidden() is False
        reloaded = LevelLibraryDB(window.library_db.path).get(item.entry["key"])
        assert reloaded is not None and reloaded["variant"] == "nerf.adofai"
        assert "已切换到变体" in dialog._note_label.text()
    finally:
        release.set()
        dialog.close()
        dialog.deleteLater()
        app.processEvents()


def test_closing_detail_cancels_inflight_switch_without_commit(window, tmp_path, monkeypatch):
    item = _heavy_item(window, tmp_path)
    app = QApplication.instance()
    monkeypatch.setattr(
        chart_ui,
        "list_chart_variants",
        lambda _path, *, cancel_event=None: [
            _variant("main.adofai", 4),
            _variant("nerf.adofai", 2),
        ],
    )
    dialog = ChartDetailDialog(item, parent=window)
    dialog.show()
    _wait_until(lambda: "nerf.adofai" in dialog._variant_buttons)
    dialog.variantRequested.connect(
        lambda member: window._apply_library_variant(dialog, item, member)
    )
    started = threading.Event()
    cancelled = threading.Event()
    observed = []

    def cancel_set_variant(self, _key, _member, *, cancel_event=None):
        observed.append(cancel_event)
        started.set()
        if cancel_event is None:
            return original(self, _key, _member)
        if cancel_event.wait(4):
            cancelled.set()
            raise ScanCancelled("Synthetic cancel")
        pytest.fail("Variant switch was not cancelled")

    original = LevelLibraryDB.set_variant
    monkeypatch.setattr(LevelLibraryDB, "set_variant", cancel_set_variant)
    try:
        dialog._variant_buttons["nerf.adofai"].click()
        _wait_until(started.is_set)
        assert isinstance(observed[0], threading.Event)
        dialog.close()
        _wait_until(cancelled.is_set, 3000)
        _wait_until(lambda: not any(thread.isRunning() for thread in window._jobs))
        assert item.entry["variant"] == "main.adofai"
        reloaded = LevelLibraryDB(window.library_db.path).get(item.entry["key"])
        assert reloaded is not None and reloaded["variant"] == "main.adofai"
    finally:
        dialog.close()
        dialog.deleteLater()
        app.processEvents()


def test_superseded_switch_cannot_commit_before_latest_request(window, tmp_path, monkeypatch):
    item = _heavy_item(window, tmp_path)
    app = QApplication.instance()
    monkeypatch.setattr(
        chart_ui,
        "list_chart_variants",
        lambda _path, *, cancel_event=None: [
            _variant("main.adofai", 4),
            _variant("nerf.adofai", 2),
            _variant("backup.adofai", 1),
        ],
    )
    dialog = ChartDetailDialog(item, parent=window)
    _wait_until(lambda: "backup.adofai" in dialog._variant_buttons)
    dialog.variantRequested.connect(
        lambda member: window._apply_library_variant(dialog, item, member)
    )
    first_started = threading.Event()
    release_first = threading.Event()
    calls = []
    original = LevelLibraryDB.set_variant

    def staged_set_variant(self, key, member, *, cancel_event=None):
        calls.append((member, cancel_event))
        if member == "nerf.adofai":
            first_started.set()
            assert release_first.wait(3)
        return original(self, key, member)

    monkeypatch.setattr(LevelLibraryDB, "set_variant", staged_set_variant)
    try:
        dialog._variant_buttons["nerf.adofai"].click()
        _wait_until(first_started.is_set)
        window._apply_library_variant(dialog, item, "backup.adofai")
        assert len(calls) == 1 and calls[0][1].is_set()
        release_first.set()
        _wait_until(lambda: item.entry.get("variant") == "backup.adofai")
        _wait_until(lambda: len(calls) == 2)
        assert calls[1][0] == "backup.adofai"
        reloaded = LevelLibraryDB(window.library_db.path).get(item.entry["key"])
        assert reloaded is not None and reloaded["variant"] == "backup.adofai"
    finally:
        release_first.set()
        dialog.close()
        dialog.deleteLater()
        app.processEvents()
