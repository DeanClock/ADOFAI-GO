from __future__ import annotations

import hashlib
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from PySide6.QtCore import QStandardPaths
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

import adofai_publisher.umm as umm
from adofai_publisher.ui.interactions import _check_asset_path
from adofai_publisher.ui.widgets import CoverPicker


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize(
    "document",
    [
        "<!DOCTYPE Config [<!ENTITY injected 'blocked'>]><Config>&injected;</Config>",
        "<!DOCTYPE Config SYSTEM 'https://example.invalid/config.dtd'><Config />",
    ],
)
def test_umm_xml_parser_rejects_dtd_entities_and_external_references(document):
    with pytest.raises(ET.ParseError, match="不安全|DOCTYPE|实体"):
        umm._parse_umm_xml(document)


def test_umm_xml_parser_enforces_byte_node_and_depth_limits(monkeypatch):
    monkeypatch.setattr(umm, "_UMM_XML_MAX_BYTES", 32)
    with pytest.raises(ET.ParseError, match="大小限制"):
        umm._parse_umm_xml("<Config>" + ("x" * 40) + "</Config>")

    monkeypatch.setattr(umm, "_UMM_XML_MAX_BYTES", 4 * 1024 * 1024)
    monkeypatch.setattr(umm, "_UMM_XML_MAX_NODES", 2)
    with pytest.raises(ET.ParseError, match="元素数量"):
        umm._parse_umm_xml("<Config><A /><B /></Config>")

    monkeypatch.setattr(umm, "_UMM_XML_MAX_NODES", 100_000)
    monkeypatch.setattr(umm, "_UMM_XML_MAX_DEPTH", 2)
    with pytest.raises(ET.ParseError, match="嵌套深度"):
        umm._parse_umm_xml("<Config><A><B /></A></Config>")


def test_umm_xml_file_reader_bounds_before_parsing(tmp_path, monkeypatch):
    path = tmp_path / "Config.xml"
    path.write_text("<Config>123456</Config>", encoding="utf-8")
    monkeypatch.setattr(umm, "_UMM_XML_MAX_BYTES", 8)

    with pytest.raises(ET.ParseError, match="大小限制"):
        umm._read_umm_xml(path, encoding="utf-8", errors="replace")


@pytest.mark.parametrize("limit, message", [
    ("_UMM_XML_MAX_NODES", "元素数量"),
    ("_UMM_XML_MAX_DEPTH", "嵌套深度"),
])
def test_umm_tree_budget_stops_before_parsing_remaining_invalid_xml(
    monkeypatch, limit, message
):
    monkeypatch.setattr(umm, limit, 2)
    with pytest.raises(ET.ParseError, match=message):
        umm._parse_umm_xml("<Root><A><B /><invalid")


def test_umm_xml_keeps_predefined_entities_bom_unicode_and_literal_dtd_text(tmp_path):
    document = (
        '﻿<?xml version="1.0" encoding="utf-8"?>'
        '<!-- <!DOCTYPE Config> is only a comment -->'
        '<Config Name="A Dance of Fire and Ice"><Unknown>中文 &amp; preserved</Unknown>'
        '<Value><![CDATA[<!DOCTYPE Config>]]></Value></Config>'
    )
    path = tmp_path / "Config.xml"
    path.write_bytes(document.encode("utf-8"))
    root = umm._parse_umm_xml(
        umm._read_umm_xml(path, encoding="utf-8-sig", errors="replace")
    )
    assert root.findtext("Unknown") == "中文 & preserved"
    assert root.findtext("Value") == "<!DOCTYPE Config>"


def test_umm_xml_file_reader_accepts_exact_limit(tmp_path, monkeypatch):
    path = tmp_path / "Config.xml"
    document = b"<Root />"
    path.write_bytes(document)
    monkeypatch.setattr(umm, "_UMM_XML_MAX_BYTES", len(document))
    assert umm._parse_umm_xml(
        umm._read_umm_xml(path, encoding="utf-8", errors="replace")
    ).tag == "Root"
    path.write_bytes(document + b" ")
    with pytest.raises(ET.ParseError, match="大小限制"):
        umm._read_umm_xml(path, encoding="utf-8", errors="replace")


_XML_CALLERS = [
    "params_read", "params_write", "params_remove", "entry_assemblies",
    "style_direct", "style_catalog", "runtime_direct", "runtime_catalog",
    "existing_runtime",
]


