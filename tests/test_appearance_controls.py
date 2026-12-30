"""真实窗口、离线更新结果，UI 内容全部合成。"""
import pytest
from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QPlainTextEdit, QPushButton
from PySide6.QtTest import QTest

from adofai_publisher.config import Settings
from adofai_publisher.ui import theme, interactions
from adofai_publisher.ui.main_window import MainWindow


@pytest.fixture
def window(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    app = QApplication.instance() or QApplication([])
    settings = Settings(tmp_path / "settings.json")
    settings.update({"auto_check_updates": False, "restore_last_draft": False})
    w = MainWindow(settings)
    w.show()
    app.processEvents()
    yield w
    w.settings_page.discard_changes()
    w.close()
    w.deleteLater()
    app.processEvents()
    theme.apply_appearance({"theme": "dark"}, app)


def test_live_preview_discard_and_save(window, tmp_path, monkeypatch):
    window.open_page("settings", "appearance")
    page = window.settings_page
    path = tmp_path / "cover.png"
    img = QImage(400, 240, QImage.Format_RGB32)
    img.fill(Qt.red)
    assert img.save(str(path))
    page.background_path_input.setText(str(path))
    page.theme_combo.setCurrentIndex(page.theme_combo.findData("light"))
    page._set_accent("#002244")
    page.blur_spin.setValue(50)
    page.mask_spin.setValue(22)
    page.motion_combo.setCurrentIndex(2)
    QTest.qWait(350)
    assert theme.active_theme() == "light"
    assert theme.tokens().clay == "#002244"
    assert theme.tokens().on_accent == "#ffffff"
    assert window.settings.get("accent_color") == ""
    assert 0 < window.background._soft.width() < 400
    assert window.background._appearance["background_mask"] == 22
    assert window.background._appearance["background_motion"] == "meteor"
    page.discard_changes()
    QTest.qWait(250)
    assert not page.is_dirty() and window._appearance_preview is None
    assert theme.tokens().clay != "#002244"
    assert window.background._soft.isNull()
    page._set_accent("#efffea")
    page.motion_combo.setCurrentIndex(3)
    page.reduce_motion_check.setChecked(True)
    monkeypatch.setattr(interactions, "animations_enabled", lambda: True)
    assert page.save()
    assert not page._live_timer.isActive()
    assert theme.tokens().on_accent == "#000000"
    assert not window.background._timer.isActive()
    assert window.settings.get("background_motion") == "orbit"
    assert window.settings.get("accent_color") == "#efffea"


def test_control_center_and_announcement(window, tmp_path, monkeypatch):
    controls = window.home_controls
    assert not controls.announcement.isEnabled()
    controls.themes.actions()[1].trigger()
    assert window.settings.get("theme") == "light"
    assert theme.active_theme() == "light"
    controls.reduced.trigger()
    assert window.settings.get("reduce_motion")
    result = dict(has_update=True, latest="v9.0", body="<b>local</b>")
    window._on_update_checked(result)
    assert "未读" in controls.announcement.text()
    seen = []

    def mark():
        dialog = QApplication.activeModalWidget()
        seen.append(dialog.findChild(QPlainTextEdit).toPlainText())
        next(b for b in dialog.findChildren(QPushButton) if b.text()=="标为已读").click()

    QTimer.singleShot(0, mark)
    controls.announcement.trigger()
    assert seen == [result["body"]]
    assert Settings(tmp_path / "settings.json").get("read_announcement") == controls.marker
    controls.update_notice(result)
    assert "未读" not in controls.announcement.text()
    controls.update_notice(dict(result, body="修订说明"))
    assert "未读" in controls.announcement.text()
    monkeypatch.setattr(window.settings, "save", lambda: (_ for _ in ()).throw(OSError()))
    controls.themes.actions()[0].trigger()
    assert window.settings.get("theme") == "light"
    assert controls.themes.actions()[1].isChecked()


@pytest.mark.parametrize("scale", [100, 125])
@pytest.mark.parametrize("mode", ["dark", "light"])
def test_home_controls_and_motion(window, monkeypatch, scale, mode):
    monkeypatch.setattr(interactions, "animations_enabled", lambda: True)
    window.open_page("home")
    for size, sky in [((1280, 860), "stars"), ((960, 640), "meteor"), ((1280, 860), "orbit")]:
        window.resize(*size)
        window._preview_appearance({"theme":mode, "text_scale":scale, "background_motion":sky})
        QApplication.processEvents()
        button = window.home.controls_button
        assert button.isVisible() and button.width() >= button.minimumSizeHint().width()
        assert not button.geometry().intersects(window.home.modules_button.geometry())
        assert window.background._timer.isActive()
        assert not window.background.grab().isNull()
    window._cancel_appearance_preview()
    assert not window.background._timer.isActive()
