import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from adofai_publisher.data_backup import export_backup
from adofai_publisher.data_restore import RestoreValidationError, inspect_backup, restore_backup


def _manifest(overrides=None):
    data = {"format": "adofai-go-data-backup", "version": 1, "files": [{"path": "settings.json", "bytes": 15, "sha256": "bad"}]}
    data.update(overrides or {})
    return json.dumps(data).encode()


def _write(path, members):
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as archive:
        for name, payload in members.items():
            archive.writestr(name, payload)


def _valid_archive(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    (root / "settings.json").write_text(json.dumps({"theme": "light", "obs_password": {"backup_excluded": True}, "adofaitools_token": {"backup_excluded": True}}), encoding="utf-8")
    (root / "records.json").write_text('{"version":2,"records":[{"id":"old","song":"restored"}]}', encoding="utf-8")
    return export_backup(tmp_path / "backup.zip", root)


def test_restore_selected_files_preserves_sensitive_current_values(tmp_path):
    archive = _valid_archive(tmp_path)
    plan = inspect_backup(archive)
    root = tmp_path / "home"
    root.mkdir()
    (root / "settings.json").write_text(json.dumps({"theme": "dark", "obs_password": "current-secret"}), encoding="utf-8")
    (root / "records.json").write_text('{"version":2,"records":[]}', encoding="utf-8")
    result = restore_backup(plan, {"settings.json"}, root)
    settings = json.loads((root / "settings.json").read_text(encoding="utf-8"))
    assert settings["theme"] == "light"
    assert "obs_password" not in settings
    assert json.loads((root / "records.json").read_text(encoding="utf-8"))["records"] == []
    assert json.loads((Path(result["safety_backup"]) / "settings.json").read_text(encoding="utf-8"))["obs_password"] == "current-secret"


def test_receipt_failure_rolls_back_restored_files(tmp_path, monkeypatch):
    plan = inspect_backup(_valid_archive(tmp_path))
    home = tmp_path / "home"
    home.mkdir()
    original = home / "records.json"
    original.write_bytes(b'{"records":[]}')
    write = Path.write_text

    def fail_receipt(path, *args, **kwargs):
        if path.name == "restore-result.json":
            raise OSError("synthetic")
        return write(path, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", fail_receipt)
    with pytest.raises(OSError, match="已回滚"):
        restore_backup(plan, {"records.json"}, home)
    assert original.read_bytes() == b'{"records":[]}'


def test_restore_rejects_tampered_content_before_writes(tmp_path):
    archive = _valid_archive(tmp_path)
    tampered = tmp_path / "tampered.zip"
    with ZipFile(archive) as source, ZipFile(tampered, "w", compression=ZIP_DEFLATED) as target:
        for info in source.infolist():
            target.writestr(info.filename, b'{"theme":"dark"}' if info.filename == "settings.json" else source.read(info.filename))
    with pytest.raises(RestoreValidationError, match="摘要"):
        inspect_backup(tampered)


def test_restore_rejects_traversal_and_unknown_files(tmp_path):
    archive = tmp_path / "malicious.zip"
    _write(archive, {"../settings.json": b"{}", "backup-manifest.json": _manifest()})
    with pytest.raises(RestoreValidationError):
        inspect_backup(archive)


def test_restore_refuses_symlink_target(tmp_path):
    archive = _valid_archive(tmp_path)
    plan = inspect_backup(archive)
    root = tmp_path / "home"
    root.mkdir()
    outside = tmp_path / "outside.json"
    outside.write_text('{"theme":"dark"}', encoding="utf-8")
    try:
        (root / "settings.json").symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("当前环境不能创建符号链接")
    with pytest.raises(RestoreValidationError):
        restore_backup(plan, {"settings.json"}, root)
    assert outside.read_text(encoding="utf-8") == '{"theme":"dark"}'


def test_restore_rolls_back_after_write_failure(tmp_path, monkeypatch):
    archive = _valid_archive(tmp_path)
    plan = inspect_backup(archive)
    root = tmp_path / "home"
    root.mkdir()
    (root / "settings.json").write_text('{"theme":"dark"}', encoding="utf-8")
    (root / "records.json").write_text('{"version":2,"records":[]}', encoding="utf-8")
    import adofai_publisher.data_restore as module
    original = module._write_atomic
    attempts = {"records": 0}
    def fail_records(target, payload):
        if target == root / "records.json":
            attempts["records"] += 1
            if attempts["records"] == 1:
                raise OSError("synthetic write failure")
        return original(target, payload)
    monkeypatch.setattr(module, "_write_atomic", fail_records)
    with pytest.raises(OSError, match="已回滚"):
        restore_backup(plan, {"settings.json", "records.json"}, root)
    assert not list(root.glob("*.restore-tmp"))
    assert json.loads((root / "settings.json").read_text(encoding="utf-8"))["theme"] == "dark"
    assert (root / "records.json").read_text(encoding="utf-8") == '{"version":2,"records":[]}'


def test_restore_reports_rollback_failure_and_keeps_safety_copy(tmp_path, monkeypatch):
    archive = _valid_archive(tmp_path)
    plan = inspect_backup(archive)
    root = tmp_path / "home"
    root.mkdir()
    (root / "settings.json").write_text('{"theme":"dark"}', encoding="utf-8")
    (root / "records.json").write_text('{"version":2,"records":[]}', encoding="utf-8")
    import adofai_publisher.data_restore as module
    original = module._write_atomic
    attempts = {"records": 0}
    def fail_records(target, payload):
        if target == root / "records.json":
            attempts["records"] += 1
            raise OSError("synthetic write failure")
        return original(target, payload)
    monkeypatch.setattr(module, "_write_atomic", fail_records)
    with pytest.raises(OSError, match="未能回滚"):
        restore_backup(plan, {"settings.json", "records.json"}, root)
    assert json.loads((root / "settings.json").read_text(encoding="utf-8"))["theme"] == "dark"
    backups = list((root / "restore_backups").glob("*/records.json"))
    assert backups and backups[0].read_text(encoding="utf-8") == '{"version":2,"records":[]}'


def test_restore_requires_selection_and_complete_manifest(tmp_path):
    archive = _valid_archive(tmp_path)
    plan = inspect_backup(archive)
    with pytest.raises(RestoreValidationError):
        restore_backup(plan, set(), tmp_path)
    extra = tmp_path / "extra.zip"
    with ZipFile(archive) as source, ZipFile(extra, "w", compression=ZIP_DEFLATED) as target:
        for info in source.infolist():
            target.writestr(info, source.read(info))
        target.writestr("browser_profile/Cookies", "do-not-restore")
    with pytest.raises(RestoreValidationError, match="不支持"):
        inspect_backup(extra)
