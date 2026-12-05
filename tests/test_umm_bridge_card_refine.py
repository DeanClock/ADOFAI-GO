"""定向回归：Bridge 卡片顺序、紧凑布局与模组卡片标题。"""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect
from PySide6.QtWidgets import QApplication, QBoxLayout, QLabel
import pytest

from adofai_publisher.config import Settings
from adofai_publisher.ui.theme import apply_appearance
from adofai_publisher.ui.umm_page import UmmPage


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path / "isolated-tuf"))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    application = QApplication.instance() or QApplication([])
    apply_appearance({"theme": "dark", "text_scale": 100}, application)
    yield application
    apply_appearance({"theme": "dark", "text_scale": 100}, application)


def _new_page(app: QApplication, tmp_path, width: int = 1280) -> UmmPage:
    page = UmmPage(Settings(tmp_path / "settings.json"))
    page.resize(width, 900)
    page.show()
    app.processEvents()
    return page


def _widget_rect(widget, reference) -> QRect:
    return QRect(widget.mapTo(reference, QPoint()), widget.size())


def _card_title(card) -> str:
    labels = card.findChildren(QLabel)
    return next(label.text() for label in labels if label.objectName() == "CardTitle")


def test_bridge_card_precedes_installed_mods_and_uses_compact_spacing(
    app, tmp_path
):
    page = _new_page(app, tmp_path)
    local_content = page.stack.widget(0).widget()
    layout = local_content.layout()

    assert layout.indexOf(page.bridge_card) < layout.indexOf(page.mods_card)
    assert _card_title(page.bridge_card) == "ADOFAI GO Bridge"
    assert _card_title(page.mods_card) == "已安装模组"
    assert page.bridge_card.layout().spacing() == 6
    assert page.bridge_card.body.spacing() == 6
    assert page.bridge_row.direction() == QBoxLayout.Direction.LeftToRight
    assert page.bridge_actions.direction() == QBoxLayout.Direction.LeftToRight

    page.close()
    page.deleteLater()
    app.processEvents()


def test_bridge_status_details_stay_compact_on_wide_layout(
    app, tmp_path, monkeypatch
):
    status = {
        "status_text": "已安装",
        "status_level": "ok",
        "installed_version": "1.0.0",
        "expected_version": "1.0.0",
        "installed": True,
        "mod_dir": r"C:\SyntheticGame\Mods\ADOFAIGOBridge",
        "log_path": r"C:\SyntheticGame\bridge.log",
    }
    monkeypatch.setattr(
        "adofai_publisher.ui.umm_page.get_bridge_status", lambda _settings: status
    )
    page = _new_page(app, tmp_path)
    page._refresh_bridge_status()
    app.processEvents()

    status_rect = _widget_rect(page.bridge_status, page.bridge_card)
    version_rect = _widget_rect(page.bridge_version, page.bridge_card)
    refresh_rect = _widget_rect(page.bridge_refresh_button, page.bridge_card)
    card_rect = page.bridge_card.rect()
    detail = page.bridge_detail

    assert abs(status_rect.center().y() - refresh_rect.center().y()) <= 1
    assert abs(version_rect.center().y() - refresh_rect.center().y()) <= 1
    assert refresh_rect.left() - version_rect.right() <= page.bridge_row.spacing() + 1
    assert card_rect.right() - refresh_rect.right() > card_rect.width() // 2
    assert detail.text() == (
        r"安装目录：C:\SyntheticGame\Mods\ADOFAIGOBridge"
        r" · 日志：C:\SyntheticGame\bridge.log"
    )
    assert "\n" not in detail.text()
    assert detail.height() <= detail.fontMetrics().lineSpacing() + 6
    assert detail.toolTip() == detail.text()

    page.close()
    page.deleteLater()
    app.processEvents()


def test_bridge_rows_reflow_on_narrow_layout(app, tmp_path):
    page = _new_page(app, tmp_path, width=760)

    assert page.bridge_row.direction() == QBoxLayout.Direction.TopToBottom
    assert page.bridge_actions.direction() == QBoxLayout.Direction.TopToBottom
    card_rect = page.bridge_card.rect()
    for control in (
        page.bridge_status,
        page.bridge_version,
        page.bridge_refresh_button,
        page.bridge_install_button,
        page.bridge_log_button,
    ):
        assert card_rect.contains(_widget_rect(control, page.bridge_card))

    page.close()
    page.deleteLater()
    app.processEvents()
