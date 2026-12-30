import base64
import struct
import zlib

import pytest

from adofai_publisher.levellookup import LevelLookup
from adofai_publisher import archive_extract as core, chart_formats
from adofai_publisher.ard_parser import parse_ard
from adofai_publisher.models import LevelInfo


_DISGUISED_URL = "https://cdn.example.invalid/downloads/chart.zip"
_CHART_BYTES = (
    b'{"angleData":[0,90,180,270],"settings":'
    b'{"song":"Archive Format","author":"Charter","bpm":184}}'
)
_SONG_BYTES = b"OggS-synthetic-audio-format"
_IMAGE_BYTES = b"\x89PNG\r\n\x1a\n-synthetic-image"
_SYNTHETIC_FILES = (
    ("level.adofai", _CHART_BYTES),
    ("song.ogg", _SONG_BYTES),
    ("bg.png", _IMAGE_BYTES),
)
_SEVEN_Z_ARCHIVE = base64.b64decode(
    "N3q8ryccAAP9eMp0BQEAAAAAAAAiAAAAAAAAAH0vQ8MAPYiIJyPIIXGs+ta3lGhwsNlVGV+vW5wRMVmBWrA0mz5h"
    "mjI4250T943BmXggp3211Xdr+I/7F5cYsdaiSmpTkhCzoW067VLFcUDi5aZ9DmIt4b+Vqn1LuHE5ITWsfaKpQkhO"
    "qFK/86MZPlbYH5yBjlzUCyyDYaz4o3NDb7N6ZIXn+/AyAAAAgTMHrg/VL8l6lmwpH0grQTJoxsBM00cWPcfCTAQ0"
    "4YPYloK1o4c8MQr6LMGEXYYFotekP7R0LmUvQiI6qLPCnkuV7w0Z8+c58wLGKkdmqmM6BeZwuzI1DJtDDzLwf2YA"
    "4amWCAEq0mQVZbIhPc4x8996kLFVV+///6N7AAAXBoCGAQl/AAcLAQABIwMBAQVdAACAAAyAnwoBZzFOAQAA",
    validate=True,
)


def _rar_block(block_type, flags, body):
    size = 7 + len(body)
    content = bytes((block_type,)) + struct.pack("<HH", flags, size) + body
    return struct.pack("<H", zlib.crc32(content) & 0xFFFF) + content


def _build_rar4_stored(entries):
    archive = bytearray(b"Rar!\x1a\x07\x00")
    archive.extend(_rar_block(0x73, 0, b"\x00" * 6))
    for name, payload in entries:
        directory = payload is None
        if directory:
            payload = b""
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
            0x10 if directory else 0x20,
        )
        archive.extend(_rar_block(0x74, 0x80E0 if directory else 0x8000, body + encoded_name))
        archive.extend(payload)
    archive.extend(_rar_block(0x7B, 0x4000, b""))
    return bytes(archive)


def _vint(value):
    if value < 128:
        return bytes([value])
    return bytes([128 | (value & 127)]) + _vint(value >> 7)


def _rar5_block(fields):
    block = _vint(len(fields)) + fields
    return struct.pack("<I", zlib.crc32(block)) + block


def _build_rar5_stored(entries):
    archive = bytearray(b"Rar!\x1a\x07\x01\x00")
    archive.extend(_rar5_block(b"\x01\x00\x00"))
    for name, data in entries:
        raw = name.encode("utf-8")
        if data is None:
            archive.extend(_rar5_block(b"\x02\x00\x01\x00\x10\x00\x00" + _vint(len(raw)) + raw))
            continue
        length = _vint(len(data))
        header = (b"\x02\x02" + length + b"\x04" + length + b"\x20"
                  + struct.pack("<I", zlib.crc32(data)) + b"\x00\x00" + _vint(len(raw)) + raw)
        archive.extend(_rar5_block(header))
        archive.extend(data)
    archive.extend(_rar5_block(b"\x05\x00\x00"))
    return bytes(archive)


