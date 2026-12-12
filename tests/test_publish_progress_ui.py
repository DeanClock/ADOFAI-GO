import pytest
from PySide6.QtWidgets import QApplication

from adofai_publisher.config import Settings
from adofai_publisher.models import Draft
from adofai_publisher.ui.pages import PublishPanel


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _panel(tmp_path, app) -> PublishPanel:
    panel = PublishPanel(Settings(tmp_path / "settings.json"))
    panel.show()
    app.processEvents()
    return panel


def test_publish_panel_shows_recoverable_next_step(tmp_path, app):
    panel = _panel(tmp_path, app)
    try:
        assert "上传到 B 站" in panel.next_step_label.text()

        draft = Draft(bvid="BV1xx411c7mD")
        panel.set_draft(draft)
        assert "提交 TUF 记录" in panel.next_step_label.text()

        panel.set_tuf_ok("71967")
        assert "刷新审核状态" in panel.next_step_label.text()
        assert draft.tuf_record_id == "71967"

        panel.set_review("pending", "2026-12-12 09:00")
        assert "等待 TUF 审核" in panel.next_step_label.text()
        assert draft.review_status == "pending"

        panel.set_review("approved", "2026-12-12 09:05")
        assert panel.next_step_label.text().startswith("已完成：")
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()


def test_publish_panel_next_step_tracks_mode_and_busy(tmp_path, app):
    panel = _panel(tmp_path, app)
    try:
        panel.set_publish_mode("bili_only")
        panel.set_draft(Draft(bvid="BV1xx411c7mD"))
        assert panel.next_step_label.text().startswith("已完成：")

        panel.set_busy(True, "上传 B 站")
        assert "正在上传 B 站" in panel.next_step_label.text()
        panel.set_busy(False)
        assert panel.next_step_label.text().startswith("已完成：")
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()
