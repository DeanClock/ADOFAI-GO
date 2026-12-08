"""Author attribution and bounded, incremental download UI regressions."""
from __future__ import annotations

import pytest
from PySide6.QtCore import QObject, Qt, QUrl, Slot
from PySide6.QtGui import QDesktopServices, QTextDocument
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel

from adofai_publisher.config import Settings
from adofai_publisher.download_tasks import (
    DownloadQueue, STATUS_COMPLETED, STATUS_CANCELLING,
)
from adofai_publisher.models import LevelInfo
from adofai_publisher.ui.download_center import DownloadTasksDialog
from adofai_publisher.ui.pages import SettingsPage


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def test_about_identifies_original_author_and_exact_links(app, tmp_path):
    page = SettingsPage(Settings(tmp_path / "settings.json"))
    label = page.about_author_links
    assert isinstance(label, QLabel)
    assert "DeanClock" in label.text()
    assert any(child.text() == "原作者" for child in page.findChildren(QLabel))
    document = QTextDocument()
    document.setHtml(label.text())
    links = []
    block = document.begin()
    while block.isValid():
        iterator = block.begin()
        while not iterator.atEnd():
            fragment = iterator.fragment()
            if fragment.isValid() and fragment.charFormat().isAnchor():
                links.append(fragment.charFormat().anchorHref())
            iterator += 1
        block = block.next()
    assert links == [
        "https://space.bilibili.com/535082394?spm_id_from=333.1007.0.0",
        "https://github.com/DeanClock/ADOFAI-GO",
    ]
    assert label.openExternalLinks()
    assert label.focusPolicy() == Qt.FocusPolicy.StrongFocus
    assert label.textInteractionFlags() & Qt.TextInteractionFlag.LinksAccessibleByKeyboard
    assert label.wordWrap()


def test_author_links_activate_by_keyboard_without_external_browsing(app, tmp_path):
    urls = []

    class Capture(QObject):
        @Slot(QUrl)
        def open(self, url):
            urls.append(url.toString())

    receiver = Capture()
    QDesktopServices.setUrlHandler("https", receiver, "open")
    page = SettingsPage(Settings(tmp_path / "settings.json"))
    try:
        page.resize(900, 700)
        page.show_tab("about")
        page.show()
        page.activateWindow()
        app.processEvents()
        page.about_author_links.setFocus(Qt.FocusReason.TabFocusReason)
        app.processEvents()
        assert page.about_author_links.hasFocus()
        # QLabel receives widget focus before its first rich-text anchor focus.
        QTest.keyClick(page.about_author_links, Qt.Key.Key_Tab)
        QTest.keyClick(page.about_author_links, Qt.Key.Key_Return)
        app.processEvents()
        QTest.keyClick(page.about_author_links, Qt.Key.Key_Tab)
        app.processEvents()
        QTest.keyClick(page.about_author_links, Qt.Key.Key_Return)
        app.processEvents()
        assert urls == [
            "https://space.bilibili.com/535082394?spm_id_from=333.1007.0.0",
            "https://github.com/DeanClock/ADOFAI-GO",
        ]
    finally:
        QDesktopServices.unsetUrlHandler("https")
        page.deleteLater()
        app.processEvents()


@pytest.mark.parametrize("field", ["title_template", "desc_template"])
def test_invalid_template_preserves_settings_and_dirty_form(app, tmp_path, field):
    settings = Settings(tmp_path / "settings.json")
    settings.save()
    before = settings.path.read_bytes()
    page = SettingsPage(settings)
    control = getattr(page, field)
    if field == "title_template":
        control.setText("{song.nonexistent}")
    else:
        control.setPlainText("{song[invalid]}")
    saves = []
    page.persist_settings_callback = lambda values: saves.append(values) or True
    assert page.is_dirty()
    assert page.save() is False
    assert saves == []
    assert page.is_dirty()
    assert "未保存" in page.template_status.text()
    assert not page.template_status.isHidden()
    assert settings.path.read_bytes() == before


