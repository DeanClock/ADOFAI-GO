import pytest
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from adofai_publisher.config import Settings
from adofai_publisher.modules import DEFAULT_ACTIONS, MODULES, ModuleManager
from adofai_publisher.ui.main_window import MainWindow
from adofai_publisher.ui.module_control import choose_initial_modules, ModuleDialog


@pytest.fixture
def profile(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    app = QApplication.instance() or QApplication([])
    settings = Settings(tmp_path / "settings.json")
    settings.update({"auto_check_updates": False, "game_hotkey_enabled": False,
                     "reduce_motion": True, "umm_game_dir": str(tmp_path)})
    yield settings
    app.processEvents()


def test_first_choice_before_window(profile, monkeypatch):
    def choose(dialog):
        dialog._choose_preset("轻量游玩")
        dialog.accept()
        return dialog.result()

    monkeypatch.setattr(ModuleDialog, "exec", choose)
    assert choose_initial_modules(profile)
    assert ModuleManager(Settings(profile.path)).enabled == {"local"}
    monkeypatch.setattr(ModuleDialog, "exec", lambda *_: pytest.fail("重复引导"))
    assert choose_initial_modules(profile)


def test_legacy_and_lazy_pages(profile):
    profile.path.write_text("{}", encoding="utf8")
    assert choose_initial_modules(profile)
    win = MainWindow(profile)
    try:
        assert win.modules.enabled == MODULES.keys()
        assert win._preview_page is win._umm_page is None
        win.open_page("preview")
        assert win.stack.currentWidget() is win.preview
        win._change_modules(set(), DEFAULT_ACTIONS)
        assert win.stack.currentWidget() is win.home
        assert {k for k, b in win.nav_buttons.items() if not b.isHidden()} == {"home", "settings"}
        win._change_modules({"create", "mods"}, DEFAULT_ACTIONS)
        win.open_page("umm")
        assert win.stack.currentWidget() is win.umm
        assert win.umm.launch_button.isHidden()
        win.open_page("preview")
        assert win.preview.publish_button.isHidden()
        assert win.modules.actions == DEFAULT_ACTIONS
    finally:
        win.close()


def test_disabled_services_stay_off(profile, monkeypatch):
    ModuleManager(profile).apply({"local"}, DEFAULT_ACTIONS)
    monkeypatch.delenv("ADOFAI_NO_AUTOLOGIN")
    monkeypatch.setattr(MainWindow, "_start_worker", lambda *a, **k: pytest.fail("停用后启动任务"))
    win = MainWindow(profile)
    try:
        win.open_page("library")
        win._shortcut_publish()
        win._login()
        win._check_login()
        win._resume_download_queue()
        QTest.qWait(500)
        assert not win._jobs and win._accounts.isHidden()
        assert not win._save_timer.isActive()
    finally:
        win.close()


def test_history_library_created_on_navigation_only(profile, monkeypatch):
    from adofai_publisher.ui.main_window import ChartLibraryPage, HistoryPage
    from adofai_publisher.models import LevelInfo
    monkeypatch.setattr(MainWindow, "_ensure_online_browse", lambda self: None)
    win = MainWindow(profile)
    try:
        def unopened():
            assert not win.findChildren(HistoryPage)
            assert not win.findChildren(ChartLibraryPage)

        unopened()
        win.library_db.upsert(LevelInfo(tuf_id=1234, song="合成谱面"), profile.path.parent / "demo.adofai")
        win._refresh_library()
        win._refresh_history()
        task = win._download_queue.add(LevelInfo(tuf_id=4321, song="离线下载"))
        win._download_queue.mark_failed(task.task_id, "合成中断")
        win._sync_download_ui()
        win._on_browser_job_finished()
        win._on_review_failed("合成错误")
        win._apply_theme()
        unopened()
        assert [item.level.tuf_id for item in win._pending_charts()] == [1234]
        unopened()
        win.open_page("history")
        history = win.stack.currentWidget()
        assert isinstance(history, HistoryPage)
        assert "合成错误" in history.failure_label.text()
        assert not win.findChildren(ChartLibraryPage)
        win.open_page("library", "local")
        library = win.stack.currentWidget()
        assert isinstance(library, ChartLibraryPage)
        assert library.stack.currentIndex() == 1
        assert not library.download_tasks_button.isHidden()
        assert "失败 1" in library.download_tasks_button.toolTip()
        assert library.pending_items()[0].level.song == "合成谱面"
        library.local_search.setText("合成")
        for key, page in [("history", history), ("library", library)]:
            win.open_page("home")
            win.open_page(key)
            assert win.stack.currentWidget() is win.pages[key] is page
        assert library.local_search.text() == "合成"
        assert win.findChildren(HistoryPage) == [history]
        assert win.findChildren(ChartLibraryPage) == [library]
    finally:
        win.close()


def test_enable_modules_does_not_mount_pages(profile, monkeypatch):
    ModuleManager(profile).apply(set(), DEFAULT_ACTIONS)
    monkeypatch.setattr(MainWindow, "_manage_modules", lambda self: None)
    win = MainWindow(profile)
    try:
        for key in ("history", "library"):
            win.open_page(key)
        win._change_modules({"local"}, DEFAULT_ACTIONS)
        assert win._history_page is win._library_page is None
        win.open_page("library", "local")
        page = win.stack.currentWidget()
        assert page is win._library_page and page.online_button.isHidden()
        win._change_modules(set(), DEFAULT_ACTIONS)
        assert win.stack.currentWidget() is win.home
        win._change_modules({"local", "publish", "create"}, DEFAULT_ACTIONS)
        win.open_page("library")
        assert win.stack.currentWidget() is page
        assert win._history_page is None
    finally:
        win.close()


def test_home_detail_before_first_library_visit(profile, monkeypatch):
    from adofai_publisher.models import LevelInfo
    from adofai_publisher.ui.chart_library import ChartDetailDialog, ChartItem

    ModuleManager(profile).apply({"local", "create", "publish"}, DEFAULT_ACTIONS)
    win = MainWindow(profile)
    seen = []

    def inspect(dialog):
        assert "online" not in dialog._detail_modules
        seen.append([record["title"] for record in dialog._records])
        return 0

    monkeypatch.setattr(ChartDetailDialog, "exec", inspect)
    try:
        level = LevelInfo(tuf_id=42, song="合成谱面")
        win.library_db.upsert(level, profile.path.parent / "demo.adofai")
        win.db.add({"level": {"tuf_id": 42}, "title": "合成历史", "status": "submitted"})
        win._refresh_history()
        win._refresh_library()
        item = ChartItem(level=level, source="local")
        win._show_chart_detail(item)
        assert seen == [["合成历史"]]
        assert win._pending_charts() == []
        assert win._history_page is win._library_page is None
        win.open_page("library", "local")
        win._show_chart_detail(item)
        assert seen == [["合成历史"], ["合成历史"]]
        assert win._pending_charts() == []
        assert win._history_page is None
    finally:
        win.close()


def test_wait_for_thread_exit(profile, monkeypatch):
    win = MainWindow(profile)
    thread = type("Thread", (), {"isRunning": lambda self: self.active, "active": True})()
    worker = type("LevelScanWorker", (), {"cancel": lambda self: setattr(self, "stopping", True)})()
    win._jobs[thread] = worker
    try:
        monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)
        win._change_modules(set(), DEFAULT_ACTIONS)
        assert worker.stopping and win.modules.enabled
        thread.active = False
        QTest.qWait(240)
        assert not win.modules.enabled
        win._change_modules({"publish", "create"}, DEFAULT_ACTIONS)
        thread.active = True
        win._jobs[thread] = type("BiliUploadWorker", (), {})()
        win._change_modules(set(), DEFAULT_ACTIONS)
        assert win.modules.is_enabled("publish")
    finally:
        win._jobs.clear()
        win.close()

