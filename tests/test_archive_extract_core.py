import dataclasses
import io
import json
import os
import stat
import struct
import subprocess
import threading
import zipfile
from pathlib import Path

import pytest

from adofai_publisher import archive_extract as core


def _payload(song="Safe Chart"):
    return json.dumps({"angleData": [0, 90], "settings": {"song": song}}).encode()


def _archive(tmp_path, entries=None, suffix=".zip", compression=zipfile.ZIP_DEFLATED):
    target = tmp_path / f"package{suffix}"
    with zipfile.ZipFile(target, "w", compression=compression) as archive:
        for name, payload in entries or [("main.adofai", _payload()), ("song.ogg", b"audio")]:
            archive.writestr(name, payload)
    return target


def _assert_clean(tmp_path, source):
    assert source.is_file()
    assert not list(tmp_path.glob(".adofai-extract-*"))
    assert not source.with_suffix("").exists()


def _patch_headers(source, *, flags=None, method=None, file_size=None, compressed_size=None):
    payload = bytearray(source.read_bytes())
    local = payload.index(b"PK\x03\x04")
    central = payload.index(b"PK\x01\x02")
    if flags is not None:
        struct.pack_into("<H", payload, local + 6, flags)
        struct.pack_into("<H", payload, central + 8, flags)
    if method is not None:
        struct.pack_into("<H", payload, local + 8, method)
        struct.pack_into("<H", payload, central + 10, method)
    if file_size is not None:
        struct.pack_into("<I", payload, local + 22, file_size)
        struct.pack_into("<I", payload, central + 24, file_size)
    if compressed_size is not None:
        struct.pack_into("<I", payload, local + 18, compressed_size)
        struct.pack_into("<I", payload, central + 20, compressed_size)
    source.write_bytes(payload)


@pytest.mark.parametrize("suffix", [".zip", ".adozip", ".ard", ".adofai"])
def test_archive_sniffing_and_success_preserve_source(tmp_path, suffix):
    source = _archive(tmp_path, suffix=suffix)
    before = source.read_bytes()

    assert core.is_chart_archive(source)
    result = core.extract_chart_archive(source)

    assert result.archive == source
    assert result.folder == source.with_suffix("")
    assert result.main_path == result.folder / "main.adofai"
    assert result.member == "main.adofai"
    assert result.created and not result.reused
    assert source.read_bytes() == before
    assert (result.folder / "song.ogg").read_bytes() == b"audio"
    assert not list(tmp_path.glob(".adofai-extract-*"))


def test_json_ard_is_not_an_archive(tmp_path):
    source = tmp_path / "chart.ard"
    source.write_bytes(_payload())

    assert not core.is_chart_archive(source)
    assert not core.is_archive_candidate(source)
    with pytest.raises(core.ArchiveExtractionError):
        core.extract_chart_archive(source)

    _assert_clean(tmp_path, source)


@pytest.mark.parametrize("suffix", [".ard", ".zip", ".adozip"])
def test_damaged_archive_is_still_a_candidate(tmp_path, suffix):
    source = tmp_path / f"broken{suffix}"
    source.write_bytes(b"PK\x03\x04truncated")

    assert core.is_archive_candidate(source)
    with pytest.raises(core.ArchiveExtractionError):
        core.extract_chart_archive(source)
    _assert_clean(tmp_path, source)


def test_flattens_wrapper_and_ignores_junk(tmp_path):
    source = _archive(tmp_path, [
        ("Pack/", b""),
        ("Pack/main.adofai", _payload()),
        ("Pack/audio/song.ogg", b"audio"),
        ("Pack/empty/", b""),
        ("Pack/Thumbs.db", b"junk"),
        (".DS_Store", b"junk"),
        ("__MACOSX/._main.adofai", b"junk"),
    ])

    result = core.extract_chart_archive(source)

    assert result.member == "main.adofai"
    assert (result.folder / "audio" / "song.ogg").is_file()
    assert (result.folder / "empty").is_dir()
    assert not (result.folder / "Pack").exists()
    assert not (result.folder / "Thumbs.db").exists()
    assert not (result.folder / "__MACOSX").exists()


def test_preserves_multiple_top_level_directories(tmp_path):
    source = _archive(tmp_path, [("Charts/main.adofai", _payload()), ("Audio/song.ogg", b"audio")])

    result = core.extract_chart_archive(source)

    assert result.member == "Charts/main.adofai"
    assert (result.folder / "Audio" / "song.ogg").is_file()


