import pytest
from PySide6.QtCore import Qt, QItemSelectionModel
from PySide6.QtGui import QContextMenuEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu

from adofai_publisher.download_tasks import DownloadTask
from adofai_publisher.ui.chart_library import ChartLibraryPage
from adofai_publisher.ui.theme import apply_appearance


def entries():
    return [dict(key=str(i), song=f"Song {i:03}", path=f"C:/sample/{i}/level.adofai",
                 difficulty=("P1", "G12", "U20", "")[i % 4]) for i in range(60)]


@pytest.fixture
def page(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    w = ChartLibraryPage()
    w.show_tab("local")
    w.set_local_entries(entries())
    w.resize(1050, 800)
    w.show()
    app.processEvents()
    yield w
    w.close()
    w.deleteLater()
    apply_appearance({"theme": "dark", "text_scale": 100}, app)
    app.processEvents()


def test_keep_scroll_and_multiselect_across_refresh_sort_return(page):
    view = page.local_list
    index = page.local_model.index(26, 0)
    view.setCurrentIndex(index)
    view.selectionModel().select(page.local_model.index(27, 0), QItemSelectionModel.Select)
    view.scrollTo(index, view.ScrollHint.PositionAtCenter)
    QApplication.processEvents()
    y = view.visualRect(index).top()
    page.set_local_entries(entries()[::-1])
    page.show_tab("online")
    page.show_tab("local")
    QApplication.processEvents()
    assert set(page.selected_local_keys()) == {"26", "27"}
    assert view.currentIndex().data() == "Song 026"
    assert abs(view.visualRect(view.currentIndex()).top() - y) < 3
    page.local_sort_combo.setCurrentIndex(1)
    page._toggle_local_order()
    QApplication.processEvents()
    assert view.currentIndex().data() == "Song 026"
    assert set(page.selected_local_keys()) == {"26", "27"}
    page.local_search.setText("Song 027")
    assert page.selected_local_keys() == ["27"]


def test_right_click_targets_and_module_gates(page):
    view = page.local_list
    view.setCurrentIndex(page.local_model.index(0, 0))
    view.selectionModel().select(page.local_model.index(1, 0), QItemSelectionModel.Select)
    opened = []
    page.gameOpenRequested.connect(opened.append)
    for row in (1, 2):
        QTest.mousePress(view.viewport(), Qt.RightButton, Qt.NoModifier,
                         view.visualRect(page.local_model.index(row, 0)).center())
        page.local_game_action.trigger()
        assert opened[-1].level.song == f"Song {row:03}"
        assert set(page.selected_local_keys()) == ({"0", "1"} if row == 1 else {"2"})
    page.set_modules({"local"})
    assert not page.local_publish_action.isVisible()
    assert page.local_game_action.isEnabled()
    page.set_modules({"online"})
    page.local_game_action.trigger()
    assert len(opened) == 2


def test_keyboard_menu_and_mouse_target_emit_expected_requests(page):
    view = page.local_list
    folders, levels = [], []
    page.locateRequested.connect(folders.append)
    page.publishRequested.connect(levels.append)
    for row, reason in enumerate((QContextMenuEvent.Mouse, QContextMenuEvent.Keyboard)):
        index = page.local_model.index(row, 0)
        point = view.visualRect(index).center()
        if reason == QContextMenuEvent.Mouse:
            QTest.mouseClick(view.viewport(), Qt.RightButton, Qt.NoModifier, point)
        else:
            view.setCurrentIndex(index)
        event = QContextMenuEvent(reason, point, view.viewport().mapToGlobal(point))
        QApplication.sendEvent(view.viewport(), event)
        menu = QApplication.activePopupWidget()
        assert isinstance(menu, QMenu)
        assert page.local_game_action in menu.actions()
        page.local_folder_action.trigger()
        page.local_publish_action.trigger()
        menu.close()
        assert folders[-1] == entries()[row]["path"]
        assert levels[-1].song == entries()[row]["song"]


def test_local_refresh_is_not_an_online_model_reset(page):
    page.show_tab("online")
    page.set_local_entries([dict(entries()[0], tuf_id=55)])
    page.local_search.setText("missing")
    page.set_page({"items": [{"song": str(i), "tuf_id": i} for i in range(1, 65)]})
    assert page.online_model.item_at(54).downloaded
    view = page.online_list
    view.setCurrentIndex(page.online_model.index(41, 0))
    view.scrollTo(view.currentIndex())
    QApplication.processEvents()
    before = view.verticalScrollBar().value()
    assert before > 0
    page.set_submitted_records([])
    page.set_local_entries([])
    QApplication.processEvents()
    assert view.currentIndex().row() == 41
    assert view.verticalScrollBar().value() == before
    assert not page.online_model.item_at(54).downloaded


def _click_download(view):
    index = view.model().index(0, 0)
    item = view.model().item_at(0)
    button, _ = view.itemDelegate()._action_rects(view.visualRect(index), item)
    assert button.isValid() and view.viewport().rect().contains(button.center())
    QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.NoModifier, button.center())


