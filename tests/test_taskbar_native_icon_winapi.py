from __future__ import annotations

import pytest
from PySide6.QtCore import QEvent
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import QApplication

from adofai_publisher.config import Settings
from adofai_publisher.resources import icon_path
from adofai_publisher.ui.main_window import MainWindow


@pytest.mark.parametrize("icon_size", (16, 32))
def test_main_window_propagates_qt_icons_across_show_hide(
    tmp_path, monkeypatch, icon_size
):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path / "profile"))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    original_app_icon = app.windowIcon()
    fallback = QPixmap(icon_size, icon_size)
    fallback.fill(QColor("magenta"))
    app.setWindowIcon(QIcon(fallback))
    settings = Settings(tmp_path / "profile" / "settings.json")
    settings.set("auto_check_updates", False)
    window = MainWindow(settings)
    expected = QIcon(str(icon_path())).pixmap(icon_size, icon_size).toImage()
    try:
        assert not expected.isNull()
        assert not window.isVisible()
        assert window.windowHandle() is None
        assert window.windowIcon().pixmap(icon_size, icon_size).toImage() == expected

        window.show()
        app.processEvents()

        assert window.windowHandle() is not None
        assert window.windowHandle().icon().pixmap(icon_size, icon_size).toImage() == expected
        assert app.windowIcon().pixmap(icon_size, icon_size).toImage() == fallback.toImage()

        window.hide()
        window.setWindowIcon(QIcon())
        assert window.windowIcon().isNull()
        window.show()
        app.processEvents()
        assert window.windowIcon().pixmap(icon_size, icon_size).toImage() == expected
        assert window.windowHandle().icon().pixmap(icon_size, icon_size).toImage() == expected
        assert app.windowIcon().pixmap(icon_size, icon_size).toImage() == fallback.toImage()
    finally:
        window.hide()
        window.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        app.setWindowIcon(original_app_icon)
