import json
from datetime import datetime
from pathlib import Path
from zipfile import ZipFile

import pytest

from adofai_publisher.data_backup import backup_items, export_backup, preview_backup


def _seed(root: Path) -> None:
    (root / "settings.json").write_text(json.dumps({
        "theme": "light", "obs_password": "synthetic-password",
        "adofaitools_token": "synthetic-token", "pending_update": {"path": "synthetic.exe"},
        "browser_channel": "chrome",
    }), encoding="utf-8")
    (root / "draft.json").write_text(json.dumps({
        "title": "合成投稿", "video_path": str(root / "synthetic.mp4"),
        "level": {"tuf_id": 900001, "song": "合成谱面", "session_marker": "exclude"},
    }), encoding="utf-8")
    (root / "records.json").write_text(json.dumps({
        "version": 2, "records": [{"id": "synthetic", "song": "合成谱面", "access_token": "exclude"}],
    }), encoding="utf-8")
    (root / "level_library.json").write_text(json.dumps({
        "version": 1, "schema_version": 5, "collections": [], "entries": {},
    }), encoding="utf-8")
    (root / "download_queue.json").write_text(json.dumps({
        "version": 1, "tasks": [], "order": [], "max_active": 2,
    }), encoding="utf-8")
    history = root / "organize_history"
    history.mkdir()
    (history / "organize-synthetic.json").write_text('{"version": 3, "mode": "organize", "status": "applied", "items": [{"status": "pending"}]}', encoding="utf-8")
    (history / "notes.txt").write_text("not a manifest", encoding="utf-8")
    (root / "adofaitools_token.json").write_text('{"token":"do-not-export"}', encoding="utf-8")
    (root / "browser_profile").mkdir()
    (root / "browser_profile" / "Cookies").write_text("do-not-export", encoding="utf-8")


def test_backup_preview_lists_only_supported_regular_json(tmp_path):
    _seed(tmp_path)
    (tmp_path / "level_library.json").unlink()
    preview = preview_backup(tmp_path)
    assert preview["count"] == 5
    assert "level_library.json" not in preview["names"]
    assert "adofaitools_token.json" not in preview["names"]
    assert preview["size"] > 0


def test_backup_export_redacts_sensitive_fields_and_verifies_zip(tmp_path):
    _seed(tmp_path)
    destination = export_backup(tmp_path / "personal-backup.zip", tmp_path)
    with ZipFile(destination) as archive:
        assert archive.testzip() is None
        assert "browser_profile/Cookies" not in archive.namelist()
        assert "adofaitools_token.json" not in archive.namelist()
        settings = json.loads(archive.read("settings.json"))
        assert settings["theme"] == "light"
        assert settings["obs_password"] == {"backup_excluded": True}
        assert settings["adofaitools_token"] == {"backup_excluded": True}
        assert settings["pending_update"] == {"backup_excluded": True}
        assert settings["browser_channel"] == "chrome"
        manifest = json.loads(archive.read("backup-manifest.json"))
        assert manifest["format"] == "adofai-go-data-backup"
        assert len(manifest["files"]) == 6
        assert manifest["restore"].startswith("本备份仅供人工核对")
        draft = json.loads(archive.read("draft.json"))
        assert "session_marker" not in draft["level"]
        assert "access_token" not in json.loads(archive.read("records.json"))["records"][0]
        history = json.loads(archive.read("organize_history/organize-synthetic.json"))
        assert history["status"] == "archived"
        assert history["items"][0]["status"] == "archived"
        assert "不是已确认可执行的撤销计划" in history["backup_note"]
    assert b"synthetic-password" not in destination.read_bytes()
    assert b"synthetic-token" not in destination.read_bytes()
    assert b"synthetic-cookie" not in destination.read_bytes()


def test_backup_export_never_overwrites_existing_file(tmp_path):
    _seed(tmp_path)
    destination = tmp_path / "keep.zip"
    destination.write_bytes(b"existing backup")
    with pytest.raises(Exception, match="未覆盖"):
        export_backup(destination, tmp_path)
    assert destination.read_bytes() == b"existing backup"


def test_backup_export_does_not_follow_symlink(tmp_path):
    _seed(tmp_path)
    outside = tmp_path.parent / "outside-settings.json"
    outside.write_text('{"private":"outside"}', encoding="utf-8")
    source = tmp_path / "settings.json"
    source.unlink()
    try:
        source.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("当前环境不能创建符号链接")
    assert all(item.target != "settings.json" for item in backup_items(tmp_path))
    with ZipFile(export_backup(tmp_path / "safe.zip", tmp_path)) as archive:
        assert "settings.json" not in archive.namelist()


def test_backup_export_rejects_bad_json_without_leaving_destination(tmp_path):
    _seed(tmp_path)
    (tmp_path / "settings.json").write_text("not json", encoding="utf-8")
    destination = tmp_path / "rejected.zip"
    with ZipFile(export_backup(destination, tmp_path)) as archive:
        assert "settings.json" not in archive.namelist()
        assert json.loads(archive.read("backup-manifest.json"))["complete"] is False


def test_backup_export_requires_zip_suffix(tmp_path):
    with pytest.raises(Exception, match=".zip"):
        export_backup(tmp_path / "backup.txt", tmp_path)


def test_backup_export_records_skipped_unknown_format(tmp_path):
    _seed(tmp_path)
    (tmp_path / "draft.json").write_text('{"judgements": "future-invalid"}', encoding="utf-8")
    destination = export_backup(tmp_path / "partial.zip", tmp_path)
    with ZipFile(destination) as archive:
        assert "draft.json" not in archive.namelist()
        skipped = json.loads(archive.read("backup-manifest.json"))["skipped"]
    assert skipped[0]["path"] == "draft.json"


def test_backup_export_rejects_unknown_settings_field(tmp_path):
    _seed(tmp_path)
    (tmp_path / "settings.json").write_text('{"unknown_future_token_field":"safe"}', encoding="utf-8")
    with ZipFile(export_backup(tmp_path / "partial-settings.zip", tmp_path)) as archive:
        assert "settings.json" not in archive.namelist()


def test_portable_directory_checks_without_windows_attributes(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from adofai_publisher import data_backup, data_restore

    folder = tmp_path / "nested"
    folder.mkdir()
    source = folder / "sample.json"
    source.write_text("{}", encoding="utf-8")
    original = type(folder).stat

    def portable_stat(path, **kwargs):
        info = original(path, **kwargs)
        return SimpleNamespace(st_mode=info.st_mode)

    with monkeypatch.context() as patch:
        for module in (data_backup, data_restore):
            patch.setattr(module, "os", SimpleNamespace(name="posix"))
        patch.setattr(type(folder), "stat", portable_stat)
        assert data_backup._safe_source(tmp_path, source)
        data_restore._safe_root(tmp_path)
