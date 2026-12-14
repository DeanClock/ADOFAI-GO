import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication

from adofai_publisher.config import Settings
from adofai_publisher.continuation import ContinuationItem
from adofai_publisher.download_tasks import STATUS_PENDING
from adofai_publisher.models import Draft, LevelInfo
from adofai_publisher.ui.home_page import HomePage
from adofai_publisher.ui.main_window import MainWindow
from adofai_publisher.wizard_state import draft_to_record


def _app():
    return QApplication.instance() or QApplication([])


def _window(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path / "isolated-appdata"))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    app = _app()
    settings = Settings(tmp_path / "settings.json")
    settings.set("auto_check_updates", False)
    return app, MainWindow(settings)


def _entries(page):
    return [
        page.continuation_list.item(row).data(Qt.ItemDataRole.UserRole)
        for row in range(page.continuation_list.count())
    ]


def test_dual_success_without_tuf_id_leaves_home_but_keeps_history(tmp_path, monkeypatch):
    app, window = _window(tmp_path, monkeypatch)
    try:
        window.draft = Draft(title="双投测试", bvid="BVsynthetic", status="bili_uploaded")
        saved = window._save_upload_record("bili_uploaded")
        assert [entry.record_id for entry in _entries(window.home)] == [saved["id"]]
        window._on_tuf_finished({"record_id": ""})
        assert window.publish_panel.next_step_label.text().startswith("已完成")
        assert window.db.get(saved["id"])["status"] == "submitted"
        assert not _entries(window.home)
        window.draft = Draft()
        window._current_history_id = ""
        window._refresh_home()
        assert not _entries(window.home)
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()


def test_home_continuation_list_has_empty_state_and_emits_selected_item():
    app = _app()
    page = HomePage()
    assert page.continuation_list.isHidden()
    assert not page.continuation_empty.isHidden()

    entry = ContinuationItem(
        kind="download",
        key="download:synthetic-1",
        title="合成谱面下载",
        status="等待中",
        detail="打开下载任务中心后，可明确选择继续下载。",
        task_id="synthetic-1",
    )
    page.set_continuation_items([entry])
    assert not page.continuation_list.isHidden()
    assert page.continuation_empty.isHidden()
    assert page.continuation_list.count() == 1
    row = page.continuation_list.item(0)
    assert "合成谱面下载" in row.text()
    assert "等待中" in row.text()

    selected = QSignalSpy(page.continuationRequested)
    page.continuation_list.itemClicked.emit(row)
    assert selected.count() == 0
    page.show()
    page.continuation_list.setCurrentItem(row)
    page.continuation_list.setFocus()
    app.processEvents()
    QTest.keyClick(page.continuation_list, Qt.Key.Key_Return)
    assert selected.count() == 1
    assert selected.at(0)[0] == entry
    page.close()
    page.deleteLater()
    app.processEvents()


def test_submission_continuation_only_loads_record_into_workspace(tmp_path, monkeypatch):
    app, window = _window(tmp_path, monkeypatch)
    record = draft_to_record(
        Draft(title="合成投稿草稿", video_path="synthetic-video.mp4"), ""
    )
    saved = window.db.add(record)
    window._refresh_history()
    item = next(
        entry
        for entry in _entries(window.home)
        if entry.kind == "submission" and entry.record_id == saved["id"]
    )
    upload_calls = []
    window._start_upload = lambda: upload_calls.append(True)

    window._open_continuation_item(item)

    assert window.stack.currentWidget() is window.workspace
    assert window.draft.title == "合成投稿草稿"
    assert window._active_upload_worker is None
    assert upload_calls == []
    window.close()
    app.processEvents()


def test_download_continuation_only_opens_task_center(tmp_path, monkeypatch):
    app, window = _window(tmp_path, monkeypatch)
    task = window._download_queue.add(
        LevelInfo(tuf_id=900001, song="合成谱面下载", difficulty="G3")
    )
    window._refresh_home()
    item = next(
        entry
        for entry in _entries(window.home)
        if entry.kind == "download" and entry.task_id == task.task_id
    )

    window._open_continuation_item(item)

    assert window._download_dialog is not None
    assert task.status == STATUS_PENDING
    assert window._download_queue.active_count == 0
    assert window._active_upload_worker is None
    window._download_dialog.close()
    window.close()
    app.processEvents()



def test_remove_restore_is_persistent_and_preserves_all_sources(tmp_path, monkeypatch):
    app, window = _window(tmp_path, monkeypatch)
    chart = tmp_path / "synthetic.adofai"
    chart.write_bytes(b"synthetic chart bytes")
    draft = Draft(title="保留的草稿", chart_path=str(chart), video_path="synthetic.mp4")
    saved = window.db.add(draft_to_record(draft, ""))
    window._load_record(saved)
    before = window.db.all()
    entry = next(item for item in _entries(window.home) if item.kind == "draft")
    monkeypatch.setattr(window.db, "delete", lambda *a: pytest.fail("must not delete history"))
    monkeypatch.setattr(window, "_start_upload", lambda *a: pytest.fail("must not upload"))
    monkeypatch.setattr(window, "_retry_download_task", lambda *a: pytest.fail("must not retry"))
    window._remove_continuation_item(entry)
    assert entry.key not in [item.key for item in _entries(window.home)]
    assert window.db.all() == before
    assert window.draft.title == draft.title
    assert chart.read_bytes() == b"synthetic chart bytes"
    reloaded = Settings(window.settings.path)
    assert reloaded.get("home_continuation_dismissed") == [entry.key]
    window.settings = reloaded
    window._refresh_home()
    assert not _entries(window.home)
    window._restore_continuation_items()
    assert [item.key for item in _entries(window.home)] == [entry.key]
    assert Settings(reloaded.path).get("home_continuation_dismissed") == []
    window.close()
    app.processEvents()


