import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from adofai_publisher.config import Settings
from adofai_publisher.ui.pages import SettingsPage
from adofai_publisher.ui.theme import apply_appearance


@pytest.fixture
def page(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    page = SettingsPage(Settings(tmp_path / "settings.json"))
    page.set_modules({"create", "publish", "online", "local"})
    page.show()
    page.activateWindow()
    app.processEvents()
    yield page
    page.close()
    page.deleteLater()
    apply_appearance({"theme": "dark", "text_scale": 100}, app)


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("scale", [100, 125])
def test_search_jump_keyboard_and_click(page, theme, scale):
    app = QApplication.instance()
    apply_appearance({"theme": theme, "text_scale": scale}, app)
    field = page.search_input
    for size in [(1280, 860), (960, 640), (1280, 860)]:
        page.resize(*size)
        page.set_obs_advanced_visible(False)
        page.focus_search()
        field.setText("OBS 端口")
        app.processEvents()
        results = field.results
        assert results.isVisible() and results.count() == 1
        assert page.rect().contains(results.geometry())
        QTest.keyClick(field, Qt.Key_Return)
        app.processEvents()
        assert not results.isVisible() and page.current_tab == "obs"
        assert page.obs_port_input.hasFocus()
        assert page.obs_advanced_panel.isVisible()
        assert page.obs_port_input.visibleRegion().boundingRect() == page.obs_port_input.rect()
        assert field.highlight.isVisible()
        assert field.highlight.timer.interval() == 3000
        assert field.highlight.width() > page.obs_port_input.width()
        assert field.highlight.testAttribute(Qt.WA_TransparentForMouseEvents)
        page.focus_search()
        field.setText("备份")
        app.processEvents()
        index = next(i for i in range(results.count()) if "导出数据备份" in results.item(i).text())
        QTest.mouseClick(results.viewport(), Qt.LeftButton, pos=results.visualItemRect(results.item(index)).center())
        app.processEvents()
        assert page.current_tab == "data" and page.data_backup_export_button.hasFocus()
        assert field.highlight.target is page.data_backup_export_button
        page.show_tab("appearance")
        assert field.highlight.isHidden() and not field.highlight.timer.isActive()
        assert not page.is_dirty()
        assert page._scroll_area.horizontalScrollBar().maximum() == 0


def test_search_does_not_read_values_or_invoke_disabled_actions(page):
    page.obs_password_input.setText("synthetic-not-indexed")
    page.set_modules({"local"})
    field = page.search_input
    page.focus_search()
    field.setText("synthetic-not-indexed")
    assert "未找到" in field.results.item(0).text()
    QTest.keyClick(field, Qt.Key_Escape)
    assert not field.results.isVisible()
    for text in ["OBS 端口", "谱面命名模板", "浏览器配置"]:
        field.setText(text)
        assert "需启用" in field.results.item(0).text()
        QTest.keyClick(field, Qt.Key_Return)
        assert page.current_tab == "appearance" and page.modules_button.hasFocus()
        page.focus_search()
    assert page.obs_password_input.text() == "synthetic-not-indexed"
    assert page.is_dirty()


def test_long_results_scroll_and_escape(page):
    page.focus_search()
    field = page.search_input
    field.setText("设置")
    QApplication.processEvents()
    assert field.results.count() > 20
    for _ in range(field.results.count()):
        QTest.keyClick(field, Qt.Key_Down)
    assert field.results.currentRow() == field.results.count() - 1
    assert field.results.verticalScrollBar().value() > 0
    QTest.keyClick(field, Qt.Key_Escape)
    assert field.hasFocus() and not field.results.isVisible()
    assert not page.is_dirty()
