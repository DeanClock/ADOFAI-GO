"""将系统 libarchive 读出的普通文件流交给现有的 ZIP 安全核心。"""
from __future__ import annotations

import ctypes as c
import os
import shutil
import stat
import tempfile
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path


_INVALID_NATIVE = "7z / RAR 解压失败，请检查压缩包是否损坏、加密、分卷或使用了不支持的压缩方式。"


@dataclass(frozen=True)
class _PackageSpace:
    temporary: int
    destination: int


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


@contextmanager
def _native_reader(source):
    from . import archive_extract as core

    error = core.ArchiveExtractionError
    try:
        lib = _reader_api()
    except (OSError, AttributeError) as exc:
        raise error("系统缺少 7z / RAR 解压支持，请手动解压原包后导入谱面文件夹。") from exc
    reader = lib.archive_read_new()
    if not reader:
        raise error(_INVALID_NATIVE)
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
            raise error(_INVALID_NATIVE)
    except BaseException:
        lib.archive_read_free(reader)
        source.seek(0)
        raise
    try:
        yield lib, reader, limit
    finally:
        lib.archive_read_free(reader)
        source.seek(0)


def _next_entry(lib, reader, entry, index, total, limit, core, cancel_event):
    core._check_cancelled(cancel_event)
    status = lib.archive_read_next_header(reader, c.byref(entry))
    if status == 1:  # ARCHIVE_EOF
        return None
    if status != 0 or not entry.value:
        raise core.ArchiveExtractionError(_INVALID_NATIVE)
    if index >= core.MAX_ARCHIVE_MEMBERS:
        raise core.ArchiveExtractionError("压缩包文件数量超过安全限制")
    kind = lib.archive_entry_filetype(entry)
    if (kind not in (stat.S_IFDIR, stat.S_IFREG)
            or lib.archive_entry_hardlink(entry) or lib.archive_entry_symlink(entry)):
        raise core.ArchiveExtractionError("压缩包包含链接或特殊文件")
    if lib.archive_entry_is_encrypted(entry):
        raise core.ArchiveExtractionError("暂不支持加密的 7z / RAR 压缩包")
    directory = kind == stat.S_IFDIR
    parts = core._validate_parts(lib.archive_entry_pathname_w(entry) or "", directory)
    name = "/".join(parts) + ("/" if directory else "")
    length = lib.archive_entry_size(entry)
    if length < 0 or (directory and length):
        raise core.ArchiveExtractionError(_INVALID_NATIVE)
    if length > core.MAX_FILE_BYTES or total + length > limit:
        raise core.ArchiveExtractionError("压缩包解压大小或压缩比超过安全限制")
    return directory, parts, name, length, total + length


def ignored_member(parts: tuple[str, ...]) -> bool:
    return any(part.casefold() == "__macosx" for part in parts) or parts[-1].casefold() in {
        ".ds_store", "thumbs.db",
    }


def _package_space(source, cancel_event) -> _PackageSpace:
    from . import archive_extract as core

    temporary = 22
    destination = 0
    total = 0
    with _native_reader(source) as (lib, reader, limit):
        entry = c.c_void_p()
        for index in range(core.MAX_ARCHIVE_MEMBERS + 1):
            found = _next_entry(
                lib, reader, entry, index, total, limit, core, cancel_event,
            )
            if found is None:
                break
            directory, parts, name, length, total = found
            try:
                name_bytes = len(name.encode("utf-8"))
            except UnicodeEncodeError as exc:
                raise core.ArchiveExtractionError("压缩包路径编码无效") from exc
            temporary += length + 76 + 2 * name_bytes
            if not directory and not ignored_member(parts):
                destination += length
    return _PackageSpace(temporary, destination)


def _convert(source, output, cancel_event):
    from . import archive_extract as core

    with _native_reader(source) as (lib, reader, limit):
        entry = c.c_void_p()
        buffer = c.create_string_buffer(65536)
        total = 0
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
            for index in range(core.MAX_ARCHIVE_MEMBERS + 1):
                found = _next_entry(
                    lib, reader, entry, index, total, limit, core, cancel_event,
                )
                if found is None:
                    return
                directory, _parts, name, length, total = found
                if directory:
                    # 目录头已校验且大小为零。RAR5 对目录读数据可能报错，
                    # 保留目录条目，让下一次 read_next_header 推进到下一项。
                    archive.writestr(name, b"")
                    continue
                with archive.open(name, "w") as writer:
                    remaining = length
                    while True:
                        core._check_cancelled(cancel_event)
                        count = lib.archive_read_data(reader, buffer, len(buffer))
                        if count < 0 or count > remaining:
                            raise core.ArchiveExtractionError(_INVALID_NATIVE)
                        if not count:
                            if remaining:
                                raise core.ArchiveExtractionError(_INVALID_NATIVE)
                            break
                        writer.write(buffer.raw[:count])
                        remaining -= count


def _existing_directory(path: Path) -> Path:
    candidate = Path(os.path.abspath(path))
    while True:
        try:
            metadata = candidate.stat()
        except FileNotFoundError:
            parent = candidate.parent
            if parent == candidate:
                raise
            candidate = parent
            continue
        if stat.S_ISDIR(metadata.st_mode):
            return candidate
        parent = candidate.parent
        if parent == candidate:
            raise NotADirectoryError(str(candidate))
        candidate = parent


def _same_volume(first: Path, second: Path) -> bool:
    return os.stat(first).st_dev == os.stat(second).st_dev


def _mib(required: int) -> int:
    return (required + 1024**2 - 1) // 1024**2


def _check_space(
    temporary: int,
    destination: int,
    target_parent: Path | None,
    cancel_event,
) -> Path:
    from . import archive_extract as core

    core._check_cancelled(cancel_event)
    temporary_root = Path(tempfile.gettempdir())
    temporary_free = shutil.disk_usage(temporary_root).free
    core._check_cancelled(cancel_event)
    if target_parent is not None:
        target_root = _existing_directory(target_parent)
        target_free = shutil.disk_usage(target_root).free
        core._check_cancelled(cancel_event)
        if _same_volume(temporary_root, target_root):
            required = temporary + destination
            if min(temporary_free, target_free) < required:
                raise core.ArchiveExtractionError(
                    f"解压空间不足，至少需要 {_mib(required)} MiB。请释放空间后重试。"
                )
        else:
            if temporary_free < temporary:
                raise core.ArchiveExtractionError(
                    f"临时目录空间不足，至少需要 {_mib(temporary)} MiB。"
                    "请释放临时盘空间后重试。"
                )
            if target_free < destination:
                raise core.ArchiveExtractionError(
                    f"解压空间不足，至少需要 {_mib(destination)} MiB。请释放空间后重试。"
                )
    elif temporary_free < temporary:
        raise core.ArchiveExtractionError(
            f"临时目录空间不足，至少需要 {_mib(temporary)} MiB。"
            "请释放临时盘空间后重试。"
        )
    core._check_cancelled(cancel_event)
    return temporary_root


@contextmanager
def package_stream(source, cancel_event, *, target_parent=None):
    head = source.read(8)
    source.seek(0)
    if not package_suffix(head):
        yield source
        return
    space = _package_space(source, cancel_event)
    temporary_root = _check_space(
        space.temporary, space.destination, target_parent, cancel_event,
    )
    # 不让原生解码器创建任何成员路径。临时包仅在本次读取期间存在。
    with tempfile.TemporaryFile(dir=temporary_root) as output:
        _convert(source, output, cancel_event)
        from . import archive_extract as core

        core._check_cancelled(cancel_event)
        output.seek(0)
        yield output