def test_reuses_only_complete_identical_tree(tmp_path):
    source = _archive(tmp_path)
    first = core.extract_chart_archive(source)
    second = core.extract_chart_archive(source)

    assert second.folder == first.folder
    assert second.reused and not second.created
    assert not core.discard_created_extraction(second)

    (first.folder / "extra.txt").write_bytes(b"user file")
    third = core.extract_chart_archive(source)

    assert third.folder == tmp_path / "package-1"
    assert (first.folder / "extra.txt").read_bytes() == b"user file"
    fourth = core.extract_chart_archive(source)
    assert fourth.folder == third.folder and fourth.reused


@pytest.mark.parametrize("change", ["content", "missing", "extra_directory", "empty"])
def test_explicit_conflict_preserves_existing_destination(tmp_path, change):
    source = _archive(tmp_path)
    folder = source.with_suffix("")
    if change == "empty":
        folder.mkdir()
    else:
        core.extract_chart_archive(source)
        if change == "content":
            (folder / "song.ogg").write_bytes(b"changed")
        elif change == "missing":
            (folder / "song.ogg").unlink()
        else:
            (folder / "user_directory").mkdir()
    before = {path.relative_to(folder).as_posix(): path.read_bytes() if path.is_file() else None
              for path in folder.rglob("*")}

    with pytest.raises(core.ArchiveDestinationConflict):
        core.extract_chart_archive(source, destination=folder)

    assert folder.is_dir()
    assert before == {path.relative_to(folder).as_posix(): path.read_bytes() if path.is_file() else None
                      for path in folder.rglob("*")}
    assert not list(tmp_path.glob(".adofai-extract-*"))


@pytest.mark.parametrize("name", [
    "../outside.txt", "/absolute.txt", "C:/drive.txt", "//server/share.txt",
    "folder/../outside.txt", "folder\\..\\outside.txt", "\\absolute.txt",
    "folder/./file.txt", "folder//file.txt", "NUL.txt", "CON", "prn.ogg",
    "aux.txt", "com1.txt", "LPT9.bin", "COM¹.txt", "CONIN$.txt", "CON .txt", "bad:name",
    "bad?name", "bad*name", "bad<name", "bad>name", 'bad"name', "bad|name",
    "trailing./file.txt", "trailing /file.txt", "folder/file.", "folder/file ",
    "bad\x00name", "bad\x01name", "bad\x7fname", "bad\x85name", "a" * 256,
])
def test_rejects_unsafe_member_names(tmp_path, name):
    source = _archive(tmp_path, [("main.adofai", _payload()), (name, b"bad")])
    if "\\" in name:
        source.write_bytes(source.read_bytes().replace(name.replace("\\", "/").encode(), name.encode()))
    if "\x00" in name:
        payload = source.read_bytes().replace(b"bad", b"b\x00d")
        source.write_bytes(payload)

    with pytest.raises(core.ArchiveExtractionError):
        core.extract_chart_archive(source)

    _assert_clean(tmp_path, source)
    assert not (tmp_path.parent / "outside.txt").exists()


def test_accepts_safe_windows_member_separators_and_preserves_mapping(tmp_path):
    source = _archive(tmp_path, [("main.adofai", _payload()), ("assets/song.ogg", b"audio")])
    source.write_bytes(source.read_bytes().replace(b"assets/song.ogg", b"assets\\song.ogg"))

    result = core.extract_chart_archive(source)

    assert result.member == "main.adofai"
    assert (result.folder / "assets" / "song.ogg").read_bytes() == b"audio"


@pytest.mark.parametrize("change", ["name", "size", "crc", "method", "flags"])
def test_local_header_must_match_central_directory(tmp_path, change):
    source = _archive(tmp_path)
    payload = bytearray(source.read_bytes())
    if change == "name":
        payload[30:34] = b"MAIN"
    elif change == "size":
        struct.pack_into("<I", payload, 22, 1)
    elif change == "crc":
        struct.pack_into("<I", payload, 14, 1)
    elif change == "method":
        struct.pack_into("<H", payload, 8, 0)
    else:
        struct.pack_into("<H", payload, 6, 0x800)
    source.write_bytes(payload)

    with pytest.raises(core.ArchiveExtractionError, match="不符"):
        core.extract_chart_archive(source)

    _assert_clean(tmp_path, source)


