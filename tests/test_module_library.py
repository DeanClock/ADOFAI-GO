"""谱面库模块独立启停，所有请求只收集信号。"""

import pytest
from PySide6.QtWidgets import QApplication, QPushButton

from adofai_publisher.download_tasks import DownloadTask
from adofai_publisher.models import LevelInfo
from adofai_publisher.ui.chart_library import ChartDetailDialog, ChartItem, ChartLibraryPage


@pytest.fixture
def page(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    widget = ChartLibraryPage()
    monkeypatch.setattr(widget.thumbnail_loader, "request", lambda *_: pytest.fail("意外请求曲绘"))
    yield widget
    widget.close()
    widget.deleteLater()
    app.processEvents()


def test_local_only(page):
    requests = []
    for signal in (page.searchRequested, page.loadMoreRequested, page.redownloadRequested):
        signal.connect(requests.append)
    page._schedule_search()
    page.set_modules({"local"})
    page.show_tab("online")
    assert page.stack.currentIndex() == 1 and page.online_button.isHidden()
    assert not page._search_timer.isActive()
    page.start_search()
    page._has_more = True
    page._on_scroll(0)
    page._load_more_clicked()
    entry = dict(LevelInfo(tuf_id=42, song="Test").to_dict(), key="sample", path="sample.adofai")
    page.set_local_entries([entry])
    item = page.local_model.item_at(0)
    page._on_download(item)
    assert not requests
    assert page.queue_button.isHidden()
    assert not any(a.isVisible() and a.text() in ("批量匹配TUF编号", "待投稿队列")
                   for a in page.local_tools_menu.actions())
    dialog = ChartDetailDialog(item, parent=page)
    labels = {b.text() for b in dialog.findChildren(QPushButton)}
    assert not labels.intersection({"分析在线谱面", "重新下载", "用这张谱面去投稿", "从 TUF 补齐信息"})
    assert "在游戏中打开" in labels
    dialog.close()


def test_online_only_and_restore(page):
    downloads = []
    searches = []
    page.downloadRequested.connect(downloads.append)
    page.searchRequested.connect(searches.append)
    item = ChartItem(LevelInfo(tuf_id=42, song="Test"))
    page.set_modules(set())
    page._on_download(item)
    assert not downloads and page.stack.isHidden()
    page.set_modules({"online"})
    page.show_tab("local")
    assert page.stack.currentIndex() == 0 and page.local_button.isHidden()
    page.start_search()
    page.online_model.set_items([item])
    page.online_list.setCurrentIndex(page.online_model.index(0))
    page.online_list.actions()[1].trigger()
    assert len(searches) == 1 and downloads == [item.level]
    page.set_modules({"local", "online", "create", "publish"})
    page.show_tab("local")
    assert not page.queue_button.isHidden()
    assert not page.local_button.isHidden() and page.stack.currentIndex() == 1


@pytest.mark.parametrize("extra", [{"publish"}, {"create"}, {"create", "publish"}])
def test_publish_requires_create(page, extra):
    page.set_modules({"local"} | extra)
    allowed = extra == {"create", "publish"}
    assert page.queue_button.isHidden() != allowed
    assert page._queue_action.isVisible() == allowed
    item = ChartItem(LevelInfo(song="Test"), source="local")
    dialog = ChartDetailDialog(item, records=[{"title": "Test"}], parent=page)
    assert hasattr(dialog, "publish_button") == allowed
    assert hasattr(dialog, "history_load_button") == allowed
    dialog.close()


def test_disable_during_search_and_restore(page):
    page.start_search()
    level = LevelInfo(tuf_id=42, song="Test")
    reply = {"request_id": page.current_state()["request_id"], "items": [level.to_dict()]}
    page.set_modules({"local"})
    page.set_download_tasks([DownloadTask(level)])
    assert page.download_panel.isHidden() and page.download_tasks_button.isHidden()
    assert page.online_delegate.thumbnail_loader is None
    page.set_modules({"local", "online"})
    page.set_page(reply)
    assert page.online_model.rowCount() == 0
    assert page.search_button.isEnabled()
    assert not page.download_panel.isHidden() and not page.download_tasks_button.isHidden()
    assert page.online_delegate.thumbnail_loader is page.thumbnail_loader
    page.start_search()
    page.set_page(dict(reply, request_id=page.current_state()["request_id"]))
    assert page.online_model.rowCount() == 1


def test_online_download_directory(page, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog, QMessageBox
    from adofai_publisher.config import Settings

    path = tmp_path / "settings.json"
    page.settings = Settings(path)
    page.set_modules({"online"})
    assert not page.download_dir_button.isHidden()
    selected = str(tmp_path / "charts")
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: selected)
    page.download_dir_button.click()
    assert Settings(path).get("level_dir") == selected
    selected = str(tmp_path / "other")
    errors = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: errors.append(args))

    def fail():
        raise OSError("模拟写入失败")

    monkeypatch.setattr(page.settings, "save", fail)
    page.download_dir_button.click()
    assert errors and page.settings.get("level_dir") == str(tmp_path / "charts")
    page.set_modules({"local"})
    assert page.download_dir_button.isHidden()
