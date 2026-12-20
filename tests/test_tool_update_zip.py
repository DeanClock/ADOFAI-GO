from __future__ import annotations

import hashlib
import io
import stat
import threading
import warnings
import zipfile

import pytest

from adofai_publisher import tool_update_zip
from adofai_publisher.self_update import SelfUpdateCancelled, SelfUpdateError


EXE = b"MZ-synthetic-update-exe\x00\x01\x02" * 64
SHA = hashlib.sha256(EXE).hexdigest()


def _entries(exe=EXE, sidecar=None, *, portable=b""):
    sidecar = (
        f"{hashlib.sha256(exe).hexdigest()}  ADOFAI GO.exe\n".encode("ascii")
        if sidecar is None else sidecar
    )
    return {
        "ADOFAI GO.exe": exe,
        "ADOFAI GO.exe.sha256": sidecar,
        "portable.txt": portable,
        "更新说明.txt": b"synthetic notes",
        "LICENSE": b"synthetic license",
        "THIRD_PARTY_NOTICES.md": b"synthetic notices",
        "licenses/third-party/NOTICE.txt": b"synthetic third-party notice",
    }


def _zip(entries, *, method=zipfile.ZIP_DEFLATED, overrides=None, duplicates=()):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=method) as archive:
        for name, data in entries.items():
            compress = (overrides or {}).get(name, method)
            archive.writestr(name, data, compress_type=compress)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            for name, data in duplicates:
                archive.writestr(name, data)
    return buffer.getvalue()


def _run(payload, output=None, **kwargs):
    output = io.BytesIO() if output is None else output
    result = tool_update_zip.extract_verified_exe(
        io.BytesIO(payload),
        output,
        expected_sha256=kwargs.pop("expected_sha256", hashlib.sha256(payload).hexdigest()),
        expected_size=kwargs.pop("expected_size", len(payload)),
        **kwargs,
    )
    return result, output


def test_extracts_only_root_exe_from_clean_distribution():
    payload = _zip(_entries())
    source = io.BytesIO(payload)
    output = io.BytesIO()
    result = tool_update_zip.extract_verified_exe(
        source,
        output,
        expected_sha256=hashlib.sha256(payload).hexdigest().upper(),
        expected_size=len(payload),
    )
    assert result == {
        "size": len(EXE),
        "sha256": SHA,
        "checksum_verified": True,
        "checksum_expected": SHA,
    }
    assert output.getvalue() == EXE
    assert source.closed is False


def test_minimal_package_without_optional_docs_is_accepted():
    entries = {
        "ADOFAI GO.exe": EXE,
        "ADOFAI GO.exe.sha256": f"{SHA} *ADOFAI GO.exe\r\n".encode("ascii"),
    }
    result, output = _run(_zip(entries))
    assert result["checksum_verified"] is True
    assert output.getvalue() == EXE


@pytest.mark.parametrize(
    "sidecar, message",
    [
        (f"{SHA}  other.exe\n".encode(), "格式或文件名"),
        (f"{SHA}\n".encode(), "格式或文件名"),
        (f"{SHA}  ADOFAI GO.exe\nextra\n".encode(), "格式或文件名"),
        (("0" * 64 + "  ADOFAI GO.exe\n").encode(), "不一致"),
    ],
)
def test_sidecar_must_be_bound_to_root_exe_and_actual_digest(sidecar, message):
    output = io.BytesIO()
    with pytest.raises(SelfUpdateError, match=message):
        _run(_zip(_entries(sidecar=sidecar)), output)
    assert output.getvalue() == b""


def test_zip_length_and_sha256_are_checked_before_zip_members(monkeypatch):
    payload = _zip(_entries())

    def forbidden(*args, **kwargs):
        pytest.fail("ZIP 成员不应在整包校验前被解析")

    monkeypatch.setattr(tool_update_zip.zipfile, "ZipFile", forbidden)
    with pytest.raises(SelfUpdateError, match="大小不符"):
        tool_update_zip.extract_verified_exe(
            io.BytesIO(payload), io.BytesIO(),
            expected_size=len(payload) + 1,
            expected_sha256=hashlib.sha256(payload).hexdigest(),
        )
    with pytest.raises(SelfUpdateError, match="SHA256 校验失败"):
        tool_update_zip.extract_verified_exe(
            io.BytesIO(payload), io.BytesIO(),
            expected_size=len(payload),
            expected_sha256="0" * 64,
        )