def test_local_and_central_names_compare_after_separator_normalization(tmp_path):
    source = _archive(tmp_path, [("main.adofai", _payload()), ("assets/song.ogg", b"audio")])
    payload = source.read_bytes().replace(b"assets/song.ogg", b"assets\\song.ogg", 1)
    source.write_bytes(payload)

    result = core.extract_chart_archive(source)

    assert (result.folder / "assets" / "song.ogg").read_bytes() == b"audio"


def test_utf8_member_names_are_validated_and_kept(tmp_path):
    source = _archive(tmp_path, [("谱面/main.adofai", _payload()), ("谱面/曲目.ogg", b"audio")])

    result = core.extract_chart_archive(source)

    assert (result.folder / "曲目.ogg").read_bytes() == b"audio"


def test_legacy_cp437_member_names_are_validated_and_kept(tmp_path):
    source = _archive(tmp_path, [("main.adofai", _payload()), ("cafe.ogg", b"audio")])
    source.write_bytes(source.read_bytes().replace(b"cafe.ogg", b"caf\x82.ogg"))

    result = core.extract_chart_archive(source)

    assert (result.folder / "café.ogg").read_bytes() == b"audio"


@pytest.mark.parametrize("length", [core.COPY_CHUNK_BYTES - 1, core.COPY_CHUNK_BYTES,
                                    core.COPY_CHUNK_BYTES + 1, core.COPY_CHUNK_BYTES * 3 + 17])
