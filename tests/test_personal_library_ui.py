import pytest
from PySide6.QtCore import QItemSelectionModel, QTimer
from PySide6.QtWidgets import QApplication, QInputDialog

from adofai_publisher.models import LevelInfo
from adofai_publisher.ui.chart_library import ChartLibraryPage
from adofai_publisher.ui.theme import apply_appearance


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    qapp = QApplication.instance() or QApplication([])
    yield qapp
    qapp.processEvents()


@pytest.mark.parametrize("theme", ["dark", "light"])
@pytest.mark.parametrize("scale", [100, 125])
def test_folder_selection_and_random(app, theme, scale):
    apply_appearance(dict(theme=theme, text_scale=scale), app)
    p = ChartLibraryPage()
    p.show_tab("local")
    p.show()
    try:
        p.set_local_entries([dict(key=str(i), song=f"Test {i}", starred=i == 1,
                                  favorite_folders=["训练", "recent"] if i in (2, 4) else [],
                                  last_opened_ns=i if i in (1, 3) else 0) for i in range(80)],
                            folders=["训练", "recent", "音乐"] + [f"很长的收藏夹名称 {i}" for i in range(35)])
        for w, h in [(1280, 860), (960, 640), (1280, 860)]:
            p.resize(w, h)
            app.processEvents()
            assert p.personal_filter.isVisible()
            assert p.width() == w and p.personal_button.geometry().right() < w
            assert not p.personal_button.geometry().intersects(p.personal_filter.geometry())
        p.show_personal("recent")
        assert [i.entry["key"] for i in p.local_model.items()] == ["3", "1"]
        assert p.local_sort_combo.currentIndex() == -1
        assert not p.local_order_button.isEnabled()
        p.personal_filter.setCurrentIndex(0)
        assert p.local_sort_combo.currentIndex() == 0 and p.local_order_button.isEnabled()
        p.show_personal("starred")
        assert p.local_model.rowCount() == 1
        p.show_personal("folder:recent")
        for _ in range(5):
            p._pick_random()
            assert p.selected_local_keys()[0] in ("2", "4")
        p.local_list.selectAll()
        events = []
        p.personalRequested.connect(lambda *args: events.append(args))
        p.personal_menu.aboutToShow.emit()
        p.personal_menu.star.trigger()
        assert set(events[0][0]) == {"2", "4"}
        assert events[0][1] == "star"
        assert not p.personal_menu.note.isEnabled()
        p.personal_filter.setCurrentIndex(p.personal_filter.count() - 1)
        assert p.personal_filter.currentData() == "folder:音乐"
        assert p.local_model.rowCount() == 0
        p.local_empty_action.click()
        assert p.local_model.rowCount() == 80
    finally:
        p.close()
        p.deleteLater()
        apply_appearance({"theme": "dark", "text_scale": 100}, app)


def test_home_detail_and_edits(app, tmp_path, monkeypatch):
    from adofai_publisher.ui.main_window import MainWindow
    from adofai_publisher.config import Settings
    from adofai_publisher.modules import DEFAULT_ACTIONS, ModuleManager
    settings = Settings(tmp_path / "settings.json")
    settings.set("auto_check_updates", False)
    settings.set("restore_last_draft", False)
    settings.update({"game_hotkey_enabled": False, "reduce_motion": True, "umm_game_dir": str(tmp_path)})
    ModuleManager(settings).apply({"local", "online"}, DEFAULT_ACTIONS)
    started = []
    monkeypatch.setattr(MainWindow, "_start_worker",
                        lambda self, worker, **kwargs: started.append(type(worker).__name__))
    w = MainWindow(settings)
    try:
        for i in range(3):
            w.library_db.upsert(LevelInfo(song=f"Demo {i}"), tmp_path / str(i) / "level.adofai")
        w.library_db.save()
        w.home.starred_button.click()
        assert not started
        p = w.library
        p.personal_filter.setCurrentIndex(0)
        p.local_list.setCurrentIndex(p.local_model.index(0))
        p.local_list.selectionModel().select(p.local_model.index(1), QItemSelectionModel.Select)
        keys = p.selected_local_keys()
        assert len(keys) == 2
        p.personalRequested.emit([], "create", "录制")
        p.personalRequested.emit(keys, "add", "录制")
        p.personalRequested.emit(keys, "star", "")
        p.show_personal("folder:录制")
        assert p.local_model.rowCount() == 2
        p.personalRequested.emit([keys[0]], "remove", "录制")
        assert p.local_model.rowCount() == 1
        p.local_list.setCurrentIndex(p.local_model.index(0))
        p.personal_menu.aboutToShow.emit()

        def enter_note():
            dlg = app.activeModalWidget()
            if isinstance(dlg, QInputDialog):
                dlg.setTextValue("练习 80%\n再录制")
            dlg.accept()

        QTimer.singleShot(0, enter_note)
        p.personal_menu.note.trigger()
        assert w.library_db.get(keys[1])["personal_note"] == "练习 80%\n再录制"
        p.local_search.setText("80%")
        assert p.local_model.rowCount() == 1
        p.local_search.clear()

        def choose_old():
            dlg = app.activeModalWidget()
            dlg.accept()
            QTimer.singleShot(0, enter_new)

        def enter_new():
            dlg = app.activeModalWidget()
            dlg.setTextValue("准备录制")
            dlg.accept()

        p.personal_menu.aboutToShow.emit()
        QTimer.singleShot(0, choose_old)
        p.personal_menu.rename.trigger()
        assert p.personal_filter.currentData() == "folder:准备录制"
        assert p.local_model.rowCount() == 1
        QTimer.singleShot(0, lambda: app.activeModalWidget().reject())
        w._show_chart_detail(p.local_model.item_at(0))
        p.local_search.setText("missing")
        w.open_page("home")
        w.home.personalRequested.emit("recent")
        assert p.local_model.rowCount() == 1
        assert p.local_model.item_at(0).entry["key"] == keys[1]
        w.open_page("home")
        w.home.personalRequested.emit("starred")
        assert p.local_model.rowCount() == 2
        assert not started
        p.online_button.click()
        p.online_button.click()
        assert started == ["TufMetaWorker"]
    finally:
        w.close()
        w.deleteLater()
        app.processEvents()
