import dataclasses
import hashlib
import json
import os
import stat
import struct
import threading
import warnings
import zipfile
from pathlib import Path

import pytest

from adofai_publisher import archive_extract as core


def _chart():
    return json.dumps({"angleData": [0, 90], "settings": {"song": "Security"}}).encode()


@pytest.fixture
def arena(tmp_path):
    folder = tmp_path / "arena"
    folder.mkdir()
    (folder / "existing").mkdir()
    (folder / "existing" / "user.txt").write_bytes(b"keep existing user data")
    (tmp_path / "outside.txt").write_bytes(b"keep outside sentinel")
    return folder


def _archive(arena, entries=None, *, suffix=".zip", compression=zipfile.ZIP_STORED):
    source = arena / f"bundle{suffix}"
    if entries is None:
        entries = [("main.adofai", _chart()), ("asset.bin", b"audio bytes")]
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="Duplicate name:", category=UserWarning)
        with zipfile.ZipFile(source, "w", compression=compression) as package:
            for name, payload in entries:
                package.writestr(name, payload)
    return source


def _snapshot(root):
    result = {}
    for path in root.rglob("*"):
        metadata = path.lstat()
        relative = path.relative_to(root).as_posix()
        if stat.S_ISLNK(metadata.st_mode):
            result[relative] = ("link", os.readlink(path))
        elif stat.S_ISREG(metadata.st_mode):
            result[relative] = (
                "file", metadata.st_size, hashlib.sha256(path.read_bytes()).hexdigest(),
            )
        else:
            result[relative] = ("directory",)
    return result


def _source_state(source):
    return source.stat().st_size, hashlib.sha256(source.read_bytes()).hexdigest()


def _assert_source(source, before):
    assert source.is_file()
    assert _source_state(source) == before


def _assert_no_staging(arena):
    assert not list(arena.parent.rglob(".adofai-extract-*"))


def _reject(source, *, destination=None, error=core.ArchiveExtractionError, cancel_event=None):
    before = _snapshot(source.parent.parent)
    source_before = _source_state(source)
    with pytest.raises(error) as raised:
        core.extract_chart_archive(source, destination=destination, cancel_event=cancel_event)
    if error is core.ArchiveExtractionError:
        assert not isinstance(raised.value, core.ArchiveExtractionCancelled)
    _assert_source(source, source_before)
    assert _snapshot(source.parent.parent) == before
    _assert_no_staging(source.parent)
    return raised.value


def _offsets(source, member="asset.bin"):
    payload = source.read_bytes()
    with zipfile.ZipFile(source) as package:
        local = package.getinfo(member).header_offset
        central = package.start_dir
        for info in package.infolist():
            if info.filename == member:
                return local, central
            name_length, extra_length, comment_length = struct.unpack_from("<HHH", payload, central + 28)
            central += 46 + name_length + extra_length + comment_length
    raise AssertionError(member)


def _patch_fields(source, *, member="asset.bin", local=None, central=None):
    local_offset, central_offset = _offsets(source, member)
    payload = bytearray(source.read_bytes())
    for offset, format_string, value in local or ():
        struct.pack_into(format_string, payload, local_offset + offset, value)
    for offset, format_string, value in central or ():
        struct.pack_into(format_string, payload, central_offset + offset, value)
    source.write_bytes(payload)


