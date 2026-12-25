import json
import struct
import threading
import zlib
from types import SimpleNamespace

import pytest

from adofai_publisher import archive_extract as core, chart_formats


_CHART_BYTES = json.dumps(
    {
        "angleData": [0, 90, 180, 270],
        "settings": {"song": "Conversion Space", "author": "Charter", "bpm": 184},
    }
).encode("utf-8")


def _rar_block(block_type, flags, body):
    size = 7 + len(body)
    content = bytes((block_type,)) + struct.pack("<HH", flags, size) + body
    return struct.pack("<H", zlib.crc32(content) & 0xFFFF) + content


def _rar4_stored(entries):
    archive = bytearray(b"Rar!\x1a\x07\x00")
    archive.extend(_rar_block(0x73, 0, b"\x00" * 6))
    for name, payload in entries:
        encoded_name = name.encode("ascii")
        body = struct.pack(
            "<IIBIIBBHI",
            len(payload),
            len(payload),
            2,
            zlib.crc32(payload) & 0xFFFFFFFF,
            0x58210000,
            20,
            0x30,
            len(encoded_name),
            0x20,
        )
        archive.extend(_rar_block(0x74, 0x8000, body + encoded_name))
        archive.extend(payload)
    archive.extend(_rar_block(0x7B, 0x4000, b""))
    return bytes(archive)


def _write_rar(tmp_path, entries, name="chart.rar"):
    path = tmp_path / name
    path.write_bytes(_rar4_stored(entries))
    return path


def test_rar_target_with_no_space_is_rejected_before_conversion(tmp_path, monkeypatch):
    source = _write_rar(
        tmp_path,
        [
            ("main.adofai", _CHART_BYTES),
            ("song.ogg", b"A" * (8 * 1024 * 1024)),
        ],
    )
    original = source.read_bytes()
    converted = []

    def probe_convert(*args):
        converted.append(len(args))
        raise AssertionError("conversion started despite no target space")

    monkeypatch.setattr(chart_formats, "_convert", probe_convert)
    monkeypatch.setattr(
        core.shutil, "disk_usage", lambda path: SimpleNamespace(free=0),
    )

    with pytest.raises(core.ArchiveExtractionError, match="空间不足"):
        core.extract_chart_archive(source)

    assert converted == []
    assert source.read_bytes() == original
    assert list(tmp_path.iterdir()) == [source]


def _isolated_roots(tmp_path):
    temporary = tmp_path / "temporary"
    target = tmp_path / "target"
    temporary.mkdir()
    target.mkdir()
    return temporary, target


def _probe_conversion(monkeypatch):
    calls = []
    original = chart_formats._convert

    def probe(*args):
        calls.append(len(args))
        return original(*args)

    monkeypatch.setattr(chart_formats, "_convert", probe)
    return calls


def _disk_map(monkeypatch, values):
    normalized = {str(path): free for path, free in values.items()}

    def disk_usage(path):
        return SimpleNamespace(free=normalized[str(path)])

    monkeypatch.setattr(core.shutil, "disk_usage", disk_usage)


def test_separate_volume_target_space_is_checked_before_conversion(tmp_path, monkeypatch):
    temporary, target = _isolated_roots(tmp_path)
    source = _write_rar(
        target,
        [
            ("main.adofai", _CHART_BYTES),
            ("song.ogg", b"A" * (4 * 1024**2)),
        ],
    )
    original = source.read_bytes()
    calls = []

    def probe(*args):
        calls.append(len(args))
        raise AssertionError("conversion started with no target space")

    monkeypatch.setattr(chart_formats, "_convert", probe)
    monkeypatch.setattr(chart_formats.tempfile, "gettempdir", lambda: str(temporary))
    monkeypatch.setattr(chart_formats, "_same_volume", lambda first, second: False)
    _disk_map(
        monkeypatch,
        {temporary: 64 * 1024**2, target: 0},
    )

    with pytest.raises(core.ArchiveExtractionError, match="解压空间不足"):
        core.extract_chart_archive(source)

    assert calls == []
    assert source.read_bytes() == original
    assert list(target.iterdir()) == [source]
    assert list(temporary.iterdir()) == []