# tar.exe --format 7zip -cf test.7z Pack，含 Pack/level.adofai 和空目录 Pack/Empty。
_DIRECTORY_7Z = base64.b64decode(
    "N3q8ryccAAOmKpnb6AAAAAAAAAAiAAAAAAAAAA1og/oAPYiIJyPIIXGs+ta3lGhwsNlVGV+vW5wRMVmBWrA0mz5h"
    "mjI4250T943BmXggp3211Xdr+I/7F5cYsdaiSmpTkhCzoW067VLFcUDi5aZ9DmIt4b+Vqn1LuUQaav//tT8AAAAA"
    "gTMHrg/TqbJ9QMCQ00PE4fnoUdV3+A1iVyGIEhKzRw1xOIonSaHkNv8T8nHQHDWPIKJ/4l3tDKdAEKkDstN4VDZL"
    "EC3hwoO1B+Jx4xHgxt7weYOpYQEZsmxbAvakJYly188GsLvuNcMu6s4IUAcGG+Kxiu0vSPdAmyy8s51N8//+RFaA"
    "FwZiAQmAhgAHCwEAASMDAQEFXQAAgAAMgNUKAUviHjQAAA==", validate=True,
)
_DIRECTORY_ENTRIES = (("Pack", None), ("Pack/level.adofai", _CHART_BYTES), ("Pack/Empty", None))
_DIRECTORY_CASES = (
    pytest.param(".7z", _DIRECTORY_7Z, id="7z"),
    pytest.param(".rar", _build_rar4_stored(_DIRECTORY_ENTRIES), id="rar4"),
    pytest.param(".rar", _build_rar5_stored(_DIRECTORY_ENTRIES), id="rar5"),
)


@pytest.mark.parametrize("suffix, payload", _DIRECTORY_CASES)
def test_explicit_directories(tmp_path, suffix, payload):
    lookup = LevelLookup()
    lookup.session = _ChunkedArchiveSession(payload)
    level = _synthetic_level()
    target = lookup.download_level(level.tuf_id, tmp_path, level=level, organize=False, extract=True)
    assert target == tmp_path / level.song / "level.adofai"
    assert target.read_bytes() == _CHART_BYTES
    assert (target.parent / "Empty").is_dir()
    saved, = tmp_path.glob("*" + suffix)
    assert saved.read_bytes() == payload
    assert parse_ard(str(saved)).song == "Archive Format"


_RAR4_ARCHIVE = _build_rar4_stored(_SYNTHETIC_FILES)
_ARCHIVE_CASES = (
    pytest.param(".7z", _SEVEN_Z_ARCHIVE, id="7z"),
    pytest.param(".rar", _RAR4_ARCHIVE, id="rar4"),
    pytest.param(".rar", _build_rar5_stored(_SYNTHETIC_FILES), id="rar5"),
)


class _ChunkedArchiveResponse:
    status_code = 200

    def __init__(self, url, payload):
        self.url = url
        self.payload = payload
        self.headers = {"Content-Length": str(len(payload))}

    def iter_content(self, chunk_size=65536):
        yield self.payload[:1]
        yield self.payload[1:]


class _ChunkedArchiveSession:
    def __init__(self, payload):
        self.payload = payload

    def get(self, url, **kwargs):
        return _ChunkedArchiveResponse(url, self.payload)


def _synthetic_level():
    return LevelInfo(
        tuf_id=17643,
        song="Archive Format",
        charter="Charter",
        difficulty="P15",
        dl_link=_DISGUISED_URL,
    )


