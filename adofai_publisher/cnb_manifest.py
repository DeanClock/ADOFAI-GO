"""CNB 公开版本清单的纯函数校验。"""

from __future__ import annotations

import json
import re
import unicodedata

MAX_MANIFEST_BYTES = 64 * 1024
MAX_PACKAGE_BYTES = 512 * 1024 * 1024
MAX_NOTES_CHARS = 8000

_FIELDS = frozenset({
    "schema",
    "version",
    "notes",
    "size",
    "sha256",
    "exe_sha256",
})
_VERSION_PART = r"(?:0|[1-9][0-9]{0,4})"
_VERSION_RE = re.compile(rf"{_VERSION_PART}\.{_VERSION_PART}\.{_VERSION_PART}")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_MARKUP_RES = (
    re.compile(r"!?\[[^\]\r\n]*\]\([^)\r\n]*\)"),
    re.compile(r"(?m)^[ \t]{0,3}#{1,6}(?:[ \t]|$)"),
    re.compile(r"\*\*|__|~~"),
)
_PLAIN_SYMBOLS = frozenset("℃°©®™")


class _JSONRejected(ValueError):
    pass


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise _JSONRejected("更新清单包含重复键")
        result[key] = value
    return result


def _reject_constant(_value: str) -> object:
    raise _JSONRejected("更新清单不是有效的 UTF-8 JSON")


def _decode_json(raw: bytes) -> object:
    try:
        text = raw.decode("utf-8")
        return json.loads(
            text,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except _JSONRejected as exc:
        raise ValueError(str(exc)) from None
    except (UnicodeError, ValueError, RecursionError, OverflowError):
        raise ValueError("更新清单不是有效的 UTF-8 JSON") from None


def validate_version(value: object) -> str:
    if not isinstance(value, str) or _VERSION_RE.fullmatch(value) is None:
        raise ValueError("版本号须为不带 v 的三段数字，且不得有前导零")
    if any(int(part) > 65535 for part in value.split(".")):
        raise ValueError("版本号每段须为 0 到 65535 的 Windows 整数")
    return value


def _is_han(char: str) -> bool:
    if char == "〇":
        return True
    name = unicodedata.name(char, "")
    return name.startswith(("CJK UNIFIED IDEOGRAPH", "CJK COMPATIBILITY IDEOGRAPH"))


def _is_plain_char(value: str, index: int) -> bool:
    char = value[index]
    if char in "\n\t ":
        return True
    if char == "\r":
        return index + 1 < len(value) and value[index + 1] == "\n"
    if char in "<>`":
        return False
    if _is_han(char) or char in _PLAIN_SYMBOLS:
        return True
    category = unicodedata.category(char)
    return category[0] in {"L", "M", "N", "P"} or category in {"Sm", "Sc", "Sk", "Zs"}


def _validate_notes(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("更新清单 notes 字段必须是非空中文纯文本")
    if len(value) > MAX_NOTES_CHARS:
        raise ValueError("更新清单 notes 字段超过 8000 字限制")
    if any(not _is_plain_char(value, index) for index in range(len(value))):
        raise ValueError("更新清单 notes 字段必须是非空中文纯文本")
    if not any(_is_han(char) for char in value):
        raise ValueError("更新清单 notes 字段必须使用中文")
    if any(pattern.search(value) for pattern in _MARKUP_RES):
        raise ValueError("更新清单 notes 字段不得包含标记格式")
    return value


def _validate_hash(value: object, field: str) -> str:
    if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
        raise ValueError(f"更新清单 {field} 字段须为 64 位小写十六进制摘要")
    return value


def parse_manifest(raw: bytes) -> dict[str, object]:
    """解析并严格校验公开版本清单。"""
    if not isinstance(raw, bytes):
        raise ValueError("更新清单必须是 UTF-8 字节串")
    if len(raw) > MAX_MANIFEST_BYTES:
        raise ValueError("更新清单超过 64 KiB 限制")
    document = _decode_json(raw)
    if not isinstance(document, dict):
        raise ValueError("更新清单必须是 JSON 对象")
    if set(document) != _FIELDS:
        raise ValueError("更新清单字段不符合规定")

    schema = document["schema"]
    if type(schema) is not int or schema != 1:
        raise ValueError("更新清单 schema 字段须为整数 1")
    version = validate_version(document["version"])
    notes = _validate_notes(document["notes"])
    size = document["size"]
    if type(size) is not int or not 1 <= size <= MAX_PACKAGE_BYTES:
        raise ValueError("更新清单 size 字段须为不超过 512 MiB 的正整数")
    sha256 = _validate_hash(document["sha256"], "sha256")
    exe_sha256 = _validate_hash(document["exe_sha256"], "exe_sha256")
    return {
        "schema": schema,
        "version": version,
        "notes": notes,
        "size": size,
        "sha256": sha256,
        "exe_sha256": exe_sha256,
    }


def package_url(version: str) -> str:
    """返回经版本校验的固定 CNB Release 下载地址。"""
    checked = validate_version(version)
    return (
        "https://cnb.cool/DeanClock/ADOFAI-GO/-/releases/download/"
        f"v{checked}/ADOFAI-GO-v{checked}.zip"
    )
