"""流式校验软件更新 ZIP，并只提取根目录的 ADOFAI GO.exe。"""

from __future__ import annotations

import hashlib
import io
import re
import zipfile

from . import archive_extract as _archive
from .self_update import SelfUpdateCancelled, SelfUpdateError

EXE_NAME = "ADOFAI GO.exe"
SIDECAR_NAME = EXE_NAME + ".sha256"
PORTABLE_NAME = "portable.txt"
_ROOT_FILES = {
    EXE_NAME, SIDECAR_NAME, PORTABLE_NAME, "更新说明.txt", "LICENSE", "THIRD_PARTY_NOTICES.md",
}
_DANGEROUS_SUFFIXES = (
    ".exe", ".dll", ".pyd", ".sys", ".com", ".scr", ".msi", ".msp", ".bat", ".cmd",
    ".ps1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".hta", ".lnk", ".url",
    ".reg", ".cpl", ".pif",
)
_CHECKSUM_RE = re.compile(rb"([0-9a-fA-F]{64}) [ *]ADOFAI GO\.exe\r?\n?")
_SHA256_RE = re.compile(r"[0-9a-fA-F]{64}")
_CHUNK_BYTES = 1024 * 1024
_MAX_ZIP_BYTES = 512 * 1024 * 1024
_MAX_TOTAL_BYTES = 512 * 1024 * 1024
_MAX_EXE_BYTES = 256 * 1024 * 1024
_MAX_CHECKSUM_BYTES = 4096


def _check_cancelled(cancel_event) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise SelfUpdateCancelled("已取消更新包校验")


def _clear_output(output, position: int) -> None:
    try:
        output.seek(position)
        output.truncate(position)
    except Exception:
        pass


def _verify_archive_stream(source, expected_sha256: str, expected_size: int, cancel_event) -> None:
    source.seek(0, io.SEEK_END)
    reported = source.tell()
    if reported <= 0:
        raise SelfUpdateError("更新包为空")
    if reported > _MAX_ZIP_BYTES:
        raise SelfUpdateError("更新包超过大小限制")
    source.seek(0)
    digest, size = hashlib.sha256(), 0
    while True:
        _check_cancelled(cancel_event)
        chunk = source.read(_CHUNK_BYTES)
        if not chunk:
            break
        if not isinstance(chunk, (bytes, bytearray, memoryview)):
            raise SelfUpdateError("更新包流返回了非二进制数据")
        size += len(chunk)
        if size > _MAX_ZIP_BYTES:
            raise SelfUpdateError("更新包超过大小限制")
        digest.update(chunk)
    _check_cancelled(cancel_event)
    source.seek(0)
    if size != reported:
        raise SelfUpdateError("更新包读取期间发生变化")
    if size != expected_size:
        raise SelfUpdateError(f"更新包大小不符（{size}/{expected_size} 字节）")
    if digest.hexdigest() != expected_sha256:
        raise SelfUpdateError("更新包 SHA256 校验失败")


def _member_name(member) -> str:
    info = member.info
    if member.directory or "\\" in info.orig_filename or "\x00" in info.orig_filename:
        raise SelfUpdateError("更新包包含目录、反斜线或非法路径")
    name = "/".join(member.parts)
    if info.orig_filename != name:
        raise SelfUpdateError(f"更新包成员路径不规范：{name}")
    if name in _ROOT_FILES:
        return name
    if len(member.parts) > 1 and member.parts[0] == "licenses":
        if member.parts[-1].lower().endswith(_DANGEROUS_SUFFIXES):
            raise SelfUpdateError(f"更新包包含危险成员：{name}")
        return name
    raise SelfUpdateError(f"更新包包含不允许的成员：{name}")


