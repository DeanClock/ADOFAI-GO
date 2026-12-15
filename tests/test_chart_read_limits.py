"""仅用小型正常文件与缩小的预算测试，禁止引入真实恶意样本。"""
import zipfile

import pytest

from adofai_publisher import archive_extract as core, ard_parser as parser
from adofai_publisher.level_library import LevelLibraryDB


CHART = b'{"angleData":[0,90],"settings":{"song":"Test"}}'


def package(path, *payloads):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for index, data in enumerate(payloads):
            archive.writestr(f"level{index}.adofai", data)
    return path


def test_scan_rejects_large_member_and_continues(tmp_path, monkeypatch):
    bad = package(tmp_path / "over.zip", CHART + b" " * 80)
    package(tmp_path / "valid.zip", CHART)
    monkeypatch.setattr(core, "MAX_MAIN_BYTES", 64)
    assert "限制" in parser.parse_ard(str(bad)).error
    assert "限制" in parser.parse_chart_member(bad, "level0.adofai").error
    assert "限制" in parser.list_chart_variants(bad)[0].profile.error
    result = LevelLibraryDB(tmp_path / "db.json").scan(tmp_path)
    assert len(result) == 2 and result.failed_count == 1
    assert any(not item.get("parse_error") for item in result.values())


def test_before_staging(tmp_path, monkeypatch):
    source = package(tmp_path / "over.ard", CHART)
    monkeypatch.setattr(core, "MAX_MAIN_BYTES", 10)
    monkeypatch.setattr(core.tempfile, "mkdtemp", lambda **kw: pytest.fail("已创建暂存目录"))
    with pytest.raises(core.ArchiveExtractionError, match="限制"):
        core.extract_chart_archive(source)


def test_plain_budget(tmp_path, monkeypatch):
    path = tmp_path / "level.adofai"
    path.write_bytes(CHART)
    monkeypatch.setattr(core, "MAX_MAIN_BYTES", len(CHART))
    assert not parser.parse_ard(str(path)).error
    monkeypatch.setattr(core, "MAX_MAIN_BYTES", len(CHART) - 1)
    assert "限制" in parser.parse_chart_member(tmp_path, path.name).error
    assert "限制" in parser.parse_ard(str(path)).error


def test_directory_before_zipfile(tmp_path, monkeypatch):
    source = package(tmp_path / "small.zip", CHART)
    monkeypatch.setattr(core, "MAX_CENTRAL_DIRECTORY_BYTES", 8)
    monkeypatch.setattr(zipfile.ZipFile, "__init__", lambda *a, **k: pytest.fail("已载入目录"))
    assert "限制" in parser.parse_ard(str(source)).error
    assert not parser.default_chart_member(source)
    assert not parser.list_chart_variants(source)


def test_variants_share_small_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "MAX_VARIANT_BYTES", len(CHART))
    source = package(tmp_path / "pair.zip", CHART, CHART)
    for n in range(2):
        (tmp_path / f"level{n}.adofai").write_bytes(CHART)
    for container in (source, tmp_path):
        first, second = parser.list_chart_variants(container)
        assert not first.profile.error
        assert "限制" in second.profile.error


def test_actual_stream_budget(tmp_path, monkeypatch):
    source = package(tmp_path / "one.zip", CHART)
    with core.open_chart_package(source) as (archive, members):
        original = core._stream_member

        def smaller_budget(*args, **kwargs):
            kwargs["total_limit"] = len(CHART) - 1
            return original(*args, **kwargs)

        monkeypatch.setattr(core, "_stream_member", smaller_budget)
        with pytest.raises(core.ArchiveExtractionError, match="限制"):
            core.read_chart_member(archive, members["level0.adofai"])


def test_scan_auto_extract_continues(tmp_path, monkeypatch):
    package(tmp_path / "over.zip", CHART + b" " * 80)
    package(tmp_path / "valid.zip", CHART)
    monkeypatch.setattr(core, "MAX_MAIN_BYTES", 64)
    result = LevelLibraryDB(tmp_path / "db.json").scan(
        tmp_path, archive_prepare=lambda path: core.extract_chart_archive(path)
    )
    assert len(result.extract_errors) == 1
    assert "限制" in result.extract_errors[0]
    assert not (tmp_path / "over").exists()
    assert (tmp_path / "valid" / "level0.adofai").is_file()