@pytest.mark.parametrize("caller", _XML_CALLERS)
@pytest.mark.parametrize("rejection", ["dtd", "entity", "external", "bytes", "nodes", "depth"])
def test_all_nine_umm_xml_callers_reject_with_existing_error_behavior(
    tmp_path, monkeypatch, caller, rejection
):
    managed = tmp_path / "Managed"
    manager = managed / umm.UMM_MANAGER_DIR_NAME
    manager.mkdir(parents=True)
    source = tmp_path / "installer"
    source.mkdir()
    mods = tmp_path / "Mods"
    fields = (
        '<ModsDirectory>UNSAFE_MODS</ModsDirectory>'
        '<EntryPoint>[Unsafe.dll]Unsafe.Start:Before</EntryPoint>'
        '<StartingPoint>[Unsafe.dll]Unsafe.Start:Before</StartingPoint>'
        '<UIStartingPoint>[Unsafe.dll]Unsafe.Start:After</UIStartingPoint>'
    )
    document = (
        '<Config Name="A Dance of Fire and Ice">' + fields +
        '<GameInfo Name="A Dance of Fire and Ice">' + fields + '</GameInfo>'
        '<ModParams><Mod Id="ExampleMod" Enabled="false" /></ModParams>'
        '<Deep><A><B /></A></Deep></Config>'
    )
    if rejection == "dtd":
        document = '<!DOCTYPE Config>' + document
    elif rejection == "entity":
        document = '<!DOCTYPE Config [<!ENTITY injected "blocked">]>' + document
    elif rejection == "external":
        document = (
            '<!DOCTYPE Config SYSTEM "https://example.invalid/do-not-fetch.dtd">'
            + document
        )
    elif rejection == "bytes":
        monkeypatch.setattr(umm, "_UMM_XML_MAX_BYTES", 128)
    elif rejection == "nodes":
        monkeypatch.setattr(umm, "_UMM_XML_MAX_NODES", 3)
    else:
        monkeypatch.setattr(umm, "_UMM_XML_MAX_DEPTH", 3)

    if caller.startswith("params_"):
        path = manager / "Params.xml"
    elif caller in ("entry_assemblies", "existing_runtime"):
        path = manager / "Config.xml"
    elif caller.endswith("catalog"):
        path = source / "UnityModManagerConfig.xml"
    else:
        path = source / "Config.xml"
    path.write_text(document, encoding="utf-8")
    original = path.read_bytes()

    if caller == "params_read":
        assert umm._read_umm_mod_states(managed) == {}
    elif caller == "params_write":
        with pytest.raises(umm.UmmError):
            umm._write_umm_mod_enabled(managed, "ExampleMod", True)
    elif caller == "params_remove":
        umm._remove_umm_mod_entry(managed, "ExampleMod")
    elif caller == "entry_assemblies":
        assert umm._entry_assembly_candidates(managed) == [
            managed / umm.UMM_ENTRY_ASSEMBLY_FALLBACK
        ]
    elif caller.startswith("style_"):
        assert umm._installer_config_style(source) is None
    elif caller.startswith("runtime_"):
        assert umm._installer_runtime_config(
            source, mods, manager, umm.CONFIG_STYLE_OFFICIAL
        ) is None
    else:
        monkeypatch.setattr(
            umm, "_installer_runtime_style", lambda _source: umm.CONFIG_STYLE_OFFICIAL
        )
        umm._ensure_runtime_config(path, source, mods)
        # Existing malformed runtime configs already fall back to installer/builtin.
        # Preserve that business behavior; unlike Params.xml this is not a no-write path.
        result = path.read_text(encoding="utf-8")
        assert result == umm._builtin_runtime_config(umm.CONFIG_STYLE_OFFICIAL)
        assert "UNSAFE" not in result
        return

    if caller == "params_remove":
        # Existing behavior logs and skips malformed removal input; it does not write.
        assert path.read_bytes() == original
    else:
        assert path.read_bytes() == original
    assert list(manager.glob("*.tmp")) == []


def test_umm_params_rejects_unsafe_xml_without_overwriting(tmp_path):
    managed = tmp_path / "Managed"
    params = managed / umm.UMM_MANAGER_DIR_NAME / umm.UMM_PARAMS_FILENAME
    params.parent.mkdir(parents=True)
    original = "<!DOCTYPE Param [<!ENTITY x 'blocked'>]><Param>&x;</Param>"
    params.write_text(original, encoding="utf-8")

    with pytest.raises(umm.UmmError, match="无法解析|读取"):
        umm._write_umm_mod_enabled(managed, "ExampleMod", False)

    assert params.read_text(encoding="utf-8") == original
    assert list(params.parent.glob("*.tmp")) == []


def test_umm_mod_state_reader_keeps_unsafe_file_on_default_state(tmp_path):
    managed = tmp_path / "Managed"
    params = managed / umm.UMM_MANAGER_DIR_NAME / umm.UMM_PARAMS_FILENAME
    params.parent.mkdir(parents=True)
    params.write_text(
        "<!DOCTYPE Param SYSTEM 'https://example.invalid/params.dtd'><Param />",
        encoding="utf-8",
    )

    assert umm._read_umm_mod_states(managed) == {}


def test_check_asset_path_uses_stable_sha256_cache_name(app, monkeypatch, tmp_path):
    monkeypatch.setattr(
        QStandardPaths,
        "writableLocation",
        lambda _location: str(tmp_path),
    )
    color = "#123456"

    path = Path(_check_asset_path(color))

    assert path.name == f"check-{hashlib.sha256(color.encode('utf-8')).hexdigest()[:10]}.png"
    assert path.is_file()
    assert QImage(str(path)).size().width() == 32
    original = path.read_bytes()
    assert Path(_check_asset_path(color)) == path
    assert path.read_bytes() == original
    other = Path(_check_asset_path("#654321"))
    assert other.parent == path.parent == tmp_path / "adofai-go"
    assert other != path


def test_cover_picker_sync_name_uses_stable_sha256_path_hash(app, tmp_path):
    source = tmp_path / "cover.png"
    image = QImage(12, 8, QImage.Format.Format_ARGB32)
    image.fill(0xFF336699)
    assert image.save(str(source), "PNG")

    picker = CoverPicker()
    try:
        picker.set_file(str(source))
        path = Path(picker.save_sync(tmp_path / "cover_sync"))
        assert Path(picker.save_sync(tmp_path / "cover_sync")) == path
        other_source = tmp_path / "other" / "cover.png"
        other_source.parent.mkdir()
        assert image.save(str(other_source), "PNG")
        picker.set_file(str(other_source))
        other_path = Path(picker.save_sync(tmp_path / "cover_sync"))
        assert other_path != path
        assert other_path.parent == path.parent == tmp_path / "cover_sync"
        assert QImage(str(other_path)).size() == QImage(str(path)).size()
    finally:
        picker.deleteLater()
        app.processEvents()

    expected = hashlib.sha256(str(source).encode("utf-8")).hexdigest()[:8]
    assert path.name == f"cover-4x3-{expected}.png"
    assert path.is_file()