@pytest.mark.parametrize(
    "extra, message",
    [
        ({"update.exe": b"MZ"}, "不允许"),
        ({"../escape.txt": b"x"}, "不安全|校验失败"),
        ({"licenses/../escape.txt": b"x"}, "不安全|校验失败"),
        ({"licenses/tool.exe": b"MZ"}, "危险成员"),
        ({"outside/license.txt": b"x"}, "不允许"),
    ],
)
def test_rejects_unexpected_and_dangerous_members(extra, message):
    entries = _entries()
    entries.update(extra)
    with pytest.raises(SelfUpdateError, match=message):
        _run(_zip(entries))


def test_rejects_raw_backslash_member_name_in_zip_headers():
    payload = bytearray(_zip(_entries()))
    name = b"licenses/third-party/NOTICE.txt"
    search_from = 0
    while True:
        central = payload.index(b"PK\x01\x02", search_from)
        name_length = int.from_bytes(payload[central + 28:central + 30], "little")
        central_name = central + 46
        if bytes(payload[central_name:central_name + name_length]) == name:
            break
        search_from = central + 1
    local = int.from_bytes(payload[central + 42:central + 46], "little")
    assert payload[local:local + 4] == b"PK\x03\x04"
    name_length = int.from_bytes(payload[local + 26:local + 28], "little")
    local_name = local + 30
    for start in (local_name, central_name):
        slash = payload.index(b"/", start, start + name_length)
        payload[slash] = ord("\\")
    with pytest.raises(SelfUpdateError, match="反斜线|校验失败"):
        _run(bytes(payload))


def test_rejects_nonempty_portable_marker_without_writing_it():
    output = io.BytesIO()
    with pytest.raises(SelfUpdateError, match="便携标记"):
        _run(_zip(_entries(portable=b"x")), output)
    assert output.getvalue() == b""


@pytest.mark.parametrize("missing", ["ADOFAI GO.exe", "ADOFAI GO.exe.sha256"])
def test_rejects_missing_required_root_members(missing):
    entries = _entries()
    del entries[missing]
    with pytest.raises(SelfUpdateError, match="缺少根成员"):
        _run(_zip(entries))


def test_rejects_duplicate_and_windows_case_collision():
    base = _entries()
    with pytest.raises(SelfUpdateError, match="重名|校验失败"):
        _run(_zip(base, duplicates=[("LICENSE", b"duplicate")]))
    collided = dict(base)
    collided["licenses/Notice.txt"] = b"one"
    collided["licenses/notice.txt"] = b"two"
    with pytest.raises(SelfUpdateError, match="重名|校验失败"):
        _run(_zip(collided))


def test_rejects_symlink_member():
    entries = _entries()
    del entries["licenses/third-party/NOTICE.txt"]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
        link = zipfile.ZipInfo("licenses/link.txt")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(link, b"../../outside")
    with pytest.raises(SelfUpdateError, match="符号链接|特殊文件|校验失败"):
        _run(buffer.getvalue())


def test_rejects_unsupported_compression_and_encrypted_flag():
    entries = _entries()
    with pytest.raises(SelfUpdateError, match="压缩方法|校验失败"):
        _run(_zip(entries, overrides={"LICENSE": zipfile.ZIP_BZIP2}))
    payload = bytearray(_zip(entries, method=zipfile.ZIP_STORED))
    local = payload.index(b"PK\x03\x04")
    payload[local + 6] |= 1
    central = payload.index(b"PK\x01\x02")
    payload[central + 8] |= 1
    with pytest.raises(SelfUpdateError, match="加密|校验失败"):
        _run(bytes(payload))