@pytest.mark.parametrize("name", [
    "../outside.txt", "a/../../outside.txt", "a/../main.adofai",
    "/outside.txt", "\\outside.txt", "C:/outside.txt", "C:\\outside.txt", "C:outside.txt",
    "//server/share/file", "\\\\server\\share\\file", "\\\\?\\C:\\outside.txt", "\\\\.\\NUL",
    "a\\..\\outside.txt", "a/..\\outside.txt", "a\\../outside.txt",
    "a//file", "a/./file", "a/<file", "a/>file", 'a/"file', "a/|file", "a/?file", "a/*file",
    "asset.bin:payload", "main.adofai::$DATA", "directory:stream/file",
    "file.", "file ", "directory./file", "directory /file",
    "bad\x01name", "bad\x1fname", "bad\x7fname", "bad\x85name",
    "CON", "PRN.txt", "aux.adofai", "NUL.bin", "CONIN$.txt", "CONOUT$.txt", "CON .txt",
    "COM1", "com9.bin", "LPT1.bin", "lpt9.bin", "COM¹.bin", "LPT².bin", "COM³.bin",
    "__MACOSX/../outside.txt", "__MACOSX/CON.txt",
])
@pytest.mark.parametrize("malicious_first", [False, True])
def test_invalid_member_names_reject_whole_archive(arena, name, malicious_first):
    entries = [("main.adofai", _chart()), (name, b"hostile")]
    source = _archive(arena, list(reversed(entries)) if malicious_first else entries)
    _reject(source)


def test_nul_in_real_local_and_central_names_is_rejected(arena):
    source = _archive(arena, [("main.adofai", _chart()), ("assetXbin", b"audio")])
    payload = source.read_bytes()
    assert payload.count(b"assetXbin") == 2
    source.write_bytes(payload.replace(b"assetXbin", b"asset\x00bin"))
    _reject(source)


@pytest.mark.parametrize("change_local,change_central", [(True, True), (True, False), (False, True)])
def test_safe_backslashes_remain_valid_member_separators(arena, change_local, change_central):
    source = _archive(arena, [("main.adofai", _chart()), ("assets/audio.bin", b"audio")])
    local, central = _offsets(source, "assets/audio.bin")
    payload = bytearray(source.read_bytes())
    name_length = len(b"assets/audio.bin")
    for enabled, offset in [(change_local, local + 30), (change_central, central + 46)]:
        if enabled:
            payload[offset:offset + name_length] = b"assets\\audio.bin"
    source.write_bytes(payload)
    before = _source_state(source)
    result = core.extract_chart_archive(source)
    assert (result.folder / "assets" / "audio.bin").read_bytes() == b"audio"
    assert result.main_path.read_bytes() == _chart()
    _assert_source(source, before)
    _assert_no_staging(arena)


@pytest.mark.parametrize("entries", [
    [("asset.bin", b"a"), ("asset.bin", b"a")],
    [("asset.bin", b"a"), ("ASSET.BIN", b"b")],
    [("item", b"a"), ("item/child", b"b")],
    [("item/child", b"b"), ("item", b"a")],
    [("item/", b""), ("item", b"a")],
    [("Item", b"a"), ("item/child", b"b")],
    [("Folder/a", b"a"), ("folder/b", b"b")],
])
def test_duplicate_and_file_directory_conflicts_are_rejected(arena, entries):
    source = _archive(arena, [("main.adofai", _chart()), *entries])
    _reject(source)


def test_slash_and_backslash_aliases_cannot_overwrite(arena):
    source = _archive(arena, [
        ("main.adofai", _chart()), ("assets/audio.bin", b"one"), ("assetsXaudio.bin", b"two"),
    ])
    source.write_bytes(source.read_bytes().replace(b"assetsXaudio.bin", b"assets\\audio.bin"))
    _reject(source)


def test_regular_explicit_directory_and_empty_files_are_valid(arena):
    source = _archive(arena, [
        ("main.adofai", _chart()), ("assets/", b""), ("assets/audio.bin", b"audio"), ("empty", b""),
    ])
    result = core.extract_chart_archive(source)
    assert (result.folder / "assets" / "audio.bin").read_bytes() == b"audio"
    assert (result.folder / "empty").read_bytes() == b""
    _assert_no_staging(arena)


@pytest.mark.parametrize("file_type", [stat.S_IFLNK, stat.S_IFIFO, stat.S_IFSOCK, stat.S_IFCHR, stat.S_IFBLK])
def test_unix_links_and_special_files_are_rejected(arena, file_type):
    member = zipfile.ZipInfo("special")
    member.create_system = 3
    member.external_attr = (file_type | 0o644) << 16
    source = _archive(arena, [("main.adofai", _chart()), (member, b"../outside.txt")])
    _reject(source)


