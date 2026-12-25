from __future__ import annotations

import ctypes
import io
from contextlib import contextmanager
import errno
import hashlib
import logging
import os
import re
import shutil
import stat
import struct
import sys
import tempfile
import threading
import weakref
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path

from .chart_formats import ignored_member, package_stream, package_suffix

ARCHIVE_SUFFIXES = (".zip", ".adozip", ".7z", ".rar")



MAX_ARCHIVE_MEMBERS = 10_000
MAX_FILE_BYTES = 256 * 1024 * 1024
MAX_TOTAL_BYTES = 2 * 1024**3
MAX_COMPRESSION_RATIO = 1000
MAX_MAIN_BYTES = 20 * 1024 * 1024
MAX_VARIANT_BYTES = 64 * 1024**2
MAX_CENTRAL_DIRECTORY_BYTES = 16 * 1024 * 1024
MAX_ARCHIVE_BYTES = MAX_TOTAL_BYTES + MAX_CENTRAL_DIRECTORY_BYTES + 1024 * 1024
MAX_PATH_CHARS = 240
COPY_CHUNK_BYTES = 128 * 1024
_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
    *(f"COM{number}" for number in "123456789¹²³"),
    *(f"LPT{number}" for number in "123456789¹²³"),
}
_owned_lock = threading.Lock()
_owned_extractions: dict[int, tuple] = {}
_logger = logging.getLogger(__name__)


class ArchiveExtractionError(Exception):
    pass


class ArchiveExtractionCancelled(ArchiveExtractionError):
    pass


class ArchiveDestinationConflict(ArchiveExtractionError):
    pass


@dataclass(frozen=True)
class ArchiveExtractionResult:
    archive: Path
    folder: Path
    main_path: Path
    member: str
    created: bool
    reused: bool


@dataclass(frozen=True)
class _Member:
    info: zipfile.ZipInfo
    parts: tuple[str, ...]
    directory: bool
    ignored: bool


@dataclass
class _StagingOwnership:
    path: Path
    parent: Path
    initial_identity: tuple[int, ...]
    expected_identity: tuple[int, ...]
    entries: dict[str, tuple[str, int, int]]


