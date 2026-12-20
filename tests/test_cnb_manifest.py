from __future__ import annotations

import json
import re

import pytest

from adofai_publisher.cnb_manifest import (
    MAX_MANIFEST_BYTES,
    MAX_NOTES_CHARS,
    MAX_PACKAGE_BYTES,
    package_url,
    parse_manifest,
)

SHA_A = "a" * 64
SHA_B = "0123456789abcdef" * 4
CHINESE_ERROR = re.compile(r"[\u4e00-\u9fff]")


def _manifest(**changes: object) -> dict[str, object]:
    value: dict[str, object] = {
        "schema": 1,
        "version": "0.18.1",
        "notes": "修复下载与更新问题，改进稳定性。",
        "size": 1024,
        "sha256": SHA_A,
        "exe_sha256": SHA_B,
    }
    value.update(changes)
    return value


def _raw(value: object | None = None, *, ascii_only: bool = False) -> bytes:
    document = _manifest() if value is None else value
    return json.dumps(
        document,
        ensure_ascii=ascii_only,
        separators=(",", ":"),
    ).encode("utf-8")


def _with(**changes: object) -> bytes:
    return _raw(_manifest(**changes))


def _error(callable_, *args: object) -> ValueError:
    with pytest.raises(ValueError) as caught:
        callable_(*args)
    message = str(caught.value)
    assert CHINESE_ERROR.search(message)
    return caught.value


def test_parse_manifest_returns_exact_canonical_fields():
    document = {
        "exe_sha256": SHA_B,
        "sha256": SHA_A,
        "size": MAX_PACKAGE_BYTES,
        "notes": "新增自动更新。\r\n修复已知问题。",
        "version": "65535.65535.65535",
        "schema": 1,
    }
    raw = _raw(document)
    before = bytes(raw)

    result = parse_manifest(raw)

    assert result == document
    assert list(result) == [
        "schema", "version", "notes", "size", "sha256", "exe_sha256",
    ]
    assert raw == before
    assert parse_manifest(raw) == result
    assert parse_manifest(raw) is not result


@pytest.mark.parametrize("ascii_only", [False, True])
def test_parse_manifest_accepts_utf8_and_escaped_json_strings(ascii_only):
    assert parse_manifest(_raw(ascii_only=ascii_only))["notes"].startswith("修复")


@pytest.mark.parametrize("version", [
    "0.0.0", "0.0.1", "0.18.1", "1.2.3", "10.20.30",
    "65535.65535.65535", "1.65535.0", "65535.0.1",
])
def test_parse_manifest_accepts_windows_versions(version):
    assert parse_manifest(_with(version=version))["version"] == version


@pytest.mark.parametrize("version", [
    "", "v0.18.1", "V0.18.1", "1", "1.2", "1.2.3.4", "1..2.3",
    "01.2.3", "1.02.3", "1.2.03", "00.0.0", "1.2.00",
    "-1.2.3", "1.2.-3", " 1.2.3", "1.2.3 ", "1.2.3\n",
    "1.2.x", "１.2.3", "١.2.3",
    "65536.0.0", "0.65536.0", "0.0.65536", "99999.0.0",
])
def test_parse_manifest_rejects_invalid_versions(version):
    _error(parse_manifest, _with(version=version))


def test_parse_manifest_accepts_whitespace_at_exact_size_limit():
    base = _raw()
    padded = b" " * (MAX_MANIFEST_BYTES - len(base)) + base
    assert len(padded) == MAX_MANIFEST_BYTES
    assert parse_manifest(padded) == _manifest()
    _error(parse_manifest, b" " + padded)


@pytest.mark.parametrize("raw", [
    b"", b"   \n\t", b"{", b"}", b"{} trailing", b"{'schema':1}",
    b'{"schema":1,}', b'\xef\xbb\xbf{"schema":1}', b"\xff",
    b"\xc3", b"\x00", b"null", b"[]", b'"text"', b"1", b"true",
    b"[" * 30000 + b"]" * 30000,
])
def test_parse_manifest_rejects_invalid_utf8_and_json(raw):
    _error(parse_manifest, raw)


