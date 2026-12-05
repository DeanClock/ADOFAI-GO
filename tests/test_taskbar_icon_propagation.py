from __future__ import annotations

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from adofai_publisher.config import Settings
from adofai_publisher.resources import icon_path
from adofai_publisher.ui.main_window import MainWindow


def test_main_window_reapplies_icon_after_native_window_creation(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    app = QApplication.instance() or QApplication([])
    window = MainWindow(Settings(tmp_path / "settings.json"))
    try:
        window.setWindowIcon(QIcon())
        assert window.windowIcon().isNull()

        window.show()
        app.processEvents()

        expected = QIcon(str(icon_path()))
        actual = window.windowIcon().pixmap(32, 32).toImage()
        native = window.windowHandle().icon().pixmap(32, 32).toImage()
        assert not expected.isNull()
        assert not actual.isNull()
        assert actual == expected.pixmap(32, 32).toImage()
        assert native == expected.pixmap(32, 32).toImage()
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()