def test_guide_navigation_independent_of_shortcuts(profile, monkeypatch):
    monkeypatch.setattr(MainWindow, "_ensure_online_browse", lambda self: None)
    ModuleManager(profile).apply({"local", "online"}, ["settings"])
    win = MainWindow(profile)
    try:
        home = win.home
        home.guide_toggle.click()
        guide = home.guide_card
        guide._tabs["找谱"].click()
        assert win._library_page is win._workspace_page is win._history_page is None
        assert win.modules.available_actions() == ("settings",)
        guide._navigation["online"].click()
        assert win.stack.currentWidget() is win.library
        assert win.library.stack.currentIndex() == 0
        win.open_page("home")
        guide._navigation["library"].click()
        assert win.library.stack.currentIndex() == 1
        win.open_page("home")
        win._change_modules({"local"}, ["settings"])
        assert guide._tabs["游玩"].isChecked() and guide._tabs["找谱"].isHidden()
        for key in ("online", "preview", "mods", "game"):
            home.guidePageRequested.emit(key)
            assert win.stack.currentWidget() is home
        assert win._workspace_page is win._history_page is None
    finally:
        win.close()


def test_custom_order_and_visibility_persist(profile, monkeypatch):
    from PySide6.QtCore import Qt
    from adofai_publisher.modules import HOME_SECTIONS, NAV_LABELS

    # 离屏虚拟屏幕通常只有 800×800，固定实际验收宽度。
    monkeypatch.setattr(MainWindow, "_enforce_window_visible", lambda self: None)
    monkeypatch.setattr(MainWindow, "_ensure_online_browse", lambda self: None)
    order = ("library", "history", "settings", "home", "umm", "workspace", "preview")
    sections = ("charts", "tools", "stats", "hero", "records", "tasks")
    def arrange(dialog):
        dialog.nav.populate(order)
        dialog.home.populate(sections, ("records", "hero"))
        dialog.accept()
        return dialog.result()

    monkeypatch.setattr(ModuleDialog, "exec", arrange)
    win = MainWindow(profile)
    try:
        win._manage_modules()
        assert win.modules.nav_order == order
        assert win.modules.home_order == sections
        assert win.modules.hidden_sections == ("hero", "records")
        assert win._workspace_page is win._history_page is win._library_page is None
    finally:
        win.close()

    win = MainWindow(Settings(profile.path))
    try:
        win.resize(1280, 860)
        win.show()
        def settle():
            for _ in range(5):
                QApplication.processEvents()
        settle()
        h = win.home
        assert h.hero.isHidden() and h.records_card.isHidden()
        assert not h.library_orbit._timer.isActive()
        assert h.charts_card.x() < h.tools_card.x()
        assert h.charts_card.y() < h._stat_frames[0].y() < h.continuation_card.y()
        assert win.nav_buttons["library"].toolTip().endswith("Ctrl+4")
        win._change_modules({"local"}, ["library"])
        settle()
        first = win.nav_buttons["library"]
        assert [b.key for b in first._siblings()] == ["library", "settings", "home"]
        first.setFocus()
        QTest.keyClick(first, Qt.Key.Key_Down)
        assert win.focusWidget() is win.nav_buttons["settings"]
        assert h.hero.isHidden() and h.charts_card.isVisible()
        win._change_modules(set(MODULES), DEFAULT_ACTIONS, hidden_sections=tuple(HOME_SECTIONS))
        settle()
        assert h._dashboard.count() == 0 and h.modules_button.isVisible()
        assert not any(w.isVisible() for w in (*h._cards.values(), *h._stat_frames, h.hero))
        assert win.modules.nav_order == order
        win._change_modules(set(MODULES), DEFAULT_ACTIONS, hidden_sections=(),
                            home_order=tuple(HOME_SECTIONS), nav_order=tuple(NAV_LABELS))
        settle()
        assert h.library_orbit._timer.isActive()
        assert h.hero.isVisible() and h.records_card.isVisible()
        assert h.hero.y() < h.continuation_card.y() < h.charts_card.y()
        assert win._workspace_page is win._history_page is win._library_page is None
    finally:
        win.close()


def test_layout_validation_and_save_failure(profile, monkeypatch):
    from adofai_publisher.modules import HOME_SECTIONS, NAV_LABELS, module_preferences
    nav = tuple(reversed(NAV_LABELS))
    prefs, damaged = module_preferences({"nav_order": nav, "home_order": ["hero"],
                                         "hidden_sections": ["tools", "tools"]})
    assert damaged and tuple(prefs["nav_order"]) == nav
    assert prefs["hidden_sections"] == [] and prefs["home_order"] == list(HOME_SECTIONS)
    manager = ModuleManager(profile)
    before = profile.as_dict()
    with pytest.raises(ValueError):
        manager.apply({"local"}, [], nav_order=("unknown",))
    def fail():
        raise OSError("synthetic")
    monkeypatch.setattr(profile, "save", fail)
    with pytest.raises(OSError):
        manager.apply({"local"}, [], nav_order=nav, hidden_sections=("hero",))
    assert manager.nav_order == tuple(NAV_LABELS) and not manager.hidden_sections
    assert profile.as_dict() == before
