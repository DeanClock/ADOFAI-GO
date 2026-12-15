import io
import json
import threading
import zipfile
from pathlib import Path

import pytest

from adofai_publisher.levellookup import (
    DownloadCancelled,
    LevelLookup,
    LookupError,
    extract_level_to_library,
    install_level_file,
)
from adofai_publisher.models import LevelInfo


def _payload(song="Icedust"):
    return json.dumps(
        {
            "angleData": [0, 90, 180, 270],
            "settings": {"song": song, "author": "Charter", "bpm": 184},
        }
    )


def _write_zip(path, entries):
    with zipfile.ZipFile(path, "w") as archive:
        for name, payload in entries.items():
            archive.writestr(name, payload)
    return path


class _ZipResponse:
    status_code = 200
    url = "https://cdn.tuforums.com/zips/demo/Song.zip"

    def __init__(self, payload):
        self.payload = payload

    def iter_content(self, chunk_size=65536):
        yield self.payload


class _ZipSession:
    def __init__(self, payload):
        self.payload = payload

    def get(self, url, **kwargs):
        return _ZipResponse(self.payload)


def _zip_bytes(entries):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, payload in entries.items():
            archive.writestr(name, payload)
    return buffer.getvalue()


def test_large_chart_budget_is_separate_from_mod_budget():
    from types import SimpleNamespace
    from adofai_publisher import archive_extract as core, local_mod, level_library

    # 与 TUF 840 同量级的目录，无需为每轮回归分配 GiB 级文件。
    sizes = [265108390] * 4 + [1240295780 - 4 * 265108390]
    infos = [zipfile.ZipInfo(f"asset{i}.ogg") for i in range(len(sizes))]
    for info, size in zip(infos, sizes):
        info.file_size = info.compress_size = size
    archive = SimpleNamespace(infolist=lambda: infos)
    assert core.MAX_ARCHIVE_BYTES >= 1201939752
    assert len(core._read_members(archive, None)) == len(infos)
    assert level_library._COPY_MAX_BYTES >= sum(sizes)
    assert level_library._COPY_SCAN_BYTES > 2 * sum(sizes)
    assert local_mod.MAX_MOD_ARCHIVE_BYTES == 529 * 1024**2
    assert local_mod.MAX_MOD_TOTAL_BYTES == 512 * 1024**2
    with pytest.raises(core.ArchiveExtractionError, match="总大小"):
        core._read_members(archive, None, total_limit=local_mod.MAX_MOD_TOTAL_BYTES)


@pytest.mark.parametrize("declared", [0, 101])
def test_auto_extract_checks_actual_and_declared_size(tmp_path, monkeypatch, declared):
    from adofai_publisher import levellookup

    monkeypatch.setattr(levellookup, "MAX_ARCHIVE_BYTES", 100)
    response = _ZipResponse(b"")
    response.headers = {"Content-Length": str(declared)}
    response.iter_content = lambda chunk_size: iter((b"PK", b"x" * 99))
    lookup = LevelLookup()
    monkeypatch.setattr(lookup.session, "get", lambda *a, **kw: response)
    level = LevelInfo(tuf_id=840, song="Large", dl_link=response.url)
    with pytest.raises(LookupError, match="压缩包文件大小"):
        lookup.download_level(840, tmp_path, level=level, extract=True)
    assert not any(path.is_file() for path in tmp_path.rglob("*"))


