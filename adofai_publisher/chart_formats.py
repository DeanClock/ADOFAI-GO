"""将系统 libarchive 读出的普通文件流交给现有的 ZIP 安全核心。"""
from __future__ import annotations

import ctypes as c
import os
import stat
import tempfile
import zipfile
from contextlib import contextmanager
from functools import lru_cache


def package_suffix(head: bytes) -> str:
    if head.startswith(b"7z\xbc\xaf\x27\x1c"):
        return ".7z"
    if head.startswith((b"Rar!\x1a\x07\x00", b"Rar!\x1a\x07\x01\x00")):
        return ".rar"
    return ""


@lru_cache(maxsize=1)
def _reader_api():
    if os.name == "nt":
        # 只加载系统目录中的 DLL，绝不从工作目录或谱面目录搜索。
        lib = c.CDLL("archiveint.dll", winmode=0x800)
    else:
        from ctypes.util import find_library
        name = find_library("archive")
        if not name:
            raise OSError("libarchive")
        lib = c.CDLL(name)
    ptr = c.c_void_p
    for name, result, *args in (
        ("read_new", ptr),
        ("read_free", c.c_int, ptr),
        ("read_support_format_7zip", c.c_int, ptr),
        ("read_support_format_rar", c.c_int, ptr),
        ("read_support_format_rar5", c.c_int, ptr),
        ("read_open_fd", c.c_int, ptr, c.c_int, c.c_size_t),
        ("read_next_header", c.c_int, ptr, c.POINTER(ptr)),
        ("read_data", c.c_ssize_t, ptr, ptr, c.c_size_t),
        ("entry_pathname_w", c.c_wchar_p, ptr),
        ("entry_filetype", c.c_int, ptr),
        ("entry_size", c.c_int64, ptr),
        ("entry_hardlink", ptr, ptr),
        ("entry_symlink", ptr, ptr),
        ("entry_is_encrypted", c.c_int, ptr),
    ):
        fn = getattr(lib, "archive_" + name)
        fn.restype = result
        fn.argtypes = args
    return lib


def _convert(source, output, cancel_event):
    from . import archive_extract as core

    error = core.ArchiveExtractionError
    invalid = "7z / RAR 解压失败，请检查压缩包是否损坏、加密、分卷或使用了不支持的压缩方式。"
    try:
        lib = _reader_api()
    except (OSError, AttributeError) as exc:
        raise error("系统缺少 7z / RAR 解压支持，请手动解压原包后导入谱面文件夹。") from exc
    reader = lib.archive_read_new()
    if not reader:
        raise error(invalid)
    try:
        size = os.fstat(source.fileno()).st_size
        limit = min(core.MAX_TOTAL_BYTES, size * core.MAX_COMPRESSION_RATIO)
        # Python 缓冲区的逻辑位置不一定等于系统文件描述符的位置。
        source.seek(0, os.SEEK_END)
        source.seek(0)
        if (lib.archive_read_support_format_7zip(reader)
                or lib.archive_read_support_format_rar(reader)
                or lib.archive_read_support_format_rar5(reader)
                or lib.archive_read_open_fd(reader, source.fileno(), 65536)):
            raise error(invalid)
        entry = c.c_void_p()
        buffer = c.create_string_buffer(65536)
        total = 0
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
            for index in range(core.MAX_ARCHIVE_MEMBERS + 1):
                core._check_cancelled(cancel_event)
                status = lib.archive_read_next_header(reader, c.byref(entry))
                if status == 1:  # ARCHIVE_EOF
                    return
                if status != 0 or not entry.value:
                    raise error(invalid)
                if index >= core.MAX_ARCHIVE_MEMBERS:
                    raise error("压缩包文件数量超过安全限制")
                kind = lib.archive_entry_filetype(entry)
                if (kind not in (stat.S_IFDIR, stat.S_IFREG)
                        or lib.archive_entry_hardlink(entry) or lib.archive_entry_symlink(entry)):
                    raise error("压缩包包含链接或特殊文件")
                if lib.archive_entry_is_encrypted(entry):
                    raise error("暂不支持加密的 7z / RAR 压缩包")
                directory = kind == stat.S_IFDIR
                parts = core._validate_parts(lib.archive_entry_pathname_w(entry) or "", directory)
                name = "/".join(parts) + ("/" if directory else "")
                length = lib.archive_entry_size(entry)
                if length < 0 or (directory and length):
                    raise error(invalid)
                if length > core.MAX_FILE_BYTES or total + length > limit:
                    raise error("压缩包解压大小或压缩比超过安全限制")
                total += length
                with archive.open(name, "w") as writer:
                    remaining = length
                    while True:
                        core._check_cancelled(cancel_event)
                        count = lib.archive_read_data(reader, buffer, len(buffer))
                        if count < 0 or count > remaining:
                            raise error(invalid)
                        if not count:
                            if remaining:
                                raise error(invalid)
                            break
                        writer.write(buffer.raw[:count])
                        remaining -= count
    finally:
        lib.archive_read_free(reader)
        source.seek(0)


@contextmanager
def package_stream(source, cancel_event):
    head = source.read(8)
    source.seek(0)
    if not package_suffix(head):
        yield source
        return
    # 不让原生解码器创建任何成员路径。临时包仅在本次读取期间存在。
    with tempfile.TemporaryFile() as output:
        _convert(source, output, cancel_event)
        output.seek(0)
        yield output