@pytest.mark.parametrize("attributes,name,payload", [
    (0x400, "reparse", b"target"),
    ((stat.S_IFDIR | 0o755) << 16, "directory_without_slash", b""),
    ((stat.S_IFREG | 0o644) << 16, "file_with_slash/", b""),
    (0x10, "dos_directory_without_slash", b""),
    (0x10, "directory_with_payload/", b"data"),
])
def test_conflicting_file_attributes_are_rejected(arena, attributes, name, payload):
    member = zipfile.ZipInfo(name)
    member.external_attr = attributes
    source = _archive(arena, [("main.adofai", _chart()), (member, payload)])
    _reject(source)


@pytest.mark.parametrize("flag", [1, 0x20, 0x40, 0x2000])
def test_encryption_and_patch_flags_are_rejected(arena, flag):
    source = _archive(arena)
    _patch_fields(source, local=[(6, "<H", flag)], central=[(8, "<H", flag)])
    _reject(source)


@pytest.mark.parametrize("method", [12, 14, 99])
def test_unknown_or_unsupported_compression_is_rejected(arena, method):
    source = _archive(arena)
    _patch_fields(source, local=[(8, "<H", method)], central=[(10, "<H", method)])
    _reject(source)


@pytest.mark.parametrize("field,local_offset,central_offset,format_string", [
    ("flags", 6, 8, "<H"), ("method", 8, 10, "<H"),
    ("crc", 14, 16, "<I"), ("compressed_size", 18, 20, "<I"), ("file_size", 22, 24, "<I"),
])
@pytest.mark.parametrize("location", ["local", "central"])
def test_local_central_metadata_mismatch_is_rejected(
    arena, field, local_offset, central_offset, format_string, location,
):
    source = _archive(arena)
    local, central = _offsets(source)
    original = struct.unpack_from(format_string, source.read_bytes(), (local + local_offset) if location == "local" else (central + central_offset))[0]
    arguments = {location: [((local_offset if location == "local" else central_offset), format_string, original ^ 1)]}
    _patch_fields(source, **arguments)
    _reject(source)


@pytest.mark.parametrize("location", ["local", "central"])
def test_local_central_filename_mismatch_is_rejected(arena, location):
    source = _archive(arena)
    local, central = _offsets(source)
    payload = bytearray(source.read_bytes())
    payload[(local + 30) if location == "local" else (central + 46)] ^= 1
    source.write_bytes(payload)
    _reject(source)


@pytest.mark.parametrize("damage", ["resource_crc", "deflate", "eocd", "central_signature", "central_size", "central_offset", "local_signature", "truncated_body"])
def test_real_damaged_archives_never_leave_partial_outputs(arena, damage):
    source = _archive(arena, compression=zipfile.ZIP_DEFLATED if damage == "deflate" else zipfile.ZIP_STORED)
    local, central = _offsets(source)
    payload = bytearray(source.read_bytes())
    name_length, extra_length = struct.unpack_from("<HH", payload, local + 26)
    start = local + 30 + name_length + extra_length
    end_record = payload.rindex(b"PK\x05\x06")
    if damage in ("resource_crc", "deflate"):
        payload[start] ^= 0xFF
    elif damage == "eocd":
        del payload[-22:]
    elif damage == "central_signature":
        payload[central] = 0
    elif damage == "central_size":
        struct.pack_into("<I", payload, end_record + 12, len(payload) + 100)
    elif damage == "central_offset":
        struct.pack_into("<I", payload, end_record + 16, len(payload) + 100)
    elif damage == "local_signature":
        payload[local] = 0
    else:
        struct.pack_into("<I", payload, local + 18, len(payload))
        struct.pack_into("<I", payload, central + 20, len(payload))
    source.write_bytes(payload)
    _reject(source)