def test_rejects_corrupt_member_data_and_rolls_back_output():
    payload = bytearray(_zip(_entries(), method=zipfile.ZIP_STORED))
    marker = EXE[:32]
    offset = payload.index(marker)
    payload[offset] ^= 0x20
    output = io.BytesIO()
    with pytest.raises(SelfUpdateError, match="CRC|校验失败"):
        _run(bytes(payload), output)
    assert output.getvalue() == b""


def test_rejects_truncated_and_invalid_zip_after_outer_verification():
    valid = _zip(_entries())
    for payload in (valid[: len(valid) // 2], b"not a zip"):
        with pytest.raises(SelfUpdateError):
            _run(payload)


def test_rejects_oversized_or_high_ratio_member(monkeypatch):
    monkeypatch.setattr(tool_update_zip._archive, "MAX_COMPRESSION_RATIO", 5)
    entries = _entries()
    entries["licenses/bomb.txt"] = b"0" * 100_000
    with pytest.raises(SelfUpdateError, match="压缩比|校验失败"):
        _run(_zip(entries))
    monkeypatch.setattr(tool_update_zip._archive, "MAX_FILE_BYTES", 32)
    with pytest.raises(SelfUpdateError, match="单文件大小|校验失败"):
        _run(_zip(_entries()))


def test_rejects_nonempty_output_and_preserves_it():
    output = io.BytesIO(b"existing")
    output.seek(0)
    with pytest.raises(SelfUpdateError, match="输出流必须为空"):
        _run(_zip(_entries()), output)
    assert output.getvalue() == b"existing"


def test_cancellation_before_hash_during_hash_and_during_write():
    payload = _zip(_entries())

    event = threading.Event()
    event.set()
    with pytest.raises(SelfUpdateCancelled):
        _run(payload, cancel_event=event)

    event = threading.Event()

    class CancelRead(io.BytesIO):
        def read(self, size=-1):
            data = super().read(size)
            if data:
                event.set()
            return data

    output = io.BytesIO()
    with pytest.raises(SelfUpdateCancelled):
        tool_update_zip.extract_verified_exe(
            CancelRead(payload), output,
            expected_sha256=hashlib.sha256(payload).hexdigest(),
            expected_size=len(payload),
            cancel_event=event,
        )
    assert output.getvalue() == b""

    event = threading.Event()

    class CancelWrite(io.BytesIO):
        def write(self, data):
            event.set()
            return super().write(data)

    output = CancelWrite()
    with pytest.raises(SelfUpdateCancelled):
        tool_update_zip.extract_verified_exe(
            io.BytesIO(payload), output,
            expected_sha256=hashlib.sha256(payload).hexdigest(),
            expected_size=len(payload),
            cancel_event=event,
        )
    assert output.getvalue() == b""


def test_rejects_invalid_expected_values_and_unseekable_source():
    payload = _zip(_entries())
    with pytest.raises(SelfUpdateError, match="摘要格式"):
        tool_update_zip.extract_verified_exe(
            io.BytesIO(payload), io.BytesIO(), expected_sha256="bad", expected_size=len(payload)
        )
    with pytest.raises(SelfUpdateError, match="期望大小"):
        tool_update_zip.extract_verified_exe(
            io.BytesIO(payload), io.BytesIO(),
            expected_sha256=hashlib.sha256(payload).hexdigest(),
            expected_size=True,
        )
    with pytest.raises(SelfUpdateError, match="期望大小"):
        tool_update_zip.extract_verified_exe(
            io.BytesIO(payload), io.BytesIO(),
            expected_sha256=hashlib.sha256(payload).hexdigest(),
            expected_size=512 * 1024 * 1024 + 1,
        )

    class Unseekable(io.BytesIO):
        def seek(self, *args):
            raise io.UnsupportedOperation("not seekable")

    with pytest.raises(SelfUpdateError, match="校验失败"):
        tool_update_zip.extract_verified_exe(
            Unseekable(payload), io.BytesIO(),
            expected_sha256=hashlib.sha256(payload).hexdigest(),
            expected_size=len(payload),
        )