def test_failed_settings_save_keeps_item_and_does_not_claim_success(tmp_path, monkeypatch):
    app, window = _window(tmp_path, monkeypatch)
    window.draft = Draft(title="保存失败样本")
    window._refresh_home()
    [entry] = _entries(window.home)
    notices = []
    monkeypatch.setattr(window.status_line, "show_message", lambda *a: notices.append(a))
    monkeypatch.setattr(window.settings, "save", lambda: (_ for _ in ()).throw(OSError("read-only")))
    window._remove_continuation_item(entry)
    assert _entries(window.home) == [entry]
    assert window._continuation_dismissed_keys() == []
    assert notices == []
    monkeypatch.undo()
    window.close()
    app.processEvents()


def test_cancel_pending_does_not_start_other_downloads_and_remove_waits_for_stop(tmp_path, monkeypatch):
    from adofai_publisher.download_tasks import STATUS_CANCELLED, STATUS_DOWNLOADING, STATUS_CANCELLING
    app, window = _window(tmp_path, monkeypatch)
    first = window._download_queue.add(LevelInfo(tuf_id=80001, song="取消样本"))
    other = window._download_queue.add(LevelInfo(tuf_id=80002, song="保持等待"))
    monkeypatch.setattr(window, "_start_download_task", lambda *a: pytest.fail("cancel must not start downloads"))
    window._refresh_home()
    entry = next(item for item in _entries(window.home) if item.task_id == first.task_id)
    window._remove_continuation_item(entry)
    assert not window._continuation_dismissed_keys()
    window._cancel_continuation_item(entry)
    assert first.status == STATUS_CANCELLED
    assert other.status == STATUS_PENDING
    window._remove_continuation_item(entry)
    assert entry.key in window._continuation_dismissed_keys()
    window._restore_continuation_items()
    first.status = STATUS_DOWNLOADING
    window._remove_continuation_item(entry)
    assert not window._continuation_dismissed_keys()
    cancelled = []
    class Worker:
        def cancel(self):
            cancelled.append(True)
    window._download_workers[first.task_id] = Worker()
    window._cancel_continuation_item(entry)
    assert cancelled == [True]
    assert first.status == STATUS_CANCELLING
    assert entry.key in [item.key for item in _entries(window.home)]
    window._download_workers.clear()
    window._download_queue.mark_cancelled(first.task_id, "合成停止")
    window.close()
    app.processEvents()

@pytest.mark.parametrize("theme", ["dark", "light"])
@pytest.mark.parametrize("scale", [100, 125])
@pytest.mark.parametrize("size", [(1280, 860), (960, 640)])
def test_continuation_actions_bounds_overflow_and_keyboard(theme, scale, size):
    from adofai_publisher.ui.theme import apply_appearance
    app = _app()
    apply_appearance({"theme": theme, "text_scale": scale}, app)
    page = HomePage()
    page.resize(*size)
    page.show()
    app.processEvents()
    assert not page.continuation_open_button.isEnabled()
    assert not page.continuation_remove_button.isEnabled()
    rows = [ContinuationItem("submission", f"submission:{index}", f"合成 {index}", "草稿", "保留原始资料", record_id=str(index)) for index in range(60)]
    page.set_continuation_items(rows)
    page.set_continuation_removed_count(60)
    for _ in range(4):
        app.processEvents()
    assert page.continuation_list.height() == round(176 * scale / 100)
    assert page.continuation_list.verticalScrollBar().maximum() > 0
    assert page.continuation_list.horizontalScrollBar().maximum() == 0
    buttons = [page.continuation_open_button, page.continuation_cancel_button,
               page.continuation_remove_button, page.continuation_restore_button]
    for button in buttons:
        assert button.width() >= button.sizeHint().width()
        assert button.height() >= button.sizeHint().height()
        assert page.continuation_card.rect().contains(button.geometry())
    for index, button in enumerate(buttons):
        for other in buttons[index + 1:]:
            assert not button.geometry().intersects(other.geometry())
    removed = QSignalSpy(page.continuationRemoveRequested)
    opened = QSignalSpy(page.continuationRequested)
    for index in (0, 59):
        page.continuation_list.setCurrentRow(index)
        page.continuation_list.scrollToItem(page.continuation_list.currentItem())
        page.set_continuation_items(rows)
        assert page._selected_continuation() == rows[index]
        page.continuation_list.setFocus()
        app.processEvents()
        QTest.keyClick(page.continuation_list, Qt.Key.Key_Delete)
        assert removed.at(removed.count() - 1)[0] == rows[index]
    assert opened.count() == 0
    page.continuation_open_button.click()
    assert opened.count() == 1
    page.resize(700, 640)
    app.processEvents()
    page.resize(*size)
    app.processEvents()
    assert page._selected_continuation() == rows[-1]
    page.close()
    page.deleteLater()
    app.processEvents()
    apply_appearance({"theme": "dark", "text_scale": 100}, app)