@pytest.mark.parametrize("suffix", [".zip", ".adozip", ".ard"])
def test_pk_header_with_bad_directory_still_routes_to_safe_failure(arena, suffix):
    source = arena / f"broken{suffix}"
    source.write_bytes(b"PK\x03\x04not a complete ZIP")
    assert core.is_archive_candidate(source)
    _reject(source)


@pytest.mark.parametrize("compression", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED])
@pytest.mark.parametrize("declared_size", [0, 1, 0x7FFFFFFF])
def test_real_forged_sizes_are_rejected(arena, compression, declared_size):
    source = _archive(arena, compression=compression)
    _patch_fields(source, local=[(22, "<I", declared_size)], central=[(24, "<I", declared_size)])
    _reject(source)


@pytest.mark.parametrize("setting", [
    "MAX_ARCHIVE_MEMBERS", "MAX_FILE_BYTES", "MAX_TOTAL_BYTES", "MAX_MAIN_BYTES",
    "MAX_CENTRAL_DIRECTORY_BYTES", "MAX_ARCHIVE_BYTES",
])
@pytest.mark.parametrize("over_limit", [False, True])
def test_real_small_limit_and_limit_plus_one(arena, monkeypatch, setting, over_limit):
    chart = _chart()
    resource = b"x" * (len(chart) + 9)
    entries = [("main.adofai", chart), ("asset.bin", resource), ("empty/", b"")]
    source = _archive(arena, entries)
    payload = source.read_bytes()
    end_record = payload.rindex(b"PK\x05\x06")
    thresholds = {
        "MAX_ARCHIVE_MEMBERS": len(entries),
        "MAX_FILE_BYTES": len(resource),
        "MAX_TOTAL_BYTES": len(chart) + len(resource),
        "MAX_MAIN_BYTES": len(chart),
        "MAX_CENTRAL_DIRECTORY_BYTES": struct.unpack_from("<I", payload, end_record + 12)[0],
        "MAX_ARCHIVE_BYTES": len(payload),
    }
    monkeypatch.setattr(core, setting, thresholds[setting] - int(over_limit))
    if over_limit:
        _reject(source)
    else:
        before = _source_state(source)
        result = core.extract_chart_archive(source)
        assert result.main_path.read_bytes() == chart
        assert (result.folder / "asset.bin").read_bytes() == resource
        _assert_source(source, before)
        _assert_no_staging(arena)


@pytest.mark.parametrize("setting", ["MAX_FILE_BYTES", "MAX_TOTAL_BYTES", "MAX_COMPRESSION_RATIO", "MAX_ARCHIVE_MEMBERS"])
def test_stream_rechecks_limits_after_preflight(arena, monkeypatch, setting):
    source = _archive(arena)
    original = core._read_members

    def lower_limit(package, cancel_event):
        members = original(package, cancel_event)
        monkeypatch.setattr(core, setting, 0)
        return members

    monkeypatch.setattr(core, "_read_members", lower_limit)
    _reject(source)


def test_real_deflate_bomb_is_rejected_with_small_ratio_limit(arena, monkeypatch):
    source = _archive(arena, [("main.adofai", _chart()), ("bomb.bin", b"0" * 32768)], compression=zipfile.ZIP_DEFLATED)
    monkeypatch.setattr(core, "MAX_COMPRESSION_RATIO", 10)
    _reject(source)


@pytest.mark.parametrize("over_limit", [False, True])
def test_stored_ratio_boundary_and_empty_file(arena, monkeypatch, over_limit):
    source = _archive(arena, [("main.adofai", _chart()), ("empty", b"")])
    monkeypatch.setattr(core, "MAX_COMPRESSION_RATIO", 1 - int(over_limit))
    if over_limit:
        _reject(source)
        return
    result = core.extract_chart_archive(source)
    assert (result.folder / "empty").read_bytes() == b""
    assert result.main_path.read_bytes() == _chart()


