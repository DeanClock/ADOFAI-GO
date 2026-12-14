import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from adofai_publisher.config import Settings
from adofai_publisher.continuation import build_continuations
from adofai_publisher.data_backup import export_backup
from adofai_publisher.data_restore import inspect_backup
from adofai_publisher.download_tasks import DownloadQueue, load_queue, save_queue
from adofai_publisher.models import Draft, LevelInfo
from adofai_publisher.ui.main_window import MainWindow
from adofai_publisher.wizard_state import draft_to_record, load_draft


@pytest.fixture
def window(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    app = QApplication.instance() or QApplication([])
    settings = Settings(tmp_path / "settings.json")
    settings.set("auto_check_updates", False)
    settings.set("restore_last_draft", True)
    win = MainWindow(settings)
    yield win
    win.close()
    win.deleteLater()
    app.processEvents()


def test_restore_replaces_old_queue_even_after_next_save(window, tmp_path):
    window._download_queue.add(LevelInfo(tuf_id=1, song="旧"))
    window._save_download_queue()
    queue = DownloadQueue()
    new = queue.add(LevelInfo(tuf_id=2, song="新"))
    source = tmp_path / "source"
    assert save_queue(queue, source / "download_queue.json")
    plan = inspect_backup(export_backup(tmp_path / "queue.zip", source))
    ok, detail = window._restore_user_data(plan, {"download_queue.json"})
    assert ok, detail
    assert [t.task_id for t in window._download_queue.tasks()] == [new.task_id]
    window._save_download_queue()
    assert [t.task_id for t in load_queue().tasks()] == [new.task_id]
    assert not window._download_queue.active_tasks()


@pytest.mark.parametrize("action", ["Cancel", "Save", "Discard", "failure"])
def test_switch_history_protects_current_draft(window, monkeypatch, action):
    target = window.db.add(draft_to_record(Draft(title="B"), ""))
    window.workspace.load_draft(Draft(title="A", speed=1.25, feeling_rating="G12"))
    window._on_draft_changed()
    assert window._persist_draft()
    if action == "failure":
        def denied():
            raise PermissionError("synthetic")
        monkeypatch.setattr(window.db, "save", denied)
    def choose(box):
        assert box.defaultButton().text() == box.escapeButton().text() == "取消"
        label = {"Cancel": "取消", "Discard": "放弃并载入"}.get(action, "另存并载入")
        next(b for b in box.buttons() if b.text() == label).click()
    monkeypatch.setattr(QMessageBox, "exec", choose)
    entry = next(e for e in window._build_home_continuations(window.db.all())
                 if e.record_id == target["id"])
    window._open_continuation_item(entry)
    window._save_timer.timeout.emit()
    expected = "A" if action in ("Cancel", "failure") else "B"
    assert window.draft.title == load_draft().title == expected
    assert window._current_history_id == (target["id"] if expected == "B" else "")
    copies = [r for r in window.db.all() if r["title"] == "A"]
    assert len(copies) == int(action == "Save")
    if copies:
        assert copies[0]["speed"] == 1.25 and copies[0]["feeling_rating"] == "G12"


def test_history_roundtrip_and_legacy_defaults(window):
    record = window.db.add(draft_to_record(Draft(title="B", speed=1.25, feeling_rating="G12"), ""))
    window._load_record(record)
    restored = window.workspace.collect()
    assert (restored.speed, restored.feeling_rating) == (1.25, "G12")
    legacy = window._draft_from_record({"title": "旧"})
    assert (legacy.speed, legacy.feeling_rating) == (1.0, "")


@pytest.mark.parametrize("mode", ["dual", "bili_only"])
def test_missing_bv_is_not_an_upload_prompt(window, mode):
    window.settings.set("publish_mode", mode)
    window.publish_panel.set_publish_mode(mode)
    window.draft.title = "已投"
    window.draft.bvid = "BVoldsynthet"
    window._on_upload_finished({"submitted": True, "bvid": ""})
    assert not window.draft.bvid
    assert "待补 BV" in window.publish_panel.bili_status.text()
    assert "稿件管理" in window.publish_panel.next_step_label.text()
    for draft, records in [(window.draft, []), (None, window.db.all())]:
        items = build_continuations(draft, records, [], publish_mode=mode)
        assert len(items) == 1 and "待补 BV" in items[0].status
    window._on_bvid_committed("BV1xx411c7mD")
    items = build_continuations(None, window.db.all(), [])
    assert len(items) == int(mode == "dual")


def test_edit_away_from_home_defers_list_build(window, monkeypatch):
    window._navigate("workspace")
    calls = []
    monkeypatch.setattr(window, "_build_home_continuations", lambda rows: calls.append(1) or [])
    window.workspace.title_input.setText("更新")
    window._on_draft_changed()
    assert not calls
    window._navigate("home")
    assert calls == [1]