@pytest.mark.parametrize("raw", [None, "{}", bytearray(b"{}"), memoryview(b"{}"), 1, True])
def test_parse_manifest_requires_bytes(raw):
    _error(parse_manifest, raw)


def test_json_error_does_not_echo_untrusted_content():
    sentinel = "PRIVATE_SENTINEL_7f92"
    cases = [
        ('{"' + sentinel + '":').encode("utf-8"),
        (
            '{"schema":2,"version":"' + sentinel + '","notes":"中文",'
            '"size":1,"sha256":"' + SHA_A + '","exe_sha256":"' + SHA_B + '"}'
        ).encode("utf-8"),
        _raw({**_manifest(), sentinel: "x"}),
        _raw(_manifest(notes=sentinel)),
        _raw(_manifest(notes="更新<script>" + sentinel + "</script>")),
    ]
    for raw in cases:
        error = _error(parse_manifest, raw)
        assert sentinel not in str(error)
        assert error.__cause__ is None


@pytest.mark.parametrize("field", [
    "schema", "version", "notes", "size", "sha256", "exe_sha256",
])
def test_parse_manifest_rejects_missing_field(field):
    document = _manifest()
    del document[field]
    _error(parse_manifest, _raw(document))


@pytest.mark.parametrize("extra", ["extra", "Schema", "VERSION", "", "notes "])
def test_parse_manifest_rejects_extra_field(extra):
    _error(parse_manifest, _raw({**_manifest(), extra: "x"}))


@pytest.mark.parametrize("raw", [
    (
        '{"schema":1,"schema":1,"version":"0.18.1","notes":"中文",'
        '"size":1,"sha256":"' + SHA_A + '","exe_sha256":"' + SHA_B + '"}'
    ).encode("utf-8"),
    (
        '{"schema":1,"version":"0.18.1","version":"0.18.2","notes":"中文",'
        '"size":1,"sha256":"' + SHA_A + '","exe_sha256":"' + SHA_B + '"}'
    ).encode("utf-8"),
    (
        '{"schema":1,"version":"0.18.1","notes":"中文","size":1,'
        '"sha256":"' + SHA_A + '","exe_sha256":"' + SHA_B + '",'
        '"\\u0073chema":1}'
    ).encode("utf-8"),
    (
        '{"schema":1,"version":"0.18.1","notes":"中文","size":1,'
        '"sha256":"' + SHA_A + '","exe_sha256":"' + SHA_B + '",'
        '"extra":{"a":1,"a":2}}'
    ).encode("utf-8"),
])
def test_parse_manifest_rejects_duplicate_keys(raw):
    error = _error(parse_manifest, raw)
    assert "重复" in str(error)


@pytest.mark.parametrize("raw", [
    (
        '{"schema":NaN,"version":"0.18.1","notes":"中文","size":1,'
        '"sha256":"' + SHA_A + '","exe_sha256":"' + SHA_B + '"}'
    ).encode("utf-8"),
    (
        '{"schema":Infinity,"version":"0.18.1","notes":"中文","size":1,'
        '"sha256":"' + SHA_A + '","exe_sha256":"' + SHA_B + '"}'
    ).encode("utf-8"),
])
def test_parse_manifest_rejects_nonstandard_json_constants(raw):
    _error(parse_manifest, raw)


@pytest.mark.parametrize("schema", [0, 2, -1, True, False, "1", 1.0, None, [], {}])
def test_parse_manifest_requires_integer_schema_one(schema):
    _error(parse_manifest, _with(schema=schema))


@pytest.mark.parametrize("size", [
    0, -1, MAX_PACKAGE_BYTES + 1, True, False, "1", "1024",
    1.0, 1024.5, None, [], {},
])
def test_parse_manifest_rejects_invalid_size(size):
    _error(parse_manifest, _with(size=size))