@pytest.mark.parametrize("over_limit", [False, True])
def test_utf16_path_limit_counts_surrogate_pairs(arena, monkeypatch, over_limit):
    path = arena / ("a" * 5 + "😀")
    length = len(str(path).encode("utf-16-le")) // 2
    monkeypatch.setattr(core, "MAX_PATH_CHARS", length - int(over_limit))
    if over_limit:
        with pytest.raises(core.ArchiveExtractionError):
            core._check_path_length(path)
    else:
        core._check_path_length(path)


def test_overlong_member_component_is_rejected_before_writing(arena):
    source = _archive(arena, [("main.adofai", _chart()), ("a" * 256, b"x")])
    _reject(source)


@pytest.mark.parametrize("phase", ["before", "initial_hash", "manifest", "stream_start", "stream_end", "parse", "final_hash", "reuse"])
def test_cancellation_propagates_and_preserves_all_existing_data(arena, monkeypatch, phase):
    source = _archive(arena)
    event = threading.Event()
    if phase == "reuse":
        core.extract_chart_archive(source)
        original = core._tree_matches

        def cancel_reuse(*arguments):
            event.set()
            return original(*arguments)

        monkeypatch.setattr(core, "_tree_matches", cancel_reuse)
    elif phase == "before":
        event.set()
    elif phase in ("initial_hash", "final_hash"):
        original = core._digest_handle
        calls = 0

        def cancel_hash(*arguments):
            nonlocal calls
            calls += 1
            value = original(*arguments)
            if calls == (1 if phase == "initial_hash" else 2):
                event.set()
            return value

        monkeypatch.setattr(core, "_digest_handle", cancel_hash)
    elif phase == "manifest":
        original = core._read_members

        def cancel_manifest(*arguments):
            value = original(*arguments)
            event.set()
            return value

        monkeypatch.setattr(core, "_read_members", cancel_manifest)
    elif phase in ("stream_start", "stream_end"):
        original = core._stream_member

        def cancel_stream(*arguments):
            if phase == "stream_start":
                event.set()
            value = original(*arguments)
            event.set()
            return value

        monkeypatch.setattr(core, "_stream_member", cancel_stream)
    else:
        original = core._decode_chart_payload

        def cancel_parse(payload):
            value = original(payload)
            event.set()
            return value

        monkeypatch.setattr(core, "_decode_chart_payload", cancel_parse)
    _reject(source, error=core.ArchiveExtractionCancelled, cancel_event=event)


@pytest.mark.parametrize("phase", ["resource_write", "publish"])
def test_io_failure_never_publishes_partial_tree(arena, monkeypatch, phase):
    source = _archive(arena)
    if phase == "resource_write":
        original = core._stream_member

        def fail_resource(package, handle, member, writer, budget, cancel_event):
            value = original(package, handle, member, writer, budget, cancel_event)
            if member.info.filename == "asset.bin":
                raise OSError("synthetic resource write failure")
            return value

        monkeypatch.setattr(core, "_stream_member", fail_resource)
    else:
        def fail_publish(*_arguments):
            raise OSError("synthetic publish failure")

        monkeypatch.setattr(core, "_rename_no_replace", fail_publish)
    _reject(source)


@pytest.mark.parametrize("explicit", [False, True])
def test_destination_race_cannot_replace_user_directory(arena, monkeypatch, explicit):
    source = _archive(arena)
    before = _source_state(source)
    target = source.with_suffix("")
    original = core._rename_no_replace
    raced = False

    def race(staging, destination):
        nonlocal raced
        if not raced:
            raced = True
            destination.mkdir()
            (destination / "user.txt").write_bytes(b"racing user data")
        return original(staging, destination)

    monkeypatch.setattr(core, "_rename_no_replace", race)
    if explicit:
        with pytest.raises(core.ArchiveDestinationConflict):
            core.extract_chart_archive(source, destination=target)
    else:
        result = core.extract_chart_archive(source)
        assert result.folder == arena / "bundle-1"
        assert result.main_path.read_bytes() == _chart()
    assert list(target.iterdir()) == [target / "user.txt"]
    assert (target / "user.txt").read_bytes() == b"racing user data"
    _assert_source(source, before)
    _assert_no_staging(arena)