def _collect_members(archive, cancel_event) -> dict[str, object]:
    members = _archive._read_members(archive, cancel_event, total_limit=_MAX_TOTAL_BYTES)
    by_name = {_member_name(member): member for member in members}
    for required in (EXE_NAME, SIDECAR_NAME):
        if required not in by_name:
            raise SelfUpdateError(f"更新包缺少根成员：{required}")
    if not 0 < by_name[EXE_NAME].info.file_size <= _MAX_EXE_BYTES:
        raise SelfUpdateError("更新包中的 EXE 大小无效或超过限制")
    if not 0 < by_name[SIDECAR_NAME].info.file_size <= _MAX_CHECKSUM_BYTES:
        raise SelfUpdateError("更新包中的 SHA256 校验文件大小无效")
    portable = by_name.get(PORTABLE_NAME)
    if portable is not None and portable.info.file_size != 0:
        raise SelfUpdateError("便携标记必须为空文件")
    return by_name


def _parse_checksum(payload: bytes) -> str:
    match = _CHECKSUM_RE.fullmatch(payload)
    if match is None:
        raise SelfUpdateError("包内 SHA256 校验文件格式或文件名无效")
    return match.group(1).decode("ascii").lower()


def extract_verified_exe(source, output, *, expected_sha256, expected_size, cancel_event=None) -> dict:
    """先校验整个 ZIP 的大小与 SHA256，再安全核验并只输出根 EXE。"""
    if not isinstance(expected_sha256, str) or _SHA256_RE.fullmatch(expected_sha256.strip()) is None:
        raise SelfUpdateError("更新包 SHA256 摘要格式无效")
    expected_sha256 = expected_sha256.strip().lower()
    if (isinstance(expected_size, bool) or not isinstance(expected_size, int)
            or not 0 < expected_size <= _MAX_ZIP_BYTES):
        raise SelfUpdateError("更新包期望大小无效")
    if not callable(getattr(output, "write", None)):
        raise SelfUpdateError("输出流不可写")
    _check_cancelled(cancel_event)
    output_position = None
    try:
        output.seek(0, io.SEEK_END)
        if output.tell() != 0:
            raise SelfUpdateError("输出流必须为空")
        output.seek(0)
        output_position = 0
    except SelfUpdateError:
        raise
    except (AttributeError, OSError, ValueError):
        pass

    try:
        _verify_archive_stream(source, expected_sha256, expected_size, cancel_event)
        source.seek(0)
        _archive.check_directory(source, zipfile._EndRecData(source))
        source.seek(0)
        with zipfile.ZipFile(source, "r") as archive:
            _check_cancelled(cancel_event)
            by_name = _collect_members(archive, cancel_event)
            budget, sidecar_payload = [0], None
            for name, member in by_name.items():
                _check_cancelled(cancel_event)
                if name == EXE_NAME:
                    continue
                if name == SIDECAR_NAME:
                    sink = io.BytesIO()
                    _archive._stream_member(archive, source, member, sink, budget, cancel_event,
                                            total_limit=_MAX_TOTAL_BYTES)
                    sidecar_payload = sink.getvalue()
                else:
                    _archive._stream_member(archive, source, member, None, budget, cancel_event,
                                            total_limit=_MAX_TOTAL_BYTES)
            checksum_expected = _parse_checksum(sidecar_payload or b"")
            _check_cancelled(cancel_event)
            exe_size, exe_sha256 = _archive._stream_member(
                archive, source, by_name[EXE_NAME], output, budget, cancel_event,
                total_limit=_MAX_TOTAL_BYTES,
            )
            _check_cancelled(cancel_event)
        if exe_sha256.lower() != checksum_expected:
            raise SelfUpdateError("提取出的 EXE SHA256 与包内校验文件不一致")
        _check_cancelled(cancel_event)
        return {"size": exe_size, "sha256": exe_sha256.lower(),
                "checksum_verified": True, "checksum_expected": checksum_expected}
    except Exception as exc:
        if output_position is not None:
            _clear_output(output, output_position)
        if isinstance(exc, SelfUpdateCancelled):
            raise
        if isinstance(exc, _archive.ArchiveExtractionCancelled):
            raise SelfUpdateCancelled("已取消更新包校验") from None
        if cancel_event is not None and cancel_event.is_set():
            raise SelfUpdateCancelled("已取消更新包校验") from None
        if isinstance(exc, SelfUpdateError):
            raise
        raise SelfUpdateError(f"更新包校验失败：{exc}") from exc
