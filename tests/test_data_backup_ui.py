import json
import os
import adofai_publisher.ui.pages as pages_module
from zipfile import ZipFile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("ADOFAI_NO_AUTOLOGIN", "1")

from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox, QPlainTextEdit

from adofai_publisher.config import Settings
from adofai_publisher.ui.pages import SettingsPage


def _page(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    QApplication.instance() or QApplication([])
    return SettingsPage(Settings(tmp_path / "settings.json"))


def test_data_safety_tab_and_preview(tmp_path, monkeypatch):
    page = _page(tmp_path, monkeypatch)
    (tmp_path / "records.json").write_text('{"records":[]}', encoding="utf-8")
    messages = []
    monkeypatch.setattr(QMessageBox, "information", lambda *_args: messages.append(_args[-1]))
    assert page.show_tab("data")
    assert page.data_safety_card.isVisibleTo(page)
    assert not page.update_card.isVisibleTo(page)
    page.data_backup_preview_button.click()
    assert "1 个文件" in messages[-1]
    assert "个人资料" in messages[-1]


def test_export_requires_confirmation_and_never_overwrites(tmp_path, monkeypatch):
    page = _page(tmp_path, monkeypatch)
    (tmp_path / "settings.json").write_text(json.dumps({"obs_password": "synthetic"}), encoding="utf-8")
    monkeypatch.setattr(QMessageBox, "exec", lambda box: box.buttons()[0].click())
    target = tmp_path / "new-backup.zip"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_args: (str(target), "ZIP"))
    page._export_data_backup()
    with ZipFile(target) as archive:
        assert json.loads(archive.read("settings.json"))["obs_password"] == {"backup_excluded": True}
    target.write_bytes(b"existing")
    page._export_data_backup()
    assert target.read_bytes() == b"existing"


def test_export_cancel_does_not_write(tmp_path, monkeypatch):
    page = _page(tmp_path, monkeypatch)
    monkeypatch.setattr(QMessageBox, "exec", lambda box: None)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_args: (_ for _ in ()).throw(AssertionError("取消后不应选择文件")))
    page._export_data_backup()
    assert not list(tmp_path.glob("*.zip"))


def test_main_window_restore_refreshes_library_and_preserves_sensitive_settings(tmp_path, monkeypatch):
    from adofai_publisher.data_backup import export_backup
    from adofai_publisher.data_restore import inspect_backup
    from adofai_publisher.ui.main_window import MainWindow
    QApplication.instance() or QApplication([])
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    settings = Settings(tmp_path / "settings.json")
    settings.update({"obs_password": "{{SECRET_uxsnnqas}}", "adofaitools_token": "{{SECRET_uxsnnqas}}"})
    settings.save()
    (tmp_path / "level_library.json").write_text('{"version":1,"schema_version":4,"collections":[],"entries":{}}', encoding="utf-8")
    archive = export_backup(tmp_path / "backup.zip", tmp_path)
    plan = inspect_backup(archive)
    window = MainWindow(settings)
    ok, message = window._restore_user_data(plan, {"settings.json", "level_library.json"})
    assert ok, message
    assert window.settings.get("obs_password") == "{{SECRET_uxsnnqas}}"
    assert window.settings.get("adofaitools_token") == "{{SECRET_uxsnnqas}}"
    assert window.library_db.all() == []
    assert "恢复前数据保存在" in message
    window.close()


def test_diagnostics_preview_and_export_via_page(tmp_path, monkeypatch):
    page = _page(tmp_path, monkeypatch)
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "app.log").write_text("C:\\Users\\Private\\chart.adofai token={{SECRET_kjrywymc}}", encoding="utf-8")
    target = tmp_path / "diagnostic.zip"
    seen = []
    monkeypatch.setattr(pages_module.QDialog, "exec", lambda dialog: seen.append(dialog) or 1)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_args: (str(target), "ZIP"))
    page._export_diagnostics()
    preview = seen[0].findChild(QPlainTextEdit).toPlainText()
    assert "路径已脱敏" in preview
    assert "Private" not in preview
    with ZipFile(target) as archive:
        text = archive.read("logs/app.log").decode("utf-8")
        assert "Private" not in text
        assert "{{SECRET_kjrywymc}}" not in text


def test_restore_dialog_defaults_to_no_selection_and_cancel_does_not_write(tmp_path, monkeypatch):
    from adofai_publisher.data_backup import export_backup
    page = _page(tmp_path, monkeypatch)
    (tmp_path / "settings.json").write_text('{"theme":"dark"}', encoding="utf-8")
    archive = export_backup(tmp_path / "backup.zip", tmp_path)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_args: (str(archive), "ZIP"))
    dialogs = []
    monkeypatch.setattr(pages_module.QDialog, "exec", lambda dialog: dialogs.append(dialog) or 0)
    page.restore_data_callback = lambda *_args: (_ for _ in ()).throw(AssertionError("取消不能恢复"))
    page._restore_data_backup()
    checks = dialogs[0].findChildren(type(page.restore_draft))
    assert checks and all(not check.isChecked() for check in checks)
    assert not (tmp_path / "restore_backups").exists()