@pytest.mark.parametrize("size", [1, MAX_PACKAGE_BYTES])
def test_parse_manifest_accepts_size_boundaries(size):
    assert parse_manifest(_with(size=size))["size"] == size


@pytest.mark.parametrize("field", ["sha256", "exe_sha256"])
@pytest.mark.parametrize("digest", [
    "", "a" * 63, "a" * 65, "A" * 64, ("a" * 63) + "A",
    "g" * 64, " " + ("a" * 63), ("a" * 63) + " ",
    ("a" * 63) + "\n", "０" * 64, None, 123, True, [], {},
])
def test_parse_manifest_requires_lowercase_sha256(field, digest):
    _error(parse_manifest, _with(**{field: digest}))


@pytest.mark.parametrize("digest", ["0" * 64, "f" * 64, "0123456789abcdef" * 4])
def test_parse_manifest_accepts_lowercase_sha256(digest):
    result = parse_manifest(_with(sha256=digest, exe_sha256=digest))
    assert result["sha256"] == result["exe_sha256"] == digest


@pytest.mark.parametrize("notes", [
    "", " ", "\n", "\t\r\n", "\u3000", None, 123, True, [], {},
    "release notes only", "12345", "。！？", "😀", "更新😀",
    "更新\x00内容", "更新\x07内容", "更新\x7f内容", "更新\u0085内容",
    "更新\u200b内容", "更新\u202e内容", "更新\ufeff内容",
    "更新\ue000内容", "更新\ufffd内容",
    "更新\r内容", "更新\u2028内容", "更新\u2029内容",
    "<b>更新内容</b>", "更新<script>alert(1)</script>",
    "**重要更新**", "__重要更新__", "~~旧内容~~", "`更新内容`",
    "# 更新标题", "更新内容\n## 更新标题", "[更新](https://example.test)",
    "![更新](https://example.test/a.png)",
])
def test_parse_manifest_rejects_non_chinese_or_non_plain_notes(notes):
    _error(parse_manifest, _with(notes=notes))


def test_parse_manifest_rejects_escaped_lone_surrogate_in_notes():
    raw = _raw(_manifest(notes="更新\ud800内容"), ascii_only=True)
    _error(parse_manifest, raw)


@pytest.mark.parametrize("notes", [
    "更",
    "修复下载与更新问题。",
    "新增自动更新。\n修复已知问题。",
    "支持 Windows 10/11，下载速度提升 100%，温度提示显示 25℃。",
    "修复版本 v0.18.1 的 #4 问题（详见说明）。",
    "本次更新\r\n包含两行\t说明。\u3000",
    "更新至 1.2.3：请访问 https://cnb.cool/DeanClock/ADOFAI-GO 。",
])
def test_parse_manifest_accepts_plain_chinese_notes(notes):
    assert parse_manifest(_with(notes=notes))["notes"] == notes


def test_parse_manifest_enforces_notes_character_limit():
    longest = "更" * MAX_NOTES_CHARS
    assert parse_manifest(_with(notes=longest))["notes"] == longest
    _error(parse_manifest, _with(notes=longest + "新"))
    _error(parse_manifest, _with(notes="更" * (MAX_NOTES_CHARS + 1)))


@pytest.mark.parametrize("version", [
    "0.0.0", "0.18.1", "1.2.3", "65535.65535.65535",
])
def test_package_url_returns_fixed_location(version):
    assert package_url(version) == (
        "https://cnb.cool/DeanClock/ADOFAI-GO/-/releases/download/"
        f"v{version}/ADOFAI-GO-v{version}.zip"
    )


@pytest.mark.parametrize("version", [
    "", "v0.18.1", "1.2", "1.2.3.4", "01.2.3", "1.02.3", "1.2.03",
    "65536.0.0", "0.0.65536", "1.2.3/", "1.2.3\n", " 1.2.3",
    "１.2.3", None, 123, True, [], {},
])
def test_package_url_rejects_invalid_versions_without_echo(version):
    error = _error(package_url, version)
    if isinstance(version, str) and version not in {"", "v0.18.1"}:
        assert version not in str(error)