def test_downloaded_online_card_does_not_download_again(page):
    """#7：下载结束后，原按钮位置不能再次入队，也不能误开详情。"""
    page.show_tab("online")
    entry = dict(entries()[0], tuf_id=55)
    page.set_page({"items": [entry]})
    view = page.online_list
    index = page.online_model.index(0, 0)
    view.setCurrentIndex(index)
    QApplication.processEvents()
    item = page.online_model.item_at(0)
    clicks, downloads, details = [], [], []
    page.online_delegate.downloadClicked.connect(clicks.append)
    page.downloadRequested.connect(downloads.append)
    page.detailRequested.connect(details.append)

    _click_download(view)
    assert clicks == [item] and downloads == [item.level]
    page.mark_downloaded(55, entry["path"], entry)
    assert item.downloaded and not page._online_download_action.isEnabled()
    for _ in range(3):
        _click_download(view)
    page._on_download(item)  # 即使绕过委托，页面也不能再发下载请求。
    assert clicks == [item] and downloads == [item.level]
    assert not details

    _, detail = page.online_delegate._action_rects(view.visualRect(index), item)
    QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.NoModifier, detail.center())
    assert details == [item]
    page.set_local_entries([])
    QApplication.processEvents()
    _click_download(view)
    assert downloads == [item.level, item.level]


def test_queued_card_does_not_emit_another_click(page):
    page.show_tab("online")
    page.set_page({"items": [{"song": "Pending", "tuf_id": 55}]})
    item = page.online_model.item_at(0)
    page.set_download_tasks([DownloadTask(item.level)])
    QApplication.processEvents()
    clicks = []
    page.online_delegate.downloadClicked.connect(clicks.append)
    _click_download(page.online_list)
    assert not clicks
    page.set_download_tasks([])
    QApplication.processEvents()
    _click_download(page.online_list)
    assert clicks == [item]


def test_local_card_still_allows_explicit_redownload(page):
    entry = dict(entries()[0], tuf_id=55)
    page.set_local_entries([entry])
    QApplication.processEvents()
    redownloads = []
    page.redownloadRequested.connect(redownloads.append)
    _click_download(page.local_list)
    assert redownloads == [entry]


def test_no_repeat_after_return_and_single_candidate(page):
    page.set_local_entries(entries()[:2])
    page._pick_random()
    first = page.local_list.currentIndex().data()
    page.show_tab("online")
    page.show_tab("local")
    page._pick_random()
    assert page.local_list.currentIndex().data() != first
    page.local_search.setText(first)
    for _ in range(2):
        page._pick_random()
        assert page.local_list.currentIndex().data() == first


@pytest.mark.parametrize("theme", ["dark", "light"])
@pytest.mark.parametrize("scale", [100, 125])
def test_difficulty_jump_and_empty_states(page, theme, scale):
    app = QApplication.instance()
    apply_appearance(dict(theme=theme, text_scale=scale), app)
    page.set_theme(theme)
    assert page.rank_jump.isHidden()
    page.local_sort_combo.setCurrentIndex(2)
    for width, height in [(1280, 860), (960, 640), (1280, 860)]:
        page.resize(width, height)
        app.processEvents()
        jump = page.rank_jump
        assert jump.isVisible() and jump.count() == 4
        assert jump.itemText(0) == "全部难度"
        assert page.local_search.width() > 80
        assert jump.itemText(1).startswith("U20")
        for row in (0, 2):
            jump.activated.emit(row + 1)
            app.processEvents()
            assert page.local_list.currentIndex().row() == row * 15
            assert page.local_list.visualRect(page.local_list.currentIndex()).intersects(page.local_list.viewport().rect())
        page.rank_jump.activated.emit(0)
        app.processEvents()
        assert jump.currentIndex() == -1
        assert page.local_list.currentIndex().row() == 0
        assert page.local_list.verticalScrollBar().value() == 0
    page._toggle_local_order()
    assert page.rank_jump.itemText(1).startswith("P1")
    page.local_search.setText("Song 00")
    page.rank_jump.activated.emit(3)
    assert page.local_list.currentIndex().row() > 0
    page.rank_jump.activated.emit(0)
    assert page.local_search.text() == "Song 00"
    assert page.local_model.rowCount() == 10
    assert page.rank_jump.itemText(1).startswith("P1")
    assert page.local_list.currentIndex().row() == 0
    page.local_search.setText("Song 001")
    assert page.rank_jump.count() == 2 and "G12" in page.rank_jump.itemText(1)
    page.local_search.setText("missing")
    assert page.rank_jump.isHidden()
    assert "重置" in page.local_empty_action.text()
    page.local_empty_action.click()
    assert page.local_model.rowCount() == 60
    page.set_local_entries([])
    assert "导入" in page.local_empty_action.text()
    requests = []
    page.importRequested.connect(lambda: requests.append(True))
    page.local_empty_action.click()
    assert requests == [True]


def test_online_retry_and_empty_results(page):
    page.show_tab("online")
    searches = []
    page.searchRequested.connect(searches.append)
    page.start_search()
    page.set_error("offline")
    assert "失败" in page.online_empty.text() and page.online_empty_action.isVisible()
    page.online_empty_action.click()
    assert len(searches) == 2
    page.set_error("late error", searches[0]["request_id"])
    assert page.online_empty_action.isHidden() and page._loading
    page.set_page({"items": [], "total": 0})
    assert "匹配" in page.online_empty.text()
    assert "重置" in page.online_empty_action.text()
    page.set_page({"items": [{"song": "Synthetic"}]})
    page.set_error("more failed")
    assert page.online_list.isVisible() and page.online_empty_action.isHidden()
