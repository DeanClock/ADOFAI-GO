import hashlib
import json
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from PySide6.QtWidgets import QApplication

from adofai_publisher.config import Settings
from adofai_publisher.data_backup import export_backup
from adofai_publisher.data_restore import RestoreValidationError, inspect_backup
from adofai_publisher.ui.main_window import MainWindow


def test_existing_settings_temp_is_never_removed(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from adofai_publisher import config

    settings = Settings(tmp_path / 'settings.json')
    existing = tmp_path / 'settings.json.collision.tmp'
    existing.write_bytes(b'existing')
    monkeypatch.setattr(config, 'uuid', SimpleNamespace(uuid4=lambda: SimpleNamespace(hex='collision')))
    with pytest.raises(FileExistsError):
        settings.save()
    assert existing.read_bytes() == b'existing'


def test_invalid_settings_are_skipped_on_export_and_rejected_in_old_backup(tmp_path):
    bad = b'{"default_tags":42}'
    (tmp_path / "settings.json").write_bytes(bad)
    (tmp_path / "records.json").write_bytes(b'[]')
    with ZipFile(export_backup(tmp_path / 'new.zip', tmp_path)) as archive:
        assert 'settings.json' not in archive.namelist()
        assert 'records.json' in archive.namelist()
        manifest = json.loads(archive.read('backup-manifest.json'))
    manifest['files'] = [{'path': 'settings.json', 'bytes': len(bad),
                          'sha256': hashlib.sha256(bad).hexdigest()}]
    with ZipFile(tmp_path / 'old.zip', 'w', ZIP_DEFLATED) as archive:
        archive.writestr('settings.json', bad)
        archive.writestr('backup-manifest.json', json.dumps(manifest))
    with pytest.raises(RestoreValidationError, match='设置'):
        inspect_backup(tmp_path / 'old.zip')


def test_reload_failure_restores_all_selected_files_and_runtime(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setenv('ADOFAI_TUF_HOME', str(tmp_path))
    source = tmp_path / 'source'
    source.mkdir()
    (source / 'settings.json').write_bytes(b'{"theme":"light"}')
    (source / 'download_queue.json').write_bytes(b'{"version":1,"tasks":[]}')
    plan = inspect_backup(export_backup(tmp_path / 'new.zip', source))
    settings = Settings(tmp_path / 'settings.json')
    settings.update({'auto_check_updates': False, 'theme': 'dark', 'obs_password': 'local-only'})
    settings.save()
    window = MainWindow(settings)
    queue = window._download_queue
    original = settings.path.read_bytes()
    seen = []
    load = window.settings_page.load

    def fail_once():
        load()
        seen.append(window.settings_page.settings.get('theme'))
        if len(seen) == 1:
            raise RuntimeError('synthetic reload failure')

    monkeypatch.setattr(window.settings_page, 'load', fail_once)
    ok, message = window._restore_user_data(plan, {'settings.json', 'download_queue.json'})
    assert not ok and '回滚' in message
    assert settings.path.read_bytes() == original
    assert next(tmp_path.glob('restore_backups/*/settings.json')).read_bytes() == original
    assert not (tmp_path / 'download_queue.json').exists()
    assert window._download_queue is queue
    assert window.settings is window.settings_page.settings is settings
    assert seen == ['light', 'dark']
    assert settings.get('obs_password') == 'local-only'
    window.deleteLater()
