import json
import os
from pathlib import Path
from zipfile import ZipFile

import pytest

from adofai_publisher.diagnostics import diagnostics_preview, export_diagnostics


def test_diagnostics_excludes_personal_data_and_sanitizes_log(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    logs = tmp_path / "logs"
    logs.mkdir()
    secret = "synthetic-secret"
    (logs / "app.log").write_text(f"读取 C:\\Users\\Example\\Private\\chart.adofai 失败\ntoken={secret}\n公开谱面 #12345", encoding="utf-8")
    (tmp_path / "settings.json").write_text('{"obs_password":"do-not-export"}', encoding="utf-8")
    (tmp_path / "browser_profile").mkdir()
    (tmp_path / "browser_profile" / "Cookies").write_text(secret, encoding="utf-8")
    entries = diagnostics_preview()
    text = "\n".join(entries.values())
    assert "Example" not in text
    assert "Private" not in text
    assert secret not in text
    assert "chart.adofai" not in text
    assert "公开谱面 #12345" in text
    assert "settings.json" not in entries
    assert "browser_profile/Cookies" not in entries
    assert json.loads(entries["environment.json"])["application_version"]


def test_diagnostics_export_creates_verified_zip_without_overwrite(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    path = export_diagnostics(tmp_path / "feedback.zip")
    with ZipFile(path) as archive:
        assert archive.testzip() is None
        assert "environment.json" in archive.namelist()
        assert "README.txt" in archive.namelist()
    original = path.read_bytes()
    with pytest.raises(FileExistsError):
        export_diagnostics(path)
    assert path.read_bytes() == original


def test_diagnostics_can_export_without_logs(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    entries = diagnostics_preview()
    assert set(entries) == {"environment.json", "README.txt"}