def test_streams_files_across_chunk_boundaries(tmp_path, length):
    audio = (os.urandom(4096) * (length // 4096 + 1))[:length]
    source = _archive(tmp_path, [("main.adofai", _payload()), ("song.ogg", audio)])

    result = core.extract_chart_archive(source)

    assert (result.folder / "song.ogg").read_bytes() == audio


@pytest.mark.parametrize("failure", ["cancel", "write_error"])
def test_failure_after_first_stream_chunk_cleans_staging(tmp_path, monkeypatch, failure):
    audio = os.urandom(core.COPY_CHUNK_BYTES * 3)
    source = _archive(tmp_path, [("main.adofai", _payload()), ("song.ogg", audio)])
    event = threading.Event()
    original = core._stream_member
    writes = []

    class FailingWriter:
        def __init__(self, writer):
            self.writer = writer

        def write(self, chunk):
            writes.append(len(chunk))
            self.writer.write(chunk)
            if failure == "cancel":
                event.set()
            else:
                raise OSError("synthetic disk full")

    def intercept(archive, handle, member, writer, budget, cancel_event):
        if member.info.filename == "song.ogg":
            writer = FailingWriter(writer)
        return original(archive, handle, member, writer, budget, cancel_event)

    monkeypatch.setattr(core, "_stream_member", intercept)
    expected = core.ArchiveExtractionCancelled if failure == "cancel" else core.ArchiveExtractionError
    with pytest.raises(expected):
        core.extract_chart_archive(source, cancel_event=event)

    assert len(writes) == 1
    _assert_clean(tmp_path, source)


@pytest.mark.parametrize("entries", [
    [("main.adofai", _payload()), ("MAIN.ADOFAI", _payload())],
    [("main.adofai", _payload()), ("main.adofai", _payload())],
    [("main.adofai", _payload()), ("item", b"file"), ("item/child", b"child")],
    [("main.adofai", _payload()), ("item/child", b"child"), ("item", b"file")],
    [("main.adofai", _payload()), ("item/", b""), ("item", b"file")],
    [("main.adofai", _payload()), ("Folder/a", b"a"), ("folder/b", b"b")],
])
def test_rejects_case_insensitive_duplicates_and_parent_conflicts(tmp_path, entries):
    source = _archive(tmp_path, entries)

    with pytest.raises(core.ArchiveExtractionError):
        core.extract_chart_archive(source)

    _assert_clean(tmp_path, source)


@pytest.mark.parametrize("file_type", [stat.S_IFLNK, stat.S_IFIFO, stat.S_IFCHR, stat.S_IFBLK, stat.S_IFSOCK])
def test_rejects_special_unix_members(tmp_path, file_type):
    member = zipfile.ZipInfo("special")
    member.create_system = 3
    member.external_attr = (file_type | 0o644) << 16
    source = _archive(tmp_path, [("main.adofai", _payload()), (member, b"target")])

    with pytest.raises(core.ArchiveExtractionError):
        core.extract_chart_archive(source)

    _assert_clean(tmp_path, source)


def test_rejects_dos_directory_attribute_without_directory_name(tmp_path):
    member = zipfile.ZipInfo("not-a-directory")
    member.external_attr = 0x10
    source = _archive(tmp_path, [("main.adofai", _payload()), (member, b"")])

    with pytest.raises(core.ArchiveExtractionError, match="DOS 目录属性"):
        core.extract_chart_archive(source)

    _assert_clean(tmp_path, source)


@pytest.mark.parametrize("mutation", ["same_size", "same_mtime", "replacement", "new_file", "deletion"])
def test_reuse_revalidates_all_files_after_later_hashes(tmp_path, monkeypatch, mutation):
    source = _archive(tmp_path)
    first = core.extract_chart_archive(source)
    original = core._digest_handle
    checked = []
    changed = []

    def mutate_after_previous_hash(handle, cancel_event):
        digest = original(handle, cancel_event)
        current = Path(handle.name)
        if current.parent == first.folder:
            if checked and not changed:
                previous = checked[0]
                file_stat = previous.stat()
                payload = previous.read_bytes()
                replacement = bytes([payload[0] ^ 1]) + payload[1:]
                if mutation in ("same_size", "same_mtime"):
                    previous.write_bytes(replacement)
                    if mutation == "same_mtime":
                        os.utime(previous, ns=(file_stat.st_atime_ns, file_stat.st_mtime_ns))
                elif mutation == "replacement":
                    temporary = previous.with_name("replacement.tmp")
                    temporary.write_bytes(payload)
                    os.utime(temporary, ns=(file_stat.st_atime_ns, file_stat.st_mtime_ns))
                    os.replace(temporary, previous)
                elif mutation == "new_file":
                    (first.folder / "user.txt").write_bytes(b"user data")
                else:
                    previous.unlink()
                changed.append(previous)
            checked.append(current)
        return digest

    monkeypatch.setattr(core, "_digest_handle", mutate_after_previous_hash)
    result = core.extract_chart_archive(source)

    assert changed
    assert result.created and not result.reused
    assert result.folder == tmp_path / "package-1"
    if mutation == "new_file":
        assert (first.folder / "user.txt").read_bytes() == b"user data"
    elif mutation == "deletion":
        assert not changed[0].exists()
    else:
        assert changed[0].is_file()
    assert not list(tmp_path.glob(".adofai-extract-*"))


def test_reuse_second_hash_pass_propagates_cancellation(tmp_path, monkeypatch):
    source = _archive(tmp_path)
    first = core.extract_chart_archive(source)
    original = core._digest_handle
    event = threading.Event()
    calls = []

    def cancel_second_pass(handle, cancel_event):
        digest = original(handle, cancel_event)
        if Path(handle.name).parent == first.folder:
            calls.append(handle.name)
            if len(calls) == 3:
                event.set()
        return digest

    monkeypatch.setattr(core, "_digest_handle", cancel_second_pass)
    with pytest.raises(core.ArchiveExtractionCancelled):
        core.extract_chart_archive(source, cancel_event=event)

    assert len(calls) == 3
    assert first.main_path.is_file()
    assert not (tmp_path / "package-1").exists()
    assert not list(tmp_path.glob(".adofai-extract-*"))


@pytest.mark.parametrize("flags", [1, 0x20, 0x40, 0x2000])
def test_rejects_encryption_and_patch_flags(tmp_path, flags):
    source = _archive(tmp_path)
    _patch_headers(source, flags=flags)

    with pytest.raises(core.ArchiveExtractionError):
        core.extract_chart_archive(source)

    _assert_clean(tmp_path, source)


@pytest.mark.parametrize("method", [12, 14, 99])
def test_rejects_unsupported_compression(tmp_path, method):
    source = _archive(tmp_path)
    _patch_headers(source, method=method)

    with pytest.raises(core.ArchiveExtractionError):
        core.extract_chart_archive(source)

    _assert_clean(tmp_path, source)


@pytest.mark.parametrize("setting,value", [
    ("MAX_ARCHIVE_MEMBERS", 1), ("MAX_FILE_BYTES", 2),
    ("MAX_TOTAL_BYTES", 2), ("MAX_COMPRESSION_RATIO", 1),
    ("MAX_MAIN_BYTES", 2), ("MAX_PATH_CHARS", 20), ("MAX_CENTRAL_DIRECTORY_BYTES", 20),
    ("MAX_ARCHIVE_BYTES", 20),
])
def test_preflight_and_main_limits(tmp_path, monkeypatch, setting, value):
    source = _archive(tmp_path, [("main.adofai", _payload()), ("big.bin", b"x" * 10000)])
    monkeypatch.setattr(core, setting, value)

    with pytest.raises(core.ArchiveExtractionError):
        core.extract_chart_archive(source)

    _assert_clean(tmp_path, source)


@pytest.mark.parametrize("compression", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED])
def test_rejects_forged_uncompressed_size_including_stream_overrun(tmp_path, compression):
    source = _archive(tmp_path, [("main.adofai", _payload())], compression=compression)
    _patch_headers(source, file_size=1)

    with pytest.raises(core.ArchiveExtractionError, match="实际大小"):
        core.extract_chart_archive(source)

    _assert_clean(tmp_path, source)


@pytest.mark.parametrize("setting,value", [
    ("MAX_FILE_BYTES", 2), ("MAX_TOTAL_BYTES", 2),
    ("MAX_COMPRESSION_RATIO", 0), ("MAX_ARCHIVE_MEMBERS", 1),
])
def test_stream_limits_are_rechecked_after_preflight(tmp_path, monkeypatch, setting, value):
    source = _archive(tmp_path)
    original = core._read_members

    def lower_limit(archive, cancel_event):
        members = original(archive, cancel_event)
        monkeypatch.setattr(core, setting, value)
        return members

    monkeypatch.setattr(core, "_read_members", lower_limit)
    with pytest.raises(core.ArchiveExtractionError, match="超过安全限制"):
        core.extract_chart_archive(source)

    _assert_clean(tmp_path, source)


def _descriptor_archive(tmp_path, *, zip64=False):
    class NonSeekable:
        def __init__(self):
            self.buffer = io.BytesIO()

        def write(self, payload):
            return self.buffer.write(payload)

        def flush(self):
            pass

    buffer = NonSeekable()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as opened:
        with opened.open("main.adofai", "w", force_zip64=zip64) as member:
            member.write(_payload())
    source = tmp_path / "package.zip"
    source.write_bytes(buffer.buffer.getvalue())
    return source


@pytest.mark.parametrize("zip64", [False, True])
def test_valid_data_descriptor_is_supported(tmp_path, zip64):
    source = _descriptor_archive(tmp_path, zip64=zip64)

    assert core.extract_chart_archive(source).main_path.read_bytes() == _payload()


@pytest.mark.parametrize("zip64", [False, True])
def test_invalid_data_descriptor_fails(tmp_path, zip64):
    source = _descriptor_archive(tmp_path, zip64=zip64)
    payload = bytearray(source.read_bytes())
    offset = payload.index(b"PK\x07\x08")
    payload[offset + 4] ^= 1
    source.write_bytes(payload)

    with pytest.raises(core.ArchiveExtractionError, match="数据描述符"):
        core.extract_chart_archive(source)

    _assert_clean(tmp_path, source)


def test_zip64_huge_declared_size_rejected_before_writing(tmp_path):
    source = tmp_path / "package.zip"
    info = zipfile.ZipInfo("main.adofai")
    info.extra = struct.pack("<HHQQ", 1, 16, core.MAX_FILE_BYTES + 1, len(_payload()))
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr(info, _payload())
    payload = bytearray(source.read_bytes())
    central = payload.index(b"PK\x01\x02")
    struct.pack_into("<I", payload, central + 24, 0xFFFFFFFF)
    source.write_bytes(payload)

    with pytest.raises(core.ArchiveExtractionError, match="单文件大小"):
        core.extract_chart_archive(source)

    _assert_clean(tmp_path, source)


def test_cleanup_failure_preserves_primary_error_and_logs_staging(tmp_path, monkeypatch, caplog):
    source = _archive(tmp_path, [("main.adofai", b"not JSON")])

    def fail_cleanup(_folder):
        raise PermissionError("synthetic cleanup failure")

    monkeypatch.setattr(core.shutil, "rmtree", fail_cleanup)
    with pytest.raises(core.ArchiveExtractionError, match="JSON 解析失败"):
        core.extract_chart_archive(source)

    assert not source.with_suffix("").exists()
    assert source.is_file()
    staging = list(tmp_path.glob(".adofai-extract-*"))
    assert len(staging) == 1
    assert str(staging[0]) in caplog.text
    assert "synthetic cleanup failure" in caplog.text


@pytest.mark.parametrize("mutation", ["root_file", "nested_file", "replacement", "metadata", "junction", "type"])
def test_unowned_staging_changes_are_preserved_with_primary_error(tmp_path, monkeypatch, caplog, mutation):
    source = _archive(tmp_path, [("main.adofai", _payload()), ("assets/audio.ogg", b"audio")])
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "user.txt").write_bytes(b"user bytes")
    touched = []

    def mutate_staging(_payload):
        staging = next(tmp_path.glob(".adofai-extract-*"))
        if mutation == "root_file":
            protected = staging / "user.txt"
            protected.write_bytes(b"user bytes")
        elif mutation == "nested_file":
            protected = staging / "assets" / "user.txt"
            protected.write_bytes(b"user bytes")
        elif mutation == "metadata":
            initial = staging.stat()
            os.utime(staging, ns=(initial.st_atime_ns, initial.st_mtime_ns + 1_000_000_000))
            protected = staging / "main.adofai"
        elif mutation == "type":
            protected = staging / "assets" / "audio.ogg"
            protected.unlink()
            protected.mkdir()
            (protected / "user.txt").write_bytes(b"user bytes")
        else:
            staging.rename(staging.with_name(staging.name + "-original"))
            if mutation == "replacement":
                staging.mkdir()
                protected = staging / "user.txt"
                protected.write_bytes(b"user bytes")
            else:
                if os.name == "nt":
                    subprocess.run(["cmd", "/c", "mklink", "/J", str(staging), str(outside)],
                                   check=True, capture_output=True)
                else:
                    staging.symlink_to(outside, target_is_directory=True)
                protected = outside / "user.txt"
        touched.append(protected)
        return None, "synthetic primary parse error"

    monkeypatch.setattr(core, "_decode_chart_payload", mutate_staging)
    with pytest.raises(core.ArchiveExtractionError, match="synthetic primary parse error"):
        core.extract_chart_archive(source)

    assert touched[0].exists()
    assert (outside / "user.txt").read_bytes() == b"user bytes"
    if mutation in ("root_file", "nested_file", "replacement", "junction"):
        assert touched[0].read_bytes() == b"user bytes"
    if mutation == "type":
        assert (touched[0] / "user.txt").read_bytes() == b"user bytes"
    assert not source.with_suffix("").exists()
    assert "归属无法确认" in caplog.text