def test_source_metadata_changes_are_detected_without_rewriting_source(arena, monkeypatch):
    source = _archive(arena)
    original = core._stream_member
    changed = False

    def mutate(*arguments):
        nonlocal changed
        value = original(*arguments)
        if not changed:
            changed = True
            metadata = source.stat()
            os.utime(source, ns=(metadata.st_atime_ns, metadata.st_mtime_ns + 1000000000))
        return value

    monkeypatch.setattr(core, "_stream_member", mutate)
    _reject(source)


def test_source_replacement_between_stat_and_open_preserves_both_packages(arena, monkeypatch):
    source = _archive(arena)
    original_bytes = source.read_bytes()
    replacement = arena / "replacement.zip"
    with zipfile.ZipFile(replacement, "w") as package:
        package.writestr("main.adofai", b'{"angleData":[180]}')
    replacement_bytes = replacement.read_bytes()
    retired = arena / "retired-original.zip"
    original_open = Path.open
    replaced = False

    def replace_before_open(path, *arguments, **keywords):
        nonlocal replaced
        if path == source and arguments and arguments[0] == "rb" and not replaced:
            replaced = True
            source.rename(retired)
            replacement.rename(source)
        return original_open(path, *arguments, **keywords)

    monkeypatch.setattr(Path, "open", replace_before_open)
    with pytest.raises(core.ArchiveExtractionError):
        core.extract_chart_archive(source)
    assert replaced
    assert source.read_bytes() == replacement_bytes
    assert retired.read_bytes() == original_bytes
    assert not source.with_suffix("").exists()
    _assert_no_staging(arena)


def test_real_chunk_cancellation_stops_after_partial_write(arena, monkeypatch):
    source = _archive(arena)
    event = threading.Event()
    original_open = Path.open
    written = []
    monkeypatch.setattr(core, "COPY_CHUNK_BYTES", 4)

    class CancelOnWrite:
        def __init__(self, handle):
            self.handle = handle

        def __enter__(self):
            self.handle.__enter__()
            return self

        def __exit__(self, *arguments):
            return self.handle.__exit__(*arguments)

        def __getattr__(self, name):
            return getattr(self.handle, name)

        def write(self, payload):
            count = self.handle.write(payload)
            written.append(count)
            event.set()
            return count

    def cancel_writer(path, *arguments, **keywords):
        handle = original_open(path, *arguments, **keywords)
        if arguments and arguments[0] == "xb" and path.suffix == ".adofai":
            return CancelOnWrite(handle)
        return handle

    monkeypatch.setattr(Path, "open", cancel_writer)
    _reject(source, error=core.ArchiveExtractionCancelled, cancel_event=event)
    assert written == [4]


@pytest.mark.parametrize("location", ["source", "ancestor", "destination"])
def test_reparse_path_is_rejected_before_extraction(arena, monkeypatch, location):
    source = _archive(arena)
    destination = arena / "destination"
    destination.mkdir()
    selected = {"source": source, "ancestor": arena, "destination": destination}[location]
    identity = selected.stat().st_ino
    original = core._is_reparse
    monkeypatch.setattr(core, "_is_reparse", lambda metadata: metadata.st_ino == identity or original(metadata))
    _reject(source, destination=destination)


def test_ignored_metadata_still_requires_valid_resource_crc(arena):
    source = _archive(arena, [("main.adofai", _chart()), ("__MACOSX/junk", b"metadata")])
    local, _central = _offsets(source, "__MACOSX/junk")
    payload = bytearray(source.read_bytes())
    name_length, extra_length = struct.unpack_from("<HH", payload, local + 26)
    payload[local + 30 + name_length + extra_length] ^= 1
    source.write_bytes(payload)
    _reject(source)