def test_separate_volume_temporary_space_sums_all_members(tmp_path, monkeypatch):
    temporary, target = _isolated_roots(tmp_path)
    source = _write_rar(
        target,
        [
            ("main.adofai", _CHART_BYTES),
            ("first.ogg", b"A" * (2 * 1024**2)),
            ("second.ogg", b"B" * (2 * 1024**2)),
        ],
    )
    original = source.read_bytes()
    converted = []

    def probe(*args):
        converted.append(len(args))
        raise AssertionError("conversion started with insufficient temporary space")

    monkeypatch.setattr(chart_formats, "_convert", probe)
    monkeypatch.setattr(chart_formats.tempfile, "gettempdir", lambda: str(temporary))
    monkeypatch.setattr(chart_formats, "_same_volume", lambda first, second: False)
    _disk_map(
        monkeypatch,
        {temporary: 3 * 1024**2, target: 64 * 1024**2},
    )

    with pytest.raises(core.ArchiveExtractionError, match="临时目录空间不足"):
        core.extract_chart_archive(source)

    assert converted == []
    assert source.read_bytes() == original
    assert list(target.iterdir()) == [source]
    assert list(temporary.iterdir()) == []


def test_same_volume_requires_converted_and_extracted_space_together(tmp_path, monkeypatch):
    temporary, target = _isolated_roots(tmp_path)
    source = _write_rar(
        target,
        [
            ("main.adofai", _CHART_BYTES),
            ("song.ogg", b"A" * (4 * 1024**2)),
        ],
    )
    original = source.read_bytes()
    converted = []

    def probe(*args):
        converted.append(len(args))
        raise AssertionError("conversion started without space for both copies")

    monkeypatch.setattr(chart_formats, "_convert", probe)
    monkeypatch.setattr(chart_formats.tempfile, "gettempdir", lambda: str(temporary))
    monkeypatch.setattr(chart_formats, "_same_volume", lambda first, second: True)
    _disk_map(
        monkeypatch,
        {temporary: 6 * 1024**2, target: 6 * 1024**2},
    )

    with pytest.raises(core.ArchiveExtractionError, match="解压空间不足"):
        core.extract_chart_archive(source)

    assert converted == []
    assert source.read_bytes() == original
    assert list(target.iterdir()) == [source]
    assert list(temporary.iterdir()) == []


def test_ignored_members_do_not_consume_target_budget(tmp_path, monkeypatch):
    temporary, target = _isolated_roots(tmp_path)
    source = _write_rar(
        target,
        [
            ("main.adofai", _CHART_BYTES),
            ("__MACOSX/junk.ogg", b"J" * (4 * 1024**2)),
        ],
    )
    original = source.read_bytes()
    calls = _probe_conversion(monkeypatch)
    monkeypatch.setattr(chart_formats.tempfile, "gettempdir", lambda: str(temporary))
    monkeypatch.setattr(chart_formats, "_same_volume", lambda first, second: False)
    _disk_map(
        monkeypatch,
        {temporary: 16 * 1024**2, target: 4096},
    )

    result = core.extract_chart_archive(source)

    assert calls == [3]
    assert result.main_path.read_bytes() == _CHART_BYTES
    assert not (result.folder / "__MACOSX").exists()
    assert source.read_bytes() == original
    assert list(temporary.iterdir()) == []


def test_cancellation_after_space_check_does_not_convert(tmp_path, monkeypatch):
    temporary, target = _isolated_roots(tmp_path)
    source = _write_rar(
        target,
        [
            ("main.adofai", _CHART_BYTES),
            ("song.ogg", b"A" * (1024**2)),
        ],
    )
    original = source.read_bytes()
    calls = []

    def probe(*args):
        calls.append(len(args))
        raise AssertionError("conversion started after cancellation")

    event = threading.Event()

    def disk_usage(path):
        if str(path) == str(target):
            event.set()
        return SimpleNamespace(free=64 * 1024**2)

    monkeypatch.setattr(chart_formats, "_convert", probe)
    monkeypatch.setattr(chart_formats.tempfile, "gettempdir", lambda: str(temporary))
    monkeypatch.setattr(chart_formats, "_same_volume", lambda first, second: False)
    monkeypatch.setattr(core.shutil, "disk_usage", disk_usage)

    with pytest.raises(core.ArchiveExtractionCancelled):
        core.extract_chart_archive(source, cancel_event=event)

    assert calls == []
    assert source.read_bytes() == original
    assert list(target.iterdir()) == [source]
    assert list(temporary.iterdir()) == []