def test_empty_owned_staging_is_cleaned_on_error(tmp_path, monkeypatch):
    source = _archive(tmp_path)

    def fail_before_creating_entries(_owned, _parts):
        raise core.ArchiveExtractionError("synthetic early failure")

    monkeypatch.setattr(core, "_make_staging_directories", fail_before_creating_entries)
    with pytest.raises(core.ArchiveExtractionError, match="synthetic early failure"):
        core.extract_chart_archive(source)

    _assert_clean(tmp_path, source)


@pytest.mark.parametrize("damage", ["crc", "truncated", "truncated_data", "local_header"])
def test_corruption_fails_without_partial_output(tmp_path, damage):
    source = _archive(tmp_path, compression=zipfile.ZIP_STORED)
    payload = bytearray(source.read_bytes())
    if damage == "crc":
        offset = 30 + len("main.adofai")
        payload[offset] ^= 1
    elif damage == "truncated":
        del payload[-30:]
    elif damage == "truncated_data":
        _patch_headers(source, compressed_size=1)
        payload = bytearray(source.read_bytes())
    else:
        payload[0] = 0
    source.write_bytes(payload)

    with pytest.raises(core.ArchiveExtractionError):
        core.extract_chart_archive(source)

    _assert_clean(tmp_path, source)


@pytest.mark.parametrize("payload", [b"not JSON", b"[]", b"null", b"", b'{"settings":'])
def test_missing_or_invalid_main_fails(tmp_path, payload):
    source = _archive(tmp_path, [("main.adofai", payload)])

    with pytest.raises(core.ArchiveExtractionError):
        core.extract_chart_archive(source)

    _assert_clean(tmp_path, source)