@pytest.mark.parametrize("payload", [
    b"", b"not JSON", b"[]", b"null", b'"text"', b'{"settings":', b"\xff\xfeinvalid",
])
def test_unrecoverable_main_payload_never_publishes(arena, payload):
    source = _archive(arena, [("main.adofai", payload), ("asset.bin", b"audio")])
    _reject(source)


@pytest.mark.parametrize("entries", [[], [("song.ogg", b"audio")], [("main.adofai/", b"")], [("__MACOSX/._main.adofai", _chart())]])
def test_no_real_main_chart_is_rejected(arena, entries):
    source = _archive(arena, entries)
    _reject(source)


@pytest.mark.parametrize("payload", [
    b'\xef\xbb\xbf{"angleData":[0,90]}',
    b'{"angleData":[0,90,],"settings":{"song":"tail",},}',
    b'{"angleData":[0,,90],"settings":{"song":"duplicate"}}',
    b'{"angleData":[0,90],"settings":{"song":"bare\rcontrol"}}',
])
def test_repairable_json_is_accepted_without_modifying_bytes(arena, payload):
    source = _archive(arena, [("main.adofai", payload)])
    before = _source_state(source)
    result = core.extract_chart_archive(source)
    assert result.main_path.read_bytes() == payload
    _assert_source(source, before)


def test_real_zip_ard_is_extracted_but_plain_json_ard_is_not_candidate(arena):
    source = _archive(arena, suffix=".ard")
    before = _source_state(source)
    assert core.is_chart_archive(source)
    assert core.is_archive_candidate(source)
    result = core.extract_chart_archive(source)
    assert result.main_path.suffix == ".adofai"
    _assert_source(source, before)
    plain = arena / "plain.ard"
    plain.write_bytes(_chart())
    assert not core.is_chart_archive(plain)
    assert not core.is_archive_candidate(plain)
    _reject(plain)


@pytest.mark.parametrize("change", ["content_same_size", "extra_file", "extra_empty_directory", "missing_file"])
def test_reuse_requires_full_content_and_tree_equality(arena, change):
    source = _archive(arena)
    before = _source_state(source)
    first = core.extract_chart_archive(source)
    reused = core.extract_chart_archive(source)
    assert reused.folder == first.folder
    assert reused.reused and not reused.created
    if change == "content_same_size":
        asset = first.folder / "asset.bin"
        asset.write_bytes(b"X" * asset.stat().st_size)
    elif change == "extra_file":
        (first.folder / "user.txt").write_bytes(b"user data")
    elif change == "extra_empty_directory":
        (first.folder / "user directory").mkdir()
    else:
        (first.folder / "asset.bin").unlink()
    target_before = _snapshot(first.folder)
    result = core.extract_chart_archive(source)
    assert result.created and not result.reused
    assert result.folder == arena / "bundle-1"
    assert _snapshot(first.folder) == target_before
    assert (result.folder / "asset.bin").read_bytes() == b"audio bytes"
    _assert_source(source, before)
    _assert_no_staging(arena)