@pytest.mark.parametrize("suffix, archive_bytes", _ARCHIVE_CASES)
@pytest.mark.parametrize("force", [False, True], ids=["modified", "forced"])
def test_scan_one_conversion_and_cancel_refresh(tmp_path, monkeypatch, suffix, archive_bytes, force):
    import os
    from threading import Event
    from copy import deepcopy
    from adofai_publisher.level_library import LevelLibraryDB, ScanCancelled

    path = tmp_path / ("sample" + suffix)
    path.write_bytes(archive_bytes)
    db = LevelLibraryDB(tmp_path / "index.json")
    event = Event()
    seen = []
    convert = chart_formats._convert

    def observe(source, output, cancel):
        seen.append((cancel, output))
        return convert(source, output, cancel)

    monkeypatch.setattr(chart_formats, "_convert", observe)
    db.scan(tmp_path, cancel_event=event)
    assert [item[0] for item in seen] == [event]
    assert seen[0][1].closed
    assert db.all()[0]["variant"] == "level.adofai"
    # 未变更时应跳过转换。取消钩子需要命中实际转换分支。
    cached = db.scan(tmp_path, cancel_event=event)
    assert cached.cached_count == 1 and len(seen) == 1
    if not force:
        info = path.stat()
        os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + 2_000_000_000))
        assert path.stat().st_mtime_ns != info.st_mtime_ns
    before = deepcopy(db.all())

    def interrupt(source, output, cancel):
        event.set()
        return observe(source, output, cancel)

    monkeypatch.setattr(chart_formats, "_convert", interrupt)
    with pytest.raises(ScanCancelled):
        db.scan(tmp_path, cancel_event=event, force_rescan=force)
    assert [item[0] for item in seen] == [event, event]
    assert seen[-1][1].closed
    assert db.all() == before and path.read_bytes() == archive_bytes


def test_archive_refresh_keeps_selected_member_and_reads_once(tmp_path, monkeypatch):
    from adofai_publisher.level_library import LevelLibraryDB

    sample = tmp_path / "multi.rar"
    sample.write_bytes(_build_rar4_stored([
        ("level.adofai", _CHART_BYTES),
        ("bonus.adofai", _CHART_BYTES.replace(b"184", b"210")),
    ]))
    db = LevelLibraryDB(tmp_path / "index.json")
    db.scan(tmp_path)
    entry = db.all()[0]
    assert entry["bpm"] == 184
    db.set_variant(entry["key"], "bonus.adofai")
    db.save()
    db = LevelLibraryDB(db.path)
    calls = []
    convert = chart_formats._convert

    def observe(*args):
        calls.append(1)
        return convert(*args)

    monkeypatch.setattr(chart_formats, "_convert", observe)
    db.scan(tmp_path)
    assert calls == [1]
    assert [(e["variant"], e["bpm"]) for e in db.all()] == [("bonus.adofai", 210)]


@pytest.mark.parametrize("suffix, archive_bytes", _ARCHIVE_CASES)
def test_download_level_preserves_original_7z_or_rar_package(
    tmp_path, suffix, archive_bytes,
):
    lookup = LevelLookup()
    lookup.session = _ChunkedArchiveSession(archive_bytes)
    level = _synthetic_level()

    target = lookup.download_level(
        level.tuf_id,
        tmp_path,
        filename_template="package-{tuf_id}",
        level=level,
        organize=False,
    )

    assert target == tmp_path / f"package-{level.tuf_id}{suffix}"
    assert target.read_bytes() == archive_bytes
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize("suffix, archive_bytes", _ARCHIVE_CASES)
def test_download_level_extracts_7z_or_rar_package(
    tmp_path, suffix, archive_bytes,
):
    lookup = LevelLookup()
    lookup.session = _ChunkedArchiveSession(archive_bytes)
    level = _synthetic_level()

    target = lookup.download_level(
        level.tuf_id,
        tmp_path,
        level=level,
        organize=False,
        extract=True,
    )

    assert target == tmp_path / level.song / "level.adofai"
    assert target.read_bytes() == _CHART_BYTES
    assert (target.parent / "song.ogg").read_bytes() == _SONG_BYTES
    assert (target.parent / "bg.png").read_bytes() == _IMAGE_BYTES
    saved_archives = [path for path in tmp_path.iterdir() if path.is_file()]
    assert len(saved_archives) == 1
    assert saved_archives[0].suffix == suffix
    assert saved_archives[0].read_bytes() == archive_bytes