def test_insufficient_extraction_space_keeps_archive(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from adofai_publisher import archive_extract as core

    archive = _write_zip(tmp_path / "large.zip", {"main.adofai": _payload()})
    monkeypatch.setattr(core.shutil, "disk_usage", lambda path: SimpleNamespace(free=1))
    with pytest.raises(core.ArchiveExtractionError, match="解压空间不足"):
        core.extract_chart_archive(archive)
    assert list(tmp_path.iterdir()) == [archive]


def test_extract_flat_package_into_difficulty_folder(tmp_path):
    archive = _write_zip(
        tmp_path / "icedust.zip",
        {
            "level.adofai": _payload(),
            "backup.adofai": _payload("Backup"),
            "Icedust.ogg": b"audio",
            "bg.png": b"image",
        },
    )
    level = LevelInfo(tuf_id=17198, song="Icedust", charter="mik", difficulty="P15")

    main = extract_level_to_library(archive, tmp_path / "levels", level)

    assert main == tmp_path / "levels" / "P" / "P15" / "Icedust" / "level.adofai"
    assert main.is_file()
    assert (main.parent / "Icedust.ogg").read_bytes() == b"audio"
    assert (main.parent / "backup.adofai").is_file()


def test_extract_flattens_single_wrapper_folder(tmp_path):
    archive = _write_zip(
        tmp_path / "wrapped.zip",
        {
            ".DS_Store": b"junk",
            "__MACOSX/._main.adofai": b"junk",
            "Pack/main.adofai": _payload("Wrapped"),
            "Pack/song.ogg": b"audio",
        },
    )
    level = LevelInfo(tuf_id=10001, song="Wrapped", charter="Charter", difficulty="G1")

    main = extract_level_to_library(archive, tmp_path / "levels", level)

    assert main == tmp_path / "levels" / "G" / "G1" / "Wrapped" / "main.adofai"
    assert main.is_file()
    assert not (main.parent / "Pack").exists()


def test_extract_rejects_path_traversal(tmp_path):
    archive = _write_zip(
        tmp_path / "evil.zip",
        {
            "../evil.txt": b"bad",
            "level.adofai": _payload(),
        },
    )
    level = LevelInfo(tuf_id=1, song="Evil", difficulty="U1")

    with pytest.raises(LookupError):
        extract_level_to_library(archive, tmp_path / "levels", level)

    assert not (tmp_path / "evil.txt").exists()


def test_download_level_extracts_and_preserves_archive(tmp_path):
    archive_bytes = _zip_bytes(
        {
            "main.adofai": _payload("SUGARPOT"),
            "song.ogg": b"audio",
        }
    )
    lookup = LevelLookup()
    lookup.session = _ZipSession(archive_bytes)
    level = LevelInfo(
        tuf_id=17643,
        song="SUGARPOT",
        charter="3.14",
        difficulty="P10",
        dl_link="https://example.test/chart",
    )
    progress = []
    stages = []

    target = lookup.download_level(
        17643,
        tmp_path,
        level=level,
        extract=True,
        progress=lambda received, total: progress.append((received, total)),
        stage=stages.append,
    )

    assert target == tmp_path / "P" / "P10" / "SUGARPOT" / "main.adofai"
    assert target.is_file()
    assert (target.parent / "song.ogg").is_file()
    archives = list((tmp_path / "P" / "P10").glob("*.zip"))
    assert len(archives) == 1
    assert archives[0].read_bytes() == archive_bytes
    assert progress[-1] == (len(archive_bytes), len(archive_bytes))
    assert stages == ["download", "extract", "done"]


def test_download_level_cancel_removes_partial_file(tmp_path):
    class _CancelResponse:
        status_code = 200
        url = "https://cdn.tuforums.com/files/demo.ard"
        headers: dict[str, str] = {}

        def iter_content(self, chunk_size=65536):
            yield b'{"angleData":'
            yield b" [0, 90, 180]}"

    class _CancelSession:
        def get(self, url, **kwargs):
            return _CancelResponse()

    lookup = LevelLookup()
    lookup.session = _CancelSession()
    level = LevelInfo(
        tuf_id=88,
        song="Cancel Me",
        charter="Charter",
        difficulty="P10",
        dl_link="https://example.test/chart",
    )
    cancelled = threading.Event()

    with pytest.raises(DownloadCancelled):
        lookup.download_level(
            88,
            tmp_path,
            level=level,
            progress=lambda _received, _total: cancelled.set(),
            cancel_event=cancelled,
        )

    assert not [path for path in tmp_path.rglob("*") if path.is_file()]


def test_extract_cancel_preserves_preexisting_empty_folder(tmp_path, monkeypatch):
    archive = _write_zip(
        tmp_path / "cancel.zip",
        {"main.adofai": _payload("Cancel Extract")},
    )
    level = LevelInfo(tuf_id=89, song="Cancel Extract", difficulty="P10")
    folder = tmp_path / "levels" / "Cancel Extract"
    folder.mkdir(parents=True)

    def fail_after_writing(source, destination, cancel_event=None):
        raise DownloadCancelled("下载已取消")

    monkeypatch.setattr(
        "adofai_publisher.levellookup.extract_level_archive",
        fail_after_writing,
    )

    with pytest.raises(DownloadCancelled):
        extract_level_to_library(
            archive,
            tmp_path / "levels",
            level,
            organize=False,
        )

    assert folder.is_dir()
    assert not list(folder.iterdir())
    assert archive.is_file()


def test_install_preview_package_extracts_when_requested(tmp_path):
    archive = _write_zip(
        tmp_path / "preview.zip",
        {
            "level.adofai": _payload("Preview"),
            "song.ogg": b"audio",
        },
    )
    level = LevelInfo(tuf_id=9, song="Preview", charter="C")

    target = install_level_file(
        archive,
        tmp_path / "levels",
        level,
        "{song} ({tuf_id}).ard",
        organize=False,
        extract=True,
    )

    assert target == tmp_path / "levels" / "Preview" / "level.adofai"
    assert target.is_file()
    assert archive.is_file()


@pytest.mark.parametrize("payload", [
    b"PK\x03\x04truncated", b"PKnot-a-zip", b"not a ZIP", b'{"angleData":[]}',
    _zip_bytes({"song.ogg": b"audio"}),
])
def test_download_extract_rejects_bad_or_missing_main_archive(tmp_path, payload):
    lookup = LevelLookup()
    lookup.session = _ZipSession(payload)
    level = LevelInfo(tuf_id=13, song="Bad Download", dl_link="https://example.test/chart")

    with pytest.raises(LookupError):
        lookup.download_level(13, tmp_path, level=level, extract=True)

    archives = list(tmp_path.rglob("*.zip"))
    assert len(archives) == 1
    assert archives[0].read_bytes() == payload
    assert not list(tmp_path.rglob("*.adofai"))
    assert not list(tmp_path.rglob(".adofai-extract-*"))


def test_download_extract_keeps_different_existing_chart(tmp_path):
    old_folder = tmp_path / "P" / "P10" / "SUGARPOT"
    old_folder.mkdir(parents=True)
    (old_folder / "main.adofai").write_text(_payload("Old"), encoding="utf-8")
    archive_bytes = _zip_bytes({"main.adofai": _payload("SUGARPOT"), "song.ogg": b"audio"})
    lookup = LevelLookup()
    lookup.session = _ZipSession(archive_bytes)
    level = LevelInfo(tuf_id=17643, song="SUGARPOT", difficulty="P10", dl_link="https://example.test/chart")

    target = lookup.download_level(17643, tmp_path, level=level, extract=True)

    assert target.parent != old_folder
    assert target.is_file()
    assert json.loads((old_folder / "main.adofai").read_text(encoding="utf-8"))["settings"]["song"] == "Old"
    assert len(list(tmp_path.rglob("*.zip"))) == 1


def test_download_extract_cancellation_cleans_staging_and_keeps_archive(tmp_path, monkeypatch):
    from adofai_publisher import archive_extract

    archive_bytes = _zip_bytes({"main.adofai": _payload("Cancelled")})
    lookup = LevelLookup()
    lookup.session = _ZipSession(archive_bytes)
    level = LevelInfo(tuf_id=14, song="Cancelled", dl_link="https://example.test/chart")
    event = threading.Event()
    original = archive_extract._stream_member

    def cancel_stream(*args):
        event.set()
        return original(*args)

    monkeypatch.setattr(archive_extract, "_stream_member", cancel_stream)
    with pytest.raises(DownloadCancelled):
        lookup.download_level(14, tmp_path, level=level, extract=True, cancel_event=event)

    assert len(list(tmp_path.rglob("*.zip"))) == 1
    assert not list(tmp_path.rglob("*.adofai"))
    assert not list(tmp_path.rglob(".adofai-extract-*"))


def test_download_archive_with_different_template_stays_next_to_extraction(tmp_path):
    archive_bytes = _zip_bytes({"main.adofai": _payload("Different Stem")})
    lookup = LevelLookup()
    lookup.session = _ZipSession(archive_bytes)
    level = LevelInfo(tuf_id=15, song="Different Stem", difficulty="P10", dl_link="https://example.test/chart")

    target = lookup.download_level(
        15, tmp_path, filename_template="archive-{tuf_id}.zip", level=level, extract=True,
    )

    assert target.parent.name == "Different Stem"
    assert (target.parent.parent / "archive-15.zip").read_bytes() == archive_bytes
