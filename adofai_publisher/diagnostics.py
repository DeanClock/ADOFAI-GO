from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import sys
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from types import MappingProxyType
from zipfile import ZIP_DEFLATED, ZipFile

import PySide6

from . import __version__
from .browser import redact_secrets
from .config import log_dir

MAX_LOG_BYTES = 512 * 1024
MAX_TEXT_CHARS = 200_000


def _sanitized(text: str) -> str:
    result = redact_secrets(text)
    result = re.sub(r"(?i)([A-Z]:\\|file:/+/|(?<![\w.])/(?:home|Users|tmp|var|private)/)[^\s\"'<>()\[\]{},;]+", "<路径已脱敏>", result)
    result = re.sub(r"(?i)([a-z]:)[/\\][^\s\"'<>()\[\]{},;]+", "<路径已脱敏>", result)
    result = re.sub(r"(?i)\b((?:password|passwd|token|secret|cookie|credential|authorization|session|api[_-]?key|access[_-]?key)[\w-]*)(\s*[=:]\s*|\s+)([^\s,;]+)", r"\1\2<已脱敏>", result)
    result = re.sub(r"(?i)([?&](?:token|code|key|secret|session|auth)[^=\s]*=)[^&\s]+", r"\1<已脱敏>", result)
    result = re.sub(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+", "Bearer <已脱敏>", result)
    result = re.sub(r"(?i)\b(?:[A-Z]:\\|/)(?:[^\s]+)", "<路径已脱敏>", result)
    return result


def _tail(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        return ""
    with path.open("rb") as stream:
        stream.seek(0, os.SEEK_END)
        stream.seek(max(0, stream.tell() - MAX_LOG_BYTES))
        return stream.read().decode("utf-8", errors="replace")


def diagnostics_preview() -> Mapping[str, str]:
    environment = {
        "application_version": __version__,
        "python": platform.python_version(),
        "pyside6": PySide6.__version__,
        "os": platform.platform(),
        "architecture": platform.machine(),
        "frozen": bool(getattr(sys, "frozen", False)),
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    entries = {}
    for path in sorted(log_dir().glob("app.log*")):
        if path.is_file() and not path.is_symlink() and path.suffix != ".zip":
            text = _sanitized(_tail(path)).replace("\r\n", "\n").replace("\r", "\n")[-MAX_TEXT_CHARS:]
            if text.strip():
                entries[f"logs/{path.name}"] = text
    entries["environment.json"] = json.dumps(environment, ensure_ascii=False, indent=2)
    entries["README.txt"] = (
        "ADOFAI GO 脱敏故障诊断包\n\n"
        "仅包含应用版本、运行环境与经过脱敏的近期日志，供你主动反馈问题。\n"
        "不包含设置、草稿、投稿历史、谱面索引、谱面/媒体文件、浏览器资料、Cookie、令牌或密码。\n"
        "日志中的本机路径与常见认证字段已替换；仍可能包含错误中出现的谱面名称或公开平台标识。\n"
        "导出前可检查全部文本，分享前请再次确认。此包不会自动上传。\n"
    )
    return MappingProxyType(entries)


def export_diagnostics(
    destination: Path | str,
    entries: Mapping[str, str] | None = None,
) -> Path:
    path = Path(destination).expanduser()
    if path.suffix.lower() != ".zip":
        raise ValueError("诊断包文件名必须使用 .zip 扩展名。")
    path = Path(os.path.abspath(path))
    if not path.parent.is_dir() or path.parent.is_symlink():
        raise ValueError("请选择普通、已存在的保存目录。")
    if entries is None:
        entries = diagnostics_preview()
    elif not isinstance(entries, MappingProxyType):
        raise TypeError("诊断包只能导出预览返回的不可变快照，请重新预览确认。")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(path, flags, 0o600)
    try:
        with os.fdopen(descriptor, "w+b") as stream:
            with ZipFile(stream, "w", compression=ZIP_DEFLATED) as archive:
                for name, text in entries.items():
                    archive.writestr(name, text)
                archive.writestr("checksums.json", json.dumps({name: hashlib.sha256(text.encode()).hexdigest() for name, text in entries.items()}, indent=2))
        with ZipFile(path) as archive:
            if archive.testzip() is not None:
                raise ValueError("诊断包完整性核对失败。")
    except Exception:
        try:
            path.unlink()
        except OSError:
            pass
        raise
    return path