def _check_cancelled(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise ArchiveExtractionCancelled("解压已取消")


def is_package_file(path: str | Path) -> bool:
    try:
        with open(path, "rb") as source:
            return bool(package_suffix(source.read(8))) or zipfile.is_zipfile(source)
    except OSError:
        return False


def is_chart_archive(path: str | Path) -> bool:
    return Path(path).suffix.lower() in ARCHIVE_SUFFIXES or is_package_file(path)


def is_archive_candidate(path: str | Path) -> bool:
    target = Path(path)
    if target.suffix.lower() in ARCHIVE_SUFFIXES:
        return True
    try:
        with target.open("rb") as handle:
            head = handle.read(8)
            if head.startswith(b"PK") or package_suffix(head):
                return True
        return zipfile.is_zipfile(target)
    except OSError:
        return False


def _fingerprint(file_stat: os.stat_result) -> tuple[int, ...]:
    return (
        file_stat.st_dev, file_stat.st_ino, file_stat.st_size,
        file_stat.st_mtime_ns, file_stat.st_ctime_ns,
    )


def _is_reparse(file_stat: os.stat_result) -> bool:
    return bool(getattr(file_stat, "st_file_attributes", 0) & 0x400)


def _check_ancestors(path: Path) -> None:
    for candidate in (*reversed(path.parents), path):
        try:
            file_stat = candidate.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(file_stat.st_mode) or _is_reparse(file_stat):
            raise ArchiveExtractionError("解压路径不能包含符号链接或重解析点")


def _check_path_length(path: Path) -> None:
    if len(str(path).encode("utf-16-le")) // 2 > MAX_PATH_CHARS:
        raise ArchiveExtractionError("解压路径过长")


def _validate_parts(name: str, directory: bool) -> tuple[str, ...]:
    name = name.replace("\\", "/")
    if not name or name.startswith("/"):
        raise ArchiveExtractionError("压缩包包含不安全的路径")
    raw = name[:-1] if directory and name.endswith("/") else name
    if len(raw) > 1024 or raw.count("/") >= 64:
        raise ArchiveExtractionError("压缩包路径长度或层数超过安全限制")
    parts = tuple(raw.split("/"))
    for part in parts:
        if (
            not part or part in (".", "..") or part.endswith((".", " "))
            or any(ord(character) < 32 or 127 <= ord(character) <= 159 for character in part)
            or any(character in '<>:"\\|?*' for character in part)
            or part.split(".", 1)[0].rstrip(" ").upper() in _RESERVED_NAMES
        ):
            raise ArchiveExtractionError("压缩包包含不安全的 Windows 路径")
        try:
            component_length = len(part.encode("utf-16-le")) // 2
        except UnicodeError as exc:
            raise ArchiveExtractionError("压缩包路径编码无效") from exc
        if component_length > 255:
            raise ArchiveExtractionError("压缩包文件名过长")
    return parts


def _read_members(archive: zipfile.ZipFile, cancel_event, *, total_limit=None) -> list[_Member]:
    limit = MAX_TOTAL_BYTES if total_limit is None else min(total_limit, MAX_TOTAL_BYTES)
    infos = archive.infolist()
    if len(infos) > MAX_ARCHIVE_MEMBERS:
        raise ArchiveExtractionError("压缩包文件数量超过安全限制")
    members = []
    explicit_names = set()
    nodes: dict[tuple[str, ...], tuple[tuple[str, ...], bool]] = {}
    total_size = 0
    total_compressed = 0
    for info in infos:
        _check_cancelled(cancel_event)
        original_name = info.orig_filename
        if "\x00" in original_name or original_name.replace("\\", "/") != info.filename.replace("\\", "/"):
            raise ArchiveExtractionError("压缩包路径包含 NUL 字符")
        directory = info.is_dir()
        parts = _validate_parts(original_name, directory)
        if info.external_attr & 0x10 and not directory:
            raise ArchiveExtractionError("压缩包 DOS 目录属性与成员名称不符")
        file_type = stat.S_IFMT(info.external_attr >> 16)
        if file_type not in (0, stat.S_IFDIR if directory else stat.S_IFREG):
            raise ArchiveExtractionError("压缩包包含符号链接或特殊文件")
        if info.external_attr & 0x400:
            raise ArchiveExtractionError("压缩包包含重解析文件")
        if info.flag_bits & (1 | 0x20 | 0x40 | 0x2000):
            raise ArchiveExtractionError("不支持加密或补丁压缩包")
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise ArchiveExtractionError("不支持此压缩方法")
        if info.file_size < 0 or info.compress_size < 0:
            raise ArchiveExtractionError("压缩包大小信息无效")
        if directory and info.file_size:
            raise ArchiveExtractionError("压缩包目录条目包含文件内容")
        if info.file_size > MAX_FILE_BYTES:
            raise ArchiveExtractionError("压缩包单文件大小超过安全限制")
        if info.file_size > max(info.compress_size, 1) * MAX_COMPRESSION_RATIO:
            raise ArchiveExtractionError("压缩包压缩比超过安全限制")
        total_size += info.file_size
        total_compressed += info.compress_size
        if total_size > limit:
            raise ArchiveExtractionError("压缩包总大小超过安全限制")
        key = tuple(part.casefold() for part in parts)
        if key in explicit_names:
            raise ArchiveExtractionError("压缩包包含重名成员")
        explicit_names.add(key)
        for depth in range(1, len(parts) + 1):
            node_key = key[:depth]
            node_parts = parts[:depth]
            node_directory = directory or depth < len(parts)
            previous = nodes.get(node_key)
            if previous is not None and previous != (node_parts, node_directory):
                raise ArchiveExtractionError("压缩包包含文件与目录冲突")
            if previous is None and len(nodes) >= 20_000:
                raise ArchiveExtractionError("压缩包目录节点超过安全限制")
            nodes[node_key] = (node_parts, node_directory)
        ignored = ignored_member(parts)
        members.append(_Member(info, parts, directory, ignored))
    if total_size > max(total_compressed, 1) * MAX_COMPRESSION_RATIO:
        raise ArchiveExtractionError("压缩包总压缩比超过安全限制")
    return members


def _digest_handle(handle, cancel_event) -> str:
    handle.seek(0)
    digest = hashlib.sha256()
    while True:
        _check_cancelled(cancel_event)
        chunk = handle.read(COPY_CHUNK_BYTES)
        if not chunk:
            return digest.hexdigest()
        digest.update(chunk)


def _stream_member(archive, handle, member, writer, budget, cancel_event, *, total_limit=None) -> tuple[int, str]:
    info = member.info
    if info.header_offset < 0 or info.header_offset >= archive.start_dir:
        raise ArchiveExtractionError("压缩包本地文件头位置无效")
    handle.seek(info.header_offset)
    header = handle.read(30)
    if len(header) != 30 or header[:4] != b"PK\x03\x04":
        raise ArchiveExtractionError("压缩包本地文件头损坏")
    fields = struct.unpack("<4s5H3I2H", header)
    if fields[2] != info.flag_bits or fields[3] != info.compress_type:
        raise ArchiveExtractionError("压缩包本地文件头与目录信息不符")
    name_length, extra_length = fields[-2:]
    local_name = handle.read(name_length)
    local_extra = handle.read(extra_length)
    if len(local_name) != name_length or len(local_extra) != extra_length:
        raise ArchiveExtractionError("压缩包本地文件头被截断")
    try:
        decoded_name = local_name.decode("utf-8" if info.flag_bits & 0x800 else "cp437")
    except UnicodeError as exc:
        raise ArchiveExtractionError("压缩包本地文件名编码无效") from exc
    if "\x00" in decoded_name or decoded_name.replace("\\", "/") != "/".join(member.parts) + (
        "/" if member.directory else ""
    ):
        raise ArchiveExtractionError("压缩包本地文件名与目录信息不符")
    local_compressed, local_size = fields[7:9]
    zip64 = 0xFFFFFFFF in (local_compressed, local_size)
    if zip64:
        offset = 0
        zip64_data = None
        while offset + 4 <= len(local_extra):
            kind, size = struct.unpack_from("<HH", local_extra, offset)
            offset += 4
            if offset + size > len(local_extra):
                raise ArchiveExtractionError("压缩包 ZIP64 扩展被截断")
            if kind == 1:
                zip64_data = local_extra[offset:offset + size]
                break
            offset += size
        if zip64_data is None:
            raise ArchiveExtractionError("压缩包缺少 ZIP64 大小信息")
        offset = 0
        for field_name in ("size", "compressed"):
            value = local_size if field_name == "size" else local_compressed
            if value == 0xFFFFFFFF:
                if offset + 8 > len(zip64_data):
                    raise ArchiveExtractionError("压缩包 ZIP64 大小信息被截断")
                value = struct.unpack_from("<Q", zip64_data, offset)[0]
                offset += 8
                if field_name == "size":
                    local_size = value
                else:
                    local_compressed = value
    placeholders = (0,) if info.flag_bits & 8 else ()
    if (
        fields[6] not in (info.CRC, *placeholders)
        or local_compressed not in (info.compress_size, *placeholders)
        or local_size not in (info.file_size, *placeholders)
    ):
        raise ArchiveExtractionError("压缩包本地大小或 CRC 信息不符")
    data_start = info.header_offset + 30 + name_length + extra_length
    end_offset = info._end_offset if info._end_offset is not None else archive.start_dir
    if data_start + info.compress_size > end_offset:
        raise ArchiveExtractionError("压缩包成员重叠或被截断")
    handle.seek(data_start)
    remaining = info.compress_size
    decompressor = zlib.decompressobj(-15) if info.compress_type == zipfile.ZIP_DEFLATED else None
    file_size = 0
    checksum = 0
    digest = hashlib.sha256()

    limit = MAX_TOTAL_BYTES if total_limit is None else min(total_limit, MAX_TOTAL_BYTES)

    def consume(chunk):
        nonlocal file_size, checksum
        _check_cancelled(cancel_event)
        file_size += len(chunk)
        budget[0] += len(chunk)
        if file_size > MAX_FILE_BYTES or budget[0] > limit:
            raise ArchiveExtractionError("解压内容大小超过安全限制")
        if file_size > info.file_size:
            raise ArchiveExtractionError("压缩包实际大小与声明不符")
        if file_size > max(info.compress_size, 1) * MAX_COMPRESSION_RATIO:
            raise ArchiveExtractionError("解压内容压缩比超过安全限制")
        checksum = zlib.crc32(chunk, checksum)
        digest.update(chunk)
        if writer is not None:
            writer.write(chunk)

    while remaining:
        _check_cancelled(cancel_event)
        compressed = handle.read(min(COPY_CHUNK_BYTES, remaining))
        if not compressed:
            raise ArchiveExtractionError("压缩包内容被截断")
        remaining -= len(compressed)
        if decompressor is None:
            consume(compressed)
            continue
        pending = compressed
        while pending:
            _check_cancelled(cancel_event)
            consume(decompressor.decompress(pending, COPY_CHUNK_BYTES))
            pending = decompressor.unconsumed_tail
            if decompressor.unused_data:
                raise ArchiveExtractionError("压缩数据尾部包含异常内容")
    if decompressor is not None:
        if not decompressor.eof:
            raise ArchiveExtractionError("压缩数据被截断")
    if file_size != info.file_size or checksum != info.CRC:
        raise ArchiveExtractionError("压缩包大小或 CRC 校验失败")
    if info.flag_bits & 8:
        descriptor_start = data_start + info.compress_size
        handle.seek(descriptor_start)
        descriptor = handle.read(4)
        if descriptor == b"PK\x07\x08":
            descriptor_start += 4
            descriptor = handle.read(4)
        size_bytes = 16 if zip64 else 8
        sizes = handle.read(size_bytes)
        if len(descriptor) != 4 or len(sizes) != size_bytes or descriptor_start + 4 + size_bytes > end_offset:
            raise ArchiveExtractionError("压缩包数据描述符被截断")
        descriptor_crc = struct.unpack("<I", descriptor)[0]
        descriptor_compressed, descriptor_size = struct.unpack("<QQ" if zip64 else "<II", sizes)
        if (descriptor_crc, descriptor_compressed, descriptor_size) != (info.CRC, info.compress_size, info.file_size):
            raise ArchiveExtractionError("压缩包数据描述符与目录信息不符")
    return file_size, digest.hexdigest()


def _tree_matches(folder: Path, manifest: dict, cancel_event) -> bool:
    try:
        _check_ancestors(folder)
        root_stat = folder.lstat()
        if not stat.S_ISDIR(root_stat.st_mode):
            return False

        def snapshot():
            found = {}
            pending = [folder]
            while pending:
                _check_cancelled(cancel_event)
                current = pending.pop()
                with os.scandir(current) as children:
                    for child in children:
                        _check_cancelled(cancel_event)
                        child_path = Path(child.path)
                        child_stat = child_path.lstat()
                        if stat.S_ISLNK(child_stat.st_mode) or _is_reparse(child_stat):
                            return None
                        relative = child_path.relative_to(folder).as_posix()
                        expected = manifest.get(relative)
                        if expected is None:
                            return None
                        if stat.S_ISDIR(child_stat.st_mode):
                            if expected != ("directory",):
                                return None
                            pending.append(child_path)
                        elif stat.S_ISREG(child_stat.st_mode):
                            if expected[0] != "file" or child_stat.st_size != expected[1]:
                                return None
                        else:
                            return None
                        found[relative] = _fingerprint(child_stat)
            if set(found) != set(manifest) or _fingerprint(folder.lstat()) != _fingerprint(root_stat):
                return None
            return found

        initial = snapshot()
        if initial is None:
            return False
        files = sorted(relative for relative, expected in manifest.items() if expected[0] == "file")
        for _pass in range(2):
            for relative in files:
                _check_cancelled(cancel_event)
                path = folder.joinpath(*relative.split("/"))
                if _fingerprint(path.lstat()) != initial[relative]:
                    return False
                with path.open("rb") as handle:
                    if _fingerprint(os.fstat(handle.fileno())) != initial[relative]:
                        return False
                    digest = _digest_handle(handle, cancel_event)
                    _check_cancelled(cancel_event)
                    if _fingerprint(os.fstat(handle.fileno())) != initial[relative]:
                        return False
                if _fingerprint(path.lstat()) != initial[relative] or digest != manifest[relative][2]:
                    return False
            if snapshot() != initial:
                return False
        return True
    except (OSError, ArchiveExtractionError) as exc:
        if isinstance(exc, ArchiveExtractionCancelled):
            raise
        return False


def _check_staging_identity(owned: _StagingOwnership) -> None:
    _check_ancestors(owned.parent)
    current = owned.path.lstat()
    if (
        owned.path.parent != owned.parent
        or stat.S_ISLNK(current.st_mode) or _is_reparse(current)
        or not stat.S_ISDIR(current.st_mode)
        or _fingerprint(current) != owned.expected_identity
    ):
        raise ArchiveExtractionError("解压临时目录身份发生变化")


def _remember_staging_entry(
    owned: _StagingOwnership, path: Path, kind: str, handle_stat: os.stat_result | None = None,
) -> None:
    current = path.lstat()
    if handle_stat is not None and _fingerprint(current) != _fingerprint(handle_stat):
        raise ArchiveExtractionError("解压临时文件身份发生变化")
    if stat.S_ISLNK(current.st_mode) or _is_reparse(current):
        raise ArchiveExtractionError("解压临时目录条目变为链接")
    expected_type = stat.S_IFDIR if kind == "directory" else stat.S_IFREG
    if stat.S_IFMT(current.st_mode) != expected_type:
        raise ArchiveExtractionError("解压临时目录条目类型发生变化")
    owned.entries[path.relative_to(owned.path).as_posix()] = (kind, current.st_dev, current.st_ino)
    root_stat = owned.path.lstat()
    if (root_stat.st_dev, root_stat.st_ino) != owned.initial_identity[:2]:
        raise ArchiveExtractionError("解压临时目录身份发生变化")
    owned.expected_identity = _fingerprint(root_stat)


def _make_staging_directories(owned: _StagingOwnership, parts: tuple[str, ...]) -> None:
    _check_staging_identity(owned)
    for depth in range(1, len(parts) + 1):
        relative = "/".join(parts[:depth])
        directory = owned.path.joinpath(*parts[:depth])
        expected = owned.entries.get(relative)
        if expected is None:
            directory.mkdir()
            _remember_staging_entry(owned, directory, "directory")
        else:
            current = directory.lstat()
            if (
                expected != ("directory", current.st_dev, current.st_ino)
                or not stat.S_ISDIR(current.st_mode) or _is_reparse(current)
            ):
                raise ArchiveExtractionError("解压临时目录条目身份发生变化")


def _cleanup_staging(owned: _StagingOwnership) -> None:
    try:
        if not os.path.lexists(owned.path):
            return
        _check_staging_identity(owned)
        pending = [owned.path]
        while pending:
            current = pending.pop()
            with os.scandir(current) as children:
                for child in children:
                    child_path = Path(child.path)
                    child_stat = child_path.lstat()
                    relative = child_path.relative_to(owned.path).as_posix()
                    expected = owned.entries.get(relative)
                    if (
                        expected is None or stat.S_ISLNK(child_stat.st_mode) or _is_reparse(child_stat)
                        or expected[1:] != (child_stat.st_dev, child_stat.st_ino)
                        or (expected[0] == "directory") != stat.S_ISDIR(child_stat.st_mode)
                        or not (stat.S_ISDIR(child_stat.st_mode) or stat.S_ISREG(child_stat.st_mode))
                    ):
                        raise ArchiveExtractionError("解压临时目录包含非本次创建的条目")
                    if stat.S_ISDIR(child_stat.st_mode):
                        pending.append(child_path)
        _check_staging_identity(owned)
        shutil.rmtree(owned.path)
    except (OSError, ArchiveExtractionError):
        _logger.warning("解压临时目录清理失败或归属无法确认，已保留：%s", owned.path, exc_info=True)


def _rename_no_replace(source: Path, destination: Path) -> None:
    if os.name == "nt":
        os.rename(source, destination)
        return
    library = ctypes.CDLL(None, use_errno=True)
    if sys.platform.startswith("linux") and hasattr(library, "renameat2"):
        rename = library.renameat2
        rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        result = rename(-100, os.fsencode(source), -100, os.fsencode(destination), 1)
    elif sys.platform == "darwin" and hasattr(library, "renamex_np"):
        rename = library.renamex_np
        rename.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        result = rename(os.fsencode(source), os.fsencode(destination), 4)
    else:
        raise ArchiveExtractionError("当前系统不支持安全的无覆盖目录落位")
    if result:
        error = ctypes.get_errno()
        if error in (errno.EEXIST, errno.ENOTEMPTY):
            raise FileExistsError(error, os.strerror(error), str(destination))
        raise OSError(error, os.strerror(error), str(destination))


def _record_created(result: ArchiveExtractionResult, manifest: dict) -> None:
    identity = _fingerprint(result.folder.lstat())
    result_id = id(result)

    def release(_reference):
        with _owned_lock:
            _owned_extractions.pop(result_id, None)

    with _owned_lock:
        _owned_extractions[result_id] = (weakref.ref(result, release), identity, manifest)


def discard_created_extraction(result: ArchiveExtractionResult) -> bool:
    if not result.created or result.reused:
        return False
    with _owned_lock:
        owned = _owned_extractions.get(id(result))
    if owned is None or owned[0]() is not result:
        return False
    archive = result.archive
    folder = result.folder
    if folder.parent != archive.parent or not re.fullmatch(
        re.escape(archive.stem) + r"(?:-[1-9][0-9]*)?", folder.name,
    ):
        return False
    try:
        _check_ancestors(folder)
        if _fingerprint(folder.lstat()) != owned[1] or not _tree_matches(folder, owned[2], None):
            return False
        shutil.rmtree(folder)
    except (OSError, ArchiveExtractionError):
        return False
    with _owned_lock:
        _owned_extractions.pop(id(result), None)
    return True


def _decode_chart_payload(payload):
    from .ard_parser import _decode_chart_payload as decode
    return decode(payload)


def check_directory(handle, end_record):
    """ZipFile 会一次性加载中央目录，先检查实际条目数和目录边界。"""
    if not end_record:
        raise ArchiveExtractionError("压缩包目录损坏或被截断")
    size = end_record[zipfile._ECD_SIZE]
    count = end_record[zipfile._ECD_ENTRIES_TOTAL]
    if size > MAX_CENTRAL_DIRECTORY_BYTES or count > MAX_ARCHIVE_MEMBERS:
        raise ArchiveExtractionError("压缩包目录规模超过安全限制")
    end = end_record[zipfile._ECD_LOCATION]
    if end_record[zipfile._ECD_SIGNATURE] == zipfile.stringEndArchive64:
        end -= zipfile.sizeEndCentDir64 + zipfile.sizeEndCentDir64Locator
    if end < size:
        raise ArchiveExtractionError("压缩包目录位置无效")
    handle.seek(end - size)
    for _ in range(count):
        header = handle.read(46)
        if len(header) != 46 or header[:4] != zipfile.stringCentralDir:
            raise ArchiveExtractionError("压缩包目录损坏")
        name, extra, comment = struct.unpack_from("<HHH", header, 28)
        if name > 4096 or handle.seek(name + extra + comment, 1) > end:
            raise ArchiveExtractionError("压缩包目录条目超过安全限制")
    if handle.tell() != end:
        raise ArchiveExtractionError("压缩包目录数量不符")


@contextmanager
def _checked_zip(handle, cancel_event, *, target_parent=None):
    with package_stream(handle, cancel_event, target_parent=target_parent) as stream:
        check_directory(stream, zipfile._EndRecData(stream))
        with zipfile.ZipFile(stream) as archive:
            yield archive


@contextmanager
def open_chart_package(path, cancel_event=None):
    """扫描和副本比对只使用经过预检的同一个文件句柄。"""
    try:
        with Path(path).open("rb") as handle:
            if os.fstat(handle.fileno()).st_size > MAX_ARCHIVE_BYTES:
                raise ArchiveExtractionError("压缩包文件大小超过安全限制")
            with _checked_zip(handle, cancel_event) as archive:
                members = _read_members(archive, cancel_event)
                yield archive, {m.info.filename: m for m in members}
    except (ValueError, zlib.error, struct.error, NotImplementedError) as exc:
        raise ArchiveExtractionError("谱面包格式异常") from exc


def read_chart_member(archive, member, budget=None, *, cancel_event=None):
    if member.info.file_size > MAX_MAIN_BYTES:
        raise ArchiveExtractionError("谱面大小超过解析安全限制")
    if budget is None:
        budget = [0]
    if budget[0] + member.info.file_size > MAX_VARIANT_BYTES:
        raise ArchiveExtractionError("变体总量超过解析安全限制")
    with io.BytesIO() as output:
        _stream_member(archive, archive.fp, member, output, budget, cancel_event,
                       total_limit=MAX_VARIANT_BYTES)
        return output.getvalue()


def read_chart_file(path, budget=None):
    with Path(path).open("rb") as stream:
        size = os.fstat(stream.fileno()).st_size
        if size > MAX_MAIN_BYTES:
            raise ArchiveExtractionError("谱面大小超过解析安全限制")
        if budget is not None and size + budget[0] > MAX_VARIANT_BYTES:
            raise ArchiveExtractionError("变体总量超过解析安全限制")
        payload = stream.read(size + 1)
        if len(payload) != size:
            raise ArchiveExtractionError("谱面文件在读取期间已变化")
        if budget is not None:
            budget[0] += len(payload)
        return payload


def extract_chart_archive(
    archive: str | Path,
    *,
    destination: str | Path | None = None,
    cancel_event: threading.Event | None = None,
) -> ArchiveExtractionResult:
    _check_cancelled(cancel_event)
    from .ard_parser import find_chart_member

    source = Path(os.path.abspath(archive))
    requested = Path(os.path.abspath(destination)) if destination is not None else source.with_suffix("")
    staging = None
    staging_ownership = None
    try:
        _check_ancestors(source)
        _check_ancestors(requested if destination is not None else requested.parent)
        _check_path_length(requested)
        _validate_parts(requested.name, False)
        before = source.lstat()
        if not stat.S_ISREG(before.st_mode):
            raise ArchiveExtractionError("压缩包不是普通文件")
        if before.st_size > MAX_ARCHIVE_BYTES:
            raise ArchiveExtractionError("压缩包文件大小超过安全限制")
        with source.open("rb") as handle:
            fingerprint = _fingerprint(before)
            if _fingerprint(os.fstat(handle.fileno())) != fingerprint:
                raise ArchiveExtractionError("压缩包在读取前已变化")
            archive_digest = _digest_handle(handle, cancel_event)
            handle.seek(0)
            with _checked_zip(handle, cancel_event, target_parent=requested.parent) as opened:
                members = _read_members(opened, cancel_event)
                kept = [member for member in members if not member.ignored]
                files = [member for member in kept if not member.directory]
                if not find_chart_member(["/".join(member.parts) for member in files]):
                    raise ArchiveExtractionError("压缩包里没有找到 .adofai 主谱面")
                if any(m.info.file_size > MAX_MAIN_BYTES for m in files
                       if m.parts[-1].lower().endswith(".adofai")):
                    raise ArchiveExtractionError("谱面大小超过解析安全限制")
                wrapper = files[0].parts[0] if files else ""
                flatten = bool(wrapper) and all(
                    member.parts[0] == wrapper and (member.directory or len(member.parts) > 1)
                    for member in kept
                )
                requested.parent.mkdir(parents=True, exist_ok=True)
                _check_ancestors(requested.parent)
                required = sum(member.info.file_size for member in files)
                if shutil.disk_usage(requested.parent).free < required:
                    raise ArchiveExtractionError(
                        f"解压空间不足，至少需要 {(required + 1024**2 - 1) // 1024**2} MiB。请释放空间后重试。"
                    )
                staging = Path(tempfile.mkdtemp(prefix=".adofai-extract-", dir=requested.parent))
                staging_identity = _fingerprint(staging.lstat())
                staging_ownership = _StagingOwnership(
                    staging, requested.parent, staging_identity, staging_identity, {},
                )
                manifest = {}
                names = []
                budget = [0]
                files_written = 0
                for member in members:
                    _check_cancelled(cancel_event)
                    parts = member.parts[1:] if flatten else member.parts
                    target = staging.joinpath(*parts)
                    if not member.ignored and parts:
                        _check_path_length(target)
                        _check_path_length(requested.joinpath(*parts))
                        for depth in range(1, len(parts)):
                            manifest["/".join(parts[:depth])] = ("directory",)
                        _make_staging_directories(staging_ownership, parts[:-1])
                    if member.directory:
                        if not member.ignored and parts:
                            _make_staging_directories(staging_ownership, parts)
                            manifest["/".join(parts)] = ("directory",)
                        _stream_member(opened, opened.fp, member, None, budget, cancel_event)
                        continue
                    files_written += 1
                    if files_written > MAX_ARCHIVE_MEMBERS:
                        raise ArchiveExtractionError("解压文件数量超过安全限制")
                    if member.ignored:
                        _stream_member(opened, opened.fp, member, None, budget, cancel_event)
                        continue
                    with target.open("xb") as writer:
                        _remember_staging_entry(staging_ownership, target, "file", os.fstat(writer.fileno()))
                        size, digest = _stream_member(opened, opened.fp, member, writer, budget, cancel_event)
                    relative = "/".join(parts)
                    manifest[relative] = ("file", size, digest)
                    names.append(relative)
                main_member = find_chart_member(names)
                main = staging.joinpath(*main_member.split("/"))
                if main.stat().st_size > MAX_MAIN_BYTES:
                    raise ArchiveExtractionError("主谱面大小超过解析安全限制")
                _check_cancelled(cancel_event)
                data, error = _decode_chart_payload(read_chart_file(main))
                if data is None:
                    raise ArchiveExtractionError(error or "主谱面 JSON 无效")
                _check_cancelled(cancel_event)
            if (
                _fingerprint(os.fstat(handle.fileno())) != fingerprint
                or _fingerprint(source.lstat()) != fingerprint
                or _digest_handle(handle, cancel_event) != archive_digest
                or _fingerprint(os.fstat(handle.fileno())) != fingerprint
                or _fingerprint(source.lstat()) != fingerprint
            ):
                raise ArchiveExtractionError("压缩包在解压过程中发生变化")
        _check_cancelled(cancel_event)
        _check_staging_identity(staging_ownership)
        if not _tree_matches(staging, manifest, cancel_event):
            raise ArchiveExtractionError("解压临时目录内容在落位前发生变化")
        for counter in range(MAX_ARCHIVE_MEMBERS + 1):
            folder = requested if counter == 0 else requested.with_name(f"{requested.name}-{counter}")
            _check_path_length(folder)
            for relative in manifest:
                _check_path_length(folder.joinpath(*relative.split("/")))
            _check_cancelled(cancel_event)
            _check_ancestors(folder.parent)
            if os.path.lexists(folder):
                if _tree_matches(folder, manifest, cancel_event):
                    return ArchiveExtractionResult(
                        source, folder, folder.joinpath(*main_member.split("/")), main_member, False, True,
                    )
                if destination is not None:
                    raise ArchiveDestinationConflict("解压目标已存在且内容不同，未覆盖")
                continue
            try:
                _check_staging_identity(staging_ownership)
                _rename_no_replace(staging, folder)
            except FileExistsError:
                if destination is not None:
                    raise ArchiveDestinationConflict("解压目标已被占用，未覆盖") from None
                continue
            staging = None
            result = ArchiveExtractionResult(
                source, folder, folder.joinpath(*main_member.split("/")), main_member, True, False,
            )
            _record_created(result, manifest)
            return result
        raise ArchiveDestinationConflict("找不到可用的解压目录")
    except ArchiveExtractionError:
        raise
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile, NotImplementedError, zlib.error) as exc:
        _check_cancelled(cancel_event)
        raise ArchiveExtractionError(f"压缩包安全解压失败：{exc}") from exc
    finally:
        if staging is not None and staging_ownership is not None:
            _cleanup_staging(staging_ownership)