@pytest.mark.parametrize("suffix, payload", _ARCHIVE_CASES)
def test_read_package_without_extracting(tmp_path, suffix, payload):
    path = tmp_path / ("chart" + suffix)
    path.write_bytes(payload)
    profile = parse_ard(str(path))
    assert not profile.error
    assert profile.song == "Archive Format"
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("payload, reason", [
    (_SEVEN_Z_ARCHIVE[:20], "7z / RAR"),
    (_RAR4_ARCHIVE[:45], "7z / RAR"),
    (_build_rar4_stored([("../outside.adofai", _CHART_BYTES)]), "不安全"),
    (_build_rar5_stored([("con.adofai", _CHART_BYTES)]), "不安全"),
    (_build_rar5_stored([("../outside", None), *_DIRECTORY_ENTRIES]), "不安全"),
    (_build_rar4_stored([("Pack/Empty", b"x"), *_DIRECTORY_ENTRIES]), "重名|冲突"),
    (_build_rar4_stored([("level.adofai", b"{}"), ("LEVEL.adofai", b"{}")]), "压缩包包含重名成员"),
])
def test_reject_invalid_package(tmp_path, payload, reason):
    path = tmp_path / ("chart" + chart_formats.package_suffix(payload))
    path.write_bytes(payload)
    with pytest.raises(core.ArchiveExtractionError, match=reason):
        core.extract_chart_archive(path)
    assert list(tmp_path.iterdir()) == [path]
    assert path.read_bytes() == payload


def test_missing_decoder_keeps_download(tmp_path, monkeypatch):
    from adofai_publisher.levellookup import LookupError

    def missing():
        raise OSError("no decoder")

    monkeypatch.setattr(chart_formats, "_reader_api", missing)
    lookup = LevelLookup()
    lookup.session = _ChunkedArchiveSession(_SEVEN_Z_ARCHIVE)
    level = _synthetic_level()
    with pytest.raises(LookupError, match="手动解压"):
        lookup.download_level(level.tuf_id, tmp_path, level=level, organize=False, extract=True)
    saved, = tmp_path.iterdir()
    assert saved.suffix == ".7z"
    assert saved.read_bytes() == _SEVEN_Z_ARCHIVE


@pytest.mark.parametrize("key, limit", [
    ("MAX_FILE_BYTES", len(_CHART_BYTES) - 1),
    ("MAX_TOTAL_BYTES", len(_CHART_BYTES)),
    ("MAX_ARCHIVE_MEMBERS", 2),
])
def test_conversion_limits(tmp_path, monkeypatch, key, limit):
    path = tmp_path / "chart.7z"
    path.write_bytes(_SEVEN_Z_ARCHIVE)
    monkeypatch.setattr(core, key, limit)
    with pytest.raises(core.ArchiveExtractionError, match="安全限制"):
        core.extract_chart_archive(path)
    assert list(tmp_path.iterdir()) == [path]


def test_cancel_native_stream(tmp_path):
    class CancelDuringData:
        checks = 0

        def is_set(self):
            self.checks += 1
            return self.checks >= 3

    path = tmp_path / "chart.rar"
    path.write_bytes(_RAR4_ARCHIVE)
    with path.open("rb") as source, pytest.raises(core.ArchiveExtractionCancelled):
        with chart_formats.package_stream(source, CancelDuringData()):
            pytest.fail("取消后不应返回解码结果")
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("suffix, payload", _ARCHIVE_CASES)
def test_scan_package_and_extracted_copy(tmp_path, suffix, payload):
    from adofai_publisher.level_library import LevelLibraryDB

    path = tmp_path / ("chart" + suffix)
    path.write_bytes(payload)
    db = LevelLibraryDB(tmp_path / "library.json")
    db.scan(tmp_path)
    entry, = db.all()
    assert entry["song"] == "Archive Format"
    assert entry["tilecount"] == 4
    extracted = core.extract_chart_archive(path)
    other = LevelLibraryDB(tmp_path / "another.json")
    other.scan(tmp_path)
    copy, = other.all()
    assert copy["path"] == str(extracted.main_path)