def test_archive_without_main_fails(tmp_path):
    source = _archive(tmp_path, [("audio.ogg", b"audio")])
    with pytest.raises(core.ArchiveExtractionError, match="主谱面"):
        core.extract_chart_archive(source)
    _assert_clean(tmp_path, source)


def test_repairable_chart_format_keeps_original_bytes(tmp_path):
    payload = b'{"angleData": [0, 90,], "settings": {"song": "raw\rtitle",},}'
    source = _archive(tmp_path, [("main.adofai", payload)])

    result = core.extract_chart_archive(source)

    assert result.main_path.read_bytes() == payload


def test_source_mutation_during_extraction_is_detected(tmp_path, monkeypatch):
    source = _archive(tmp_path)
    original = core._stream_member
    changed = False

    def mutate(*args):
        nonlocal changed
        result = original(*args)
        if not changed:
            changed = True
            with source.open("ab") as handle:
                handle.write(b"changed")
        return result

    monkeypatch.setattr(core, "_stream_member", mutate)
    with pytest.raises(core.ArchiveExtractionError, match="变化"):
        core.extract_chart_archive(source)

    _assert_clean(tmp_path, source)


@pytest.mark.parametrize("when", ["before", "stream", "before_publish"])
def test_cancel_removes_staging_and_preserves_source(tmp_path, monkeypatch, when):
    source = _archive(tmp_path)
    event = threading.Event()
    if when == "before":
        event.set()
    elif when == "stream":
        original = core._stream_member

        def cancel_stream(*args):
            event.set()
            return original(*args)

        monkeypatch.setattr(core, "_stream_member", cancel_stream)
    else:
        original = core._decode_chart_payload

        def cancel_after_parse(payload):
            result = original(payload)
            event.set()
            return result

        monkeypatch.setattr(core, "_decode_chart_payload", cancel_after_parse)

    with pytest.raises(core.ArchiveExtractionCancelled):
        core.extract_chart_archive(source, cancel_event=event)

    _assert_clean(tmp_path, source)