def test_one_changed_download_row_does_not_refresh_999_others(app, monkeypatch):
    queue = DownloadQueue()
    for index in range(1000):
        queue.add(LevelInfo(tuf_id=index + 1, song=f"Synthetic {index}"))
    dialog = DownloadTasksDialog()
    dialog.set_tasks(queue.tasks())
    calls = []
    update = dialog._update_row

    def record(row, task):
        calls.append(task.task_id)
        return update(row, task)

    monkeypatch.setattr(dialog, "_update_row", record)
    task = queue.take_next()
    queue.set_stage(task.task_id, "download")
    queue.update_progress(task.task_id, 10, 100)
    dialog.set_tasks(queue.tasks())
    assert calls == [task.task_id]
    calls.clear()
    dialog.set_tasks(queue.tasks())
    assert calls == []
    queue.request_cancel(task.task_id)
    dialog.set_tasks(queue.tasks())
    assert calls == [task.task_id]
    assert task.status == STATUS_CANCELLING
    assert not dialog._rows[task.task_id]["action_button"].isEnabled()


def test_row_metadata_path_and_theme_changes_remain_visible(app, monkeypatch):
    queue = DownloadQueue()
    task = queue.add(LevelInfo(tuf_id=99, song="Before", charter="Old"))
    dialog = DownloadTasksDialog()
    dialog.set_tasks(queue.tasks())
    task.level.song = "After"
    task.level.charter = "New"
    queue.mark_completed(task.task_id, "synthetic.adofai")
    dialog.set_tasks(queue.tasks())
    assert dialog.table.item(0, 0).text() == "After"
    assert "New" in dialog.table.item(0, 0).toolTip()
    assert dialog.table.item(0, 3).toolTip() == "synthetic.adofai"
    calls = []
    update = dialog._update_row
    monkeypatch.setattr(dialog, "_update_row", lambda row, task: (calls.append(row), update(row, task)))
    dialog.set_theme("light")
    assert calls == [0]


@pytest.mark.parametrize("terminal", ["complete", "fail", "cancel", "pending_cancel"])
def test_memory_retention_keeps_newest_100_and_all_unfinished(monkeypatch, terminal):
    monkeypatch.setattr("adofai_publisher.download_tasks._now", lambda: "2026-12-06T20:00:00")
    queue = DownloadQueue(max_active=2)
    running = queue.add(LevelInfo(tuf_id=9001, song="Keep active"))
    assert queue.take_next() is running
    pending = queue.add(LevelInfo(tuf_id=9002, song="Keep pending"))
    ids = []
    for index in range(160):
        # Reversed IDs ensure equal timestamps cannot choose arbitrary UUID order.
        task = queue.add(LevelInfo(tuf_id=index + 1), task_id=f"task-{160 - index:04d}")
        ids.append(task.task_id)
        if terminal == "complete":
            queue.mark_completed(task.task_id)
        elif terminal == "fail":
            queue.mark_failed(task.task_id, "synthetic")
        elif terminal == "cancel":
            queue.mark_cancelled(task.task_id)
        else:
            assert queue.request_cancel(task.task_id) == "pending"
        assert len(queue.tasks()) <= 102
    assert queue.get(running.task_id) is running
    assert queue.get(pending.task_id) is pending
    assert [task.task_id for task in queue.tasks()[2:]] == ids[-100:]
    assert len(queue.to_dict()["tasks"]) == 102


def test_oldest_created_task_finishing_last_in_same_second_is_retained(monkeypatch):
    monkeypatch.setattr("adofai_publisher.download_tasks._now", lambda: "2026-12-06T20:00:00")
    queue = DownloadQueue()
    late = queue.add(LevelInfo(tuf_id=9000, song="Slow but most recently completed"))
    others = []
    for index in range(100):
        task = queue.add(LevelInfo(tuf_id=index + 1))
        others.append(task.task_id)
        queue.mark_completed(task.task_id)
    queue.mark_completed(late.task_id)
    assert queue.get(late.task_id) is late
    assert queue.get(others[0]) is None
    assert len(queue.tasks()) == 100


def test_duplicate_explicit_task_id_does_not_replace_or_duplicate_existing_task():
    queue = DownloadQueue()
    original = queue.add(LevelInfo(tuf_id=901, song="Synthetic original"), task_id="same")
    with pytest.raises(ValueError, match="任务 ID 已存在"):
        queue.add(LevelInfo(tuf_id=902, song="Synthetic duplicate"), task_id="same")
    assert queue.get("same") is original
    assert queue.tasks() == [original]
