"""Failure feedback and safe shutdown in the real synthetic main window."""
from __future__ import annotations

from copy import deepcopy
import json

import pytest
from PySide6.QtGui import QCloseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel

from adofai_publisher.config import Settings
from adofai_publisher.models import Draft, LevelInfo
from adofai_publisher.ui import main_window as ui


@pytest.fixture
def window(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    monkeypatch.setattr("requests.sessions.Session.request",
                        lambda *a, **k: pytest.fail("external network"))
    QApplication.instance() or QApplication([])
    settings = Settings(tmp_path / "settings.json")
    settings.set("auto_check_updates", False)
    return ui.MainWindow(settings)


def test_recovery_startup_explains_protection_without_mutating_sources(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    monkeypatch.setattr("requests.sessions.Session.request",
                        lambda *a, **k: pytest.fail("external network"))
    app = QApplication.instance() or QApplication([])
    draft = Draft(title="Synthetic damaged draft").to_dict()
    draft["speed"] = "broken"
    sources = {
        tmp_path / "draft.json": json.dumps(draft).encode(),
        tmp_path / "records.json": b'{"records":[',
        tmp_path / "level_library.json": b'{"entries":null}',
    }
    for path, data in sources.items():
        path.write_bytes(data)
    settings = Settings(tmp_path / "settings.json")
    settings.set("auto_check_updates", False)
    result = ui.MainWindow(settings)
    assert any("原文件已保护" in label.text() for label in result.status_line.findChildren(QLabel))
    assert result.db.recovery_error
    assert result.library_db.recovery_error
    assert {path: path.read_bytes() for path in sources} == sources
    result._save_timer.stop()


@pytest.mark.parametrize("operation", ["delete", "clear", "upload", "tuf", "bvid"])
def test_failed_history_write_does_not_escape_ui_or_claim_local_success(window, monkeypatch, operation):
    record = window.db.add({"title": "Synthetic retained record", "status": "draft"})
    window._current_history_id = record["id"]
    before = deepcopy(window.db.all())
    before_disk = window.db.path.read_bytes()
    notices = []
    statuses = []
    monkeypatch.setattr(window.toast, "show_message", lambda *args: notices.append(args))
    monkeypatch.setattr(window.status_line, "show_message", lambda *args: statuses.append(args[0]))

    def denied():
        raise PermissionError("synthetic full or read-only disk")

    monkeypatch.setattr(window.db, "save", denied)
    if operation == "delete":
        window._delete_record(record["id"])
    elif operation == "clear":
        window._clear_history()
    elif operation == "upload":
        assert window._save_upload_record("bili_only") is None
    elif operation == "tuf":
        window._on_tuf_finished({"record_id": "synthetic-record", "review": {}})
        assert window.draft.status == "submitted"
        assert "不要重复提交" in statuses[-1]
    else:
        window._on_bvid_committed("BV_SYNTHETIC_ONLY")
    assert window.db.all() == before
    assert window.db.path.read_bytes() == before_disk
    assert window._current_history_id == record["id"]
    assert any("历史记录未保存" in args[0] for args in notices)
    assert not any(args[0] == "历史记录已清空" for args in notices)


def test_draft_write_failure_prevents_exit_and_install_handoff(window, monkeypatch):
    def denied(_draft):
        raise PermissionError("synthetic draft backup denied")

    monkeypatch.setattr(ui, "save_draft", denied)
    monkeypatch.setattr(window, "_may_leave_settings", lambda *_args: True)

    def prepare():
        window._install_update_on_close = True
        return True

    monkeypatch.setattr(window, "_prepare_close", prepare)
    launches = []
    monkeypatch.setattr(window, "_launch_pending_update_install", lambda: launches.append(True) or True)
    event = QCloseEvent()
    window.closeEvent(event)
    assert not event.isAccepted()
    assert launches == []
    assert not window._closing
    assert "草稿" in window._storage_errors
    window._save_timer.stop()


def test_download_progress_coalesces_but_terminal_refresh_remains_immediate(window, monkeypatch):
    task = window._download_queue.add(LevelInfo(tuf_id=901, song="Synthetic progress"))
    window._download_queue.take_next()
    calls = []
    monkeypatch.setattr(window.library, "set_download_tasks", lambda tasks: calls.append(len(tasks)))
    for received in range(100):
        window._on_download_task_progress(task.task_id, {"received": received, "total": 100})
    assert calls == []
    assert window._download_queue.get(task.task_id).received == 99
    QTest.qWait(90)
    assert calls == [1]
    window._on_download_task_progress(task.task_id, {"received": 100, "total": 100})
    window._on_download_task_cancelled(task.task_id, "synthetic cancel")
    # Terminal settlement also refreshes the queue dispatcher summary.
    terminal_calls = len(calls)
    assert terminal_calls >= 2
    QTest.qWait(90)
    assert len(calls) == terminal_calls


@pytest.mark.parametrize("outcome", ["cancelled", "finished"])
def test_upload_outcome_does_not_hide_local_save_failure(window, monkeypatch, outcome):
    window.draft.title = "Synthetic result retained in memory"
    notices, logs = [], []
    monkeypatch.setattr(window.toast, "show_message", lambda *args: notices.append(args))
    monkeypatch.setattr(window.publish_panel, "append_log", logs.append)

    def denied():
        raise PermissionError("synthetic history write denied")

    monkeypatch.setattr(window.db, "save", denied)
    if outcome == "cancelled":
        window._on_upload_cancelled("synthetic cancel")
        assert "历史记录未保存" in notices[-1][0]
    else:
        window._on_upload_finished({"submitted": True, "bvid": ""})
        assert "本地数据未能全部保存" in notices[-1][0]
        assert "不要重复投稿" in notices[-1][0]
        assert not any("记录已保存" in log for log in logs)
    assert notices[-1][1] == "bad"


def test_submission_does_not_clear_memory_when_existing_draft_cannot_be_preserved(window, monkeypatch):
    original = window.draft

    def denied():
        raise PermissionError("synthetic backup denied")

    monkeypatch.setattr(ui, "clear_draft", denied)
    notices = []
    monkeypatch.setattr(window.toast, "show_message", lambda *args: notices.append(args))
    window._start_submission_from_level(LevelInfo(tuf_id=902, song="Synthetic new level"))
    assert window.draft is original
    assert "草稿未保存" in notices[-1][0]