def test_atomic_target_race_never_overwrites_new_directory(tmp_path, monkeypatch):
    source = _archive(tmp_path)
    original = core._rename_no_replace
    raced = False

    def race(staging, destination):
        nonlocal raced
        if not raced:
            raced = True
            destination.mkdir()
            (destination / "user.txt").write_bytes(b"untouched")
        return original(staging, destination)

    monkeypatch.setattr(core, "_rename_no_replace", race)
    result = core.extract_chart_archive(source)

    assert result.folder == tmp_path / "package-1"
    assert (tmp_path / "package" / "user.txt").read_bytes() == b"untouched"
    assert not list(tmp_path.glob(".adofai-extract-*"))


def test_cleanup_requires_actual_created_result_and_unchanged_tree(tmp_path):
    source = _archive(tmp_path)
    result = core.extract_chart_archive(source)

    assert not core.discard_created_extraction(dataclasses.replace(result))
    assert core.discard_created_extraction(result)
    assert not result.folder.exists() and source.is_file()
    assert not core.discard_created_extraction(result)

    result = core.extract_chart_archive(source)
    (result.folder / "user.txt").write_bytes(b"user")
    assert not core.discard_created_extraction(result)
    assert (result.folder / "user.txt").read_bytes() == b"user"


def test_cleanup_rejects_destination_outside_archive_parent(tmp_path):
    source = _archive(tmp_path)
    result = core.extract_chart_archive(source, destination=tmp_path / "other" / "package")

    assert not core.discard_created_extraction(result)
    assert result.main_path.is_file()


def test_reparse_destination_is_never_reused_or_written(tmp_path):
    source = _archive(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "main.adofai").write_bytes(_payload())
    (outside / "song.ogg").write_bytes(b"audio")
    destination = source.with_suffix("")
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(destination), str(outside)],
                       check=True, capture_output=True)
    else:
        destination.symlink_to(outside, target_is_directory=True)

    with pytest.raises(core.ArchiveExtractionError, match="符号链接|重解析"):
        core.extract_chart_archive(source, destination=destination)

    assert (outside / "main.adofai").read_bytes() == _payload()
    assert not list(tmp_path.glob(".adofai-extract-*"))

    result = core.extract_chart_archive(source)

    assert result.folder == tmp_path / "package-1"
    assert result.main_path.is_file()
    assert (outside / "main.adofai").read_bytes() == _payload()


def test_never_calls_zipfile_extractall(tmp_path, monkeypatch):
    source = _archive(tmp_path)

    def forbidden(*_args, **_kwargs):
        pytest.fail("extractall must never be used")

    monkeypatch.setattr(zipfile.ZipFile, "extractall", forbidden)
    assert core.extract_chart_archive(source).main_path.is_file()