@pytest.mark.parametrize("change", ["forged", "reused", "changed_file", "added_file", "missing_file", "replaced_directory", "reparse", "outside_parent", "wrong_name"])
def test_discard_refuses_unowned_reused_or_changed_output(arena, monkeypatch, change):
    source = _archive(arena)
    destination = None
    if change == "outside_parent":
        destination = arena.parent / "outside-owned" / "bundle"
    elif change == "wrong_name":
        destination = arena / "user-name"
    result = core.extract_chart_archive(source, destination=destination)
    candidate = result
    if change == "forged":
        candidate = dataclasses.replace(result)
    elif change == "reused":
        candidate = core.extract_chart_archive(source)
    elif change == "changed_file":
        asset = result.folder / "asset.bin"
        asset.write_bytes(b"X" * asset.stat().st_size)
    elif change == "added_file":
        (result.folder / "user.txt").write_bytes(b"user data")
    elif change == "missing_file":
        (result.folder / "asset.bin").unlink()
    elif change == "replaced_directory":
        result.folder.rename(arena / "retained-original")
        result.folder.mkdir()
        (result.folder / "user.txt").write_bytes(b"new user directory")
    elif change == "reparse":
        identity = result.folder.stat().st_ino
        original = core._is_reparse
        monkeypatch.setattr(core, "_is_reparse", lambda metadata: metadata.st_ino == identity or original(metadata))
    before = _snapshot(arena.parent)
    assert not core.discard_created_extraction(candidate)
    assert _snapshot(arena.parent) == before
    _assert_no_staging(arena)


def test_discard_owned_unchanged_output_is_idempotent(arena):
    source = _archive(arena)
    before = _source_state(source)
    result = core.extract_chart_archive(source)
    assert core.discard_created_extraction(result)
    assert not result.folder.exists()
    assert not core.discard_created_extraction(result)
    _assert_source(source, before)


def test_reuse_rechecks_files_changed_after_their_content_hash(arena, monkeypatch):
    source = _archive(arena)
    first = core.extract_chart_archive(source)
    original = core._digest_handle
    checked = []
    changed = []

    def mutate_previously_checked_file(handle, cancel_event):
        value = original(handle, cancel_event)
        path = Path(handle.name)
        if path.parent == first.folder:
            if checked and not changed:
                previous = checked[0]
                payload = previous.read_bytes()
                previous.write_bytes(bytes([payload[0] ^ 1]) + payload[1:])
                changed.append(previous)
            checked.append(path)
        return value

    monkeypatch.setattr(core, "_digest_handle", mutate_previously_checked_file)
    result = core.extract_chart_archive(source)
    assert changed
    assert not result.reused
    assert result.created and result.folder == arena / "bundle-1"
    assert result.main_path.read_bytes() == _chart()
    _assert_no_staging(arena)


def test_discard_preserves_file_changed_after_its_content_hash(arena, monkeypatch):
    source = _archive(arena)
    result = core.extract_chart_archive(source)
    original = core._digest_handle
    checked = []
    changed = []

    def mutate_previously_checked_file(handle, cancel_event):
        value = original(handle, cancel_event)
        path = Path(handle.name)
        if path.parent == result.folder:
            if checked and not changed:
                previous = checked[0]
                payload = previous.read_bytes()
                replacement = bytes([payload[0] ^ 1]) + payload[1:]
                previous.write_bytes(replacement)
                changed.append((previous, replacement))
            checked.append(path)
        return value

    monkeypatch.setattr(core, "_digest_handle", mutate_previously_checked_file)
    assert not core.discard_created_extraction(result)
    assert changed
    assert changed[0][0].read_bytes() == changed[0][1]
    assert result.folder.is_dir()


def test_failure_cleanup_preserves_staging_with_new_unowned_content(arena, monkeypatch):
    source = _archive(arena)
    before = _source_state(source)
    original = core._stream_member
    inserted = []

    def insert_user_file_then_fail(package, handle, member, writer, budget, cancel_event):
        value = original(package, handle, member, writer, budget, cancel_event)
        if writer is not None:
            unexpected = Path(writer.name).parent / "new-user-file.txt"
            unexpected.write_bytes(b"unowned concurrent data")
            inserted.append(unexpected)
            raise core.ArchiveExtractionError("synthetic extraction failure after concurrent insert")
        return value

    monkeypatch.setattr(core, "_stream_member", insert_user_file_then_fail)
    with pytest.raises(core.ArchiveExtractionError):
        core.extract_chart_archive(source)
    assert inserted
    assert inserted[0].is_file()
    assert inserted[0].read_bytes() == b"unowned concurrent data"
    assert not source.with_suffix("").exists()
    _assert_source(source, before)
