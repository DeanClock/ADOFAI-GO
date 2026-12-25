import hashlib
import json
import os
from pathlib import Path
from zipfile import ZipFile

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("ADOFAI_NO_AUTOLOGIN", "1")

from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox, QPlainTextEdit

import adofai_publisher.diagnostics as diagnostics_module
import adofai_publisher.ui.pages as pages_module
from adofai_publisher.config import Settings
from adofai_publisher.diagnostics import diagnostics_preview, export_diagnostics
from adofai_publisher.ui.pages import SettingsPage


def _page(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    QApplication.instance() or QApplication([])
    return SettingsPage(Settings(tmp_path / "settings.json"))


def _read_package(path: Path) -> tuple[dict[str, str], dict[str, str]]:
    with ZipFile(path) as archive:
        assert archive.testzip() is None
        entries = {
            name: archive.read(name).decode("utf-8")
            for name in archive.namelist()
            if name != "checksums.json"
        }
        checksums = json.loads(archive.read("checksums.json"))
    return entries, checksums


def test_diagnostics_snapshot_is_immutable_and_reused_for_export(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    logs = tmp_path / "logs"
    logs.mkdir()
    log = logs / "app.log"
    log.write_text(
        "C:\\Users\\Synthetic\\chart.adofai token=synthetic-secret",
        encoding="utf-8",
    )

    snapshot = diagnostics_preview()
    with pytest.raises(TypeError):
        snapshot["logs/app.log"] = "被篡改"

    expected = dict(snapshot)
    log.write_text("预览之后写入的新日志 synthetic-new-chart", encoding="utf-8")
    (logs / "app.log.1").write_text("轮换产生的新文件", encoding="utf-8")

    with pytest.raises(TypeError):
        export_diagnostics(tmp_path / "mutable.zip", {"environment.json": "{}"})
    assert not (tmp_path / "mutable.zip").exists()

    target = export_diagnostics(tmp_path / "diagnostic.zip", snapshot)
    actual, checksums = _read_package(target)
    assert actual == expected
    assert set(checksums) == set(expected)
    assert checksums == {
        name: hashlib.sha256(text.encode("utf-8")).hexdigest()
        for name, text in expected.items()
    }
    assert "synthetic-new-chart" not in "\n".join(actual.values())


def test_page_exports_the_exact_immutable_snapshot_that_was_previewed(tmp_path, monkeypatch):
    page = _page(tmp_path, monkeypatch)
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "app.log").write_text(
        "合成预览日志 C:\\Users\\Synthetic\\visible-name\ntoken=synthetic-secret",
        encoding="utf-8",
    )
    (logs / "app.log.1").write_text("已展示的旧轮换日志", encoding="utf-8")

    original_preview = diagnostics_module.diagnostics_preview
    snapshots = []

    def capture_preview():
        snapshot = original_preview()
        snapshots.append(snapshot)
        return snapshot

    monkeypatch.setattr(diagnostics_module, "diagnostics_preview", capture_preview)
    observed = {}

    def accept_and_change_logs(dialog):
        preview = dialog.findChild(QPlainTextEdit)
        assert preview is not None
        observed["preview"] = preview.toPlainText()
        with (logs / "app.log").open("a", encoding="utf-8") as stream:
            stream.write("\n确认期间追加 synthetic-new-chart")
        (logs / "app.log.1").unlink()
        (logs / "app.log.2").write_text("确认期间轮换的新日志", encoding="utf-8")
        return 1

    target = tmp_path / "diagnostic.zip"
    monkeypatch.setattr(pages_module.QDialog, "exec", accept_and_change_logs)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_args: (str(target), "ZIP"))
    monkeypatch.setattr(QMessageBox, "information", lambda *_args: QMessageBox.StandardButton.Ok)

    page._export_diagnostics()

    assert len(snapshots) == 1
    expected = dict(snapshots[0])
    assert observed["preview"] == "\n\n".join(
        f"===== {name} =====\n{text}" for name, text in expected.items()
    )
    assert "visible-name" not in expected["logs/app.log"]
    assert "Synthetic" not in expected["logs/app.log"]
    assert "<路径已脱敏>" in expected["logs/app.log"]
    assert "synthetic-secret" not in expected["logs/app.log"]
    assert "logs/app.log.1" in expected
    assert "logs/app.log.2" not in expected
    actual, checksums = _read_package(target)
    assert actual == expected
    assert set(checksums) == set(expected)


def test_diagnostics_cancel_does_not_choose_or_write_a_file(tmp_path, monkeypatch):
    page = _page(tmp_path, monkeypatch)
    monkeypatch.setattr(pages_module.QDialog, "exec", lambda _dialog: 0)
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        lambda *_args: pytest.fail("取消预览后不应打开保存位置选择器"),
    )

    page._export_diagnostics()

    assert not list(tmp_path.glob("*.zip"))


def test_diagnostics_export_does_not_overwrite_existing_file(tmp_path, monkeypatch):
    page = _page(tmp_path, monkeypatch)
    target = tmp_path / "existing.zip"
    target.write_bytes(b"synthetic-existing")
    warnings = []
    monkeypatch.setattr(pages_module.QDialog, "exec", lambda _dialog: 1)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_args: (str(target), "ZIP"))
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        lambda *_args: warnings.append(str(_args[-1])) or QMessageBox.StandardButton.Ok,
    )

    page._export_diagnostics()

    assert target.read_bytes() == b"synthetic-existing"
    assert warnings


def test_diagnostics_write_failure_leaves_no_output_file(tmp_path, monkeypatch):
    page = _page(tmp_path, monkeypatch)
    target = tmp_path / "failed.zip"
    warnings = []

    def fail_open(*_args, **_kwargs):
        raise OSError("synthetic write failure")

    monkeypatch.setattr(diagnostics_module.os, "open", fail_open)
    monkeypatch.setattr(pages_module.QDialog, "exec", lambda _dialog: 1)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_args: (str(target), "ZIP"))
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        lambda *_args: warnings.append(str(_args[-1])) or QMessageBox.StandardButton.Ok,
    )

    page._export_diagnostics()

    assert not target.exists()
    assert any("synthetic write failure" in message for message in warnings)
