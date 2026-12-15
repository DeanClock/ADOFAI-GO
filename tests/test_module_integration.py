import pytest
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from adofai_publisher.config import Settings
from adofai_publisher.modules import DEFAULT_ACTIONS, MODULES, ModuleManager
from adofai_publisher.ui.main_window import MainWindow
from adofai_publisher.ui.module_control import choose_initial_modules, ModuleDialog


@pytest.fixture
def profile(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    app = QApplication.instance() or QApplication([])
    settings = Settings(tmp_path / "settings.json")
    settings.update({"auto_check_updates": False, "game_hotkey_enabled": False,
                     "reduce_motion": True, "umm_game_dir": str(tmp_path)})
    yield settings
    app.processEvents()


def test_first_choice_before_window(profile, monkeypatch):
    def choose(dialog):
        dialog._choose_preset("轻量游玩")
        dialog.accept()
        return dialog.result()

    monkeypatch.setattr(ModuleDialog, "exec", choose)
    assert choose_initial_modules(profile)
    assert ModuleManager(Settings(profile.path)).enabled == {"local"}
    monkeypatch.setattr(ModuleDialog, "exec", lambda *_: pytest.fail("重复引导"))
    assert choose_initial_modules(profile)


def test_legacy_and_lazy_pages(profile):
    profile.path.write_text("{}", encoding="utf8")
    assert choose_initial_modules(profile)
    win = MainWindow(profile)
    try:
        assert win.modules.enabled == MODULES.keys()
        assert win._preview_page is win._umm_page is None
        win.open_page("preview")
        assert win.stack.currentWidget() is win.preview
        win._change_modules(set(), DEFAULT_ACTIONS)
        assert win.stack.currentWidget() is win.home
        assert {k for k, b in win.nav_buttons.items() if not b.isHidden()} == {"home", "settings"}
        win._change_modules({"create", "mods"}, DEFAULT_ACTIONS)
        win.open_page("umm")
        assert win.stack.currentWidget() is win.umm
        assert win.umm.launch_button.isHidden()
        win.open_page("preview")
        assert win.preview.publish_button.isHidden()
        assert win.modules.actions == DEFAULT_ACTIONS
    finally:
        win.close()


def test_disabled_services_stay_off(profile, monkeypatch):
    ModuleManager(profile).apply({"local"}, DEFAULT_ACTIONS)
    monkeypatch.delenv("ADOFAI_NO_AUTOLOGIN")
    monkeypatch.setattr(MainWindow, "_start_worker", lambda *a, **k: pytest.fail("停用后启动任务"))
    win = MainWindow(profile)
    try:
        win.open_page("library")
        win._shortcut_publish()
        win._login()
        win._check_login()
        win._resume_download_queue()
        QTest.qWait(500)
        assert not win._jobs and win._accounts.isHidden()
        assert not win._save_timer.isActive()
    finally:
        win.close()


def test_wait_for_thread_exit(profile, monkeypatch):
    win = MainWindow(profile)
    thread = type("Thread", (), {"isRunning": lambda self: self.active, "active": True})()
    worker = type("LevelScanWorker", (), {"cancel": lambda self: setattr(self, "stopping", True)})()
    win._jobs[thread] = worker
    try:
        monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)
        win._change_modules(set(), DEFAULT_ACTIONS)
        assert worker.stopping and win.modules.enabled
        thread.active = False
        QTest.qWait(240)
        assert not win.modules.enabled
        win._change_modules({"publish", "create"}, DEFAULT_ACTIONS)
        thread.active = True
        win._jobs[thread] = type("BiliUploadWorker", (), {})()
        win._change_modules(set(), DEFAULT_ACTIONS)
        assert win.modules.is_enabled("publish")
    finally:
        win._jobs.clear()
        win.close()
