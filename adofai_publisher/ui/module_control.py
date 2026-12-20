"""页面、任务与模块偏好的协调。"""
from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QMessageBox

from ..modules import ModuleManager, action_available
from .module_dialog import ModuleDialog


def choose_initial_modules(settings):
    """首次选择在主窗口构造前完成，避免触发自动登录。"""
    if settings.path.exists() or any(
        (settings.path.parent / name).exists()
        for name in ("draft.json", "records.json", "level_library.json", "download_queue.json")
    ):
        return True
    manager = ModuleManager(settings)
    dialog = ModuleDialog(manager.enabled, manager.actions, onboarding=True)
    while dialog.exec():
        try:
            manager.apply(dialog.enabled, dialog.actions, nav_order=dialog.nav_order,
                          home_order=dialog.home_order, hidden_sections=dialog.hidden_sections)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(dialog, "功能设置未保存", str(exc))
        else:
            return True
    return False


def allowed(window, key):
    manager = getattr(window, "modules", None)
    return manager is None or (manager.is_enabled(key) and key not in window._stopping_modules)


def worker_module(worker):
    name = type(worker).__name__
    if name.startswith(("Umm", "AdofaiTools")):
        return "mods"
    if name.startswith(("LevelScan", "GameOpen", "LevelOrganize", "ChartArchive")):
        return "local"
    if name.startswith(("TufMeta", "TufBrowse", "LevelLookup", "BatchLevel", "TufChart", "ChartDownload", "ARD")):
        return "online"
    if name.startswith(("Login", "SessionCheck", "BiliUpload", "TufSubmit", "TufReview", "TufSubmission")):
        return "publish"
    return None


class ModuleControl:
    def _apply_module_views(self):
        enabled = self.modules.enabled
        pages = self.modules.available_pages()
        self.sidebar.set_order(self.modules.nav_order)
        for key, button in self.nav_buttons.items():
            button.setVisible(key in pages)
        self._accounts.setVisible("publish" in enabled)
        if self._workspace_page is not None:
            self._workspace_page.set_modules(enabled)
        if self._library_page is not None:
            self._library_page.set_modules(enabled)
        self.settings_page.set_modules(enabled)
        if self._preview_page is not None:
            self._preview_page.set_modules(enabled)
        if self._umm_page is not None:
            self.umm.set_local_enabled("local" in enabled)
        self.home.set_modules(enabled, self.modules.available_actions(),
                              home_order=self.modules.home_order,
                              hidden_sections=self.modules.hidden_sections)
        if self.stack.currentWidget() not in [self.pages[key] for key in pages]:
            self._navigate("home")
        for key, page in self.pages.items():
            if self.stack.currentWidget() is page:
                self._update_module_title(key)
                break
        self._reload_hotkey()
        self._refresh_home()

    def _guide_page(self, action):
        # 上手路线不要求固定快捷操作，只能导航到已启用的页面。
        if action not in {"library", "online", "mods", "preview", "settings"}:
            return
        if not action_available(action, self.modules.enabled):
            return
        if action in ("library", "online"):
            self.open_page("library", "local" if action == "library" else "online")
        else:
            self._navigate("umm" if action == "mods" else action)

    def _module_action(self, action):
        if action == "modules":
            self._manage_modules()
        elif action not in self.modules.available_actions() and action != "tasks":
            return
        elif action == "game":
            self._launch_game()
        elif action == "tasks":
            self._show_download_tasks()
        elif action in ("library", "online"):
            self.open_page("library", "local" if action == "library" else "online")
        else:
            self._navigate("umm" if action == "mods" else action)

    def _manage_modules(self):
        if self._stopping_modules:
            self.toast.show_message("正在等待任务退出，请稍候。", "warn")
            return
        dialog = ModuleDialog(self.modules.enabled, self.modules.actions, self,
                              nav_order=self.modules.nav_order, home_order=self.modules.home_order,
                              hidden_sections=self.modules.hidden_sections)
        if dialog.exec():
            self._change_modules(dialog.enabled, dialog.actions, nav_order=dialog.nav_order,
                                 home_order=dialog.home_order, hidden_sections=dialog.hidden_sections)

    def _change_modules(self, enabled, actions, *, nav_order=None, home_order=None,
                        hidden_sections=None):
        removed = self.modules.enabled.difference(enabled)
        if self._stopping_modules or self._closing:
            return
        if "create" in removed:
            if self._obs_active or self._obs_launch_timer.isActive():
                self.toast.show_message("请先结束 OBS 操作或录制。", "warn")
                return
            self._sync_workspace()
            if self.settings.get("restore_last_draft") and not self._persist_draft():
                return
            self._save_timer.stop()
        workers = [worker for thread, worker in self._jobs.items()
                   if thread.isRunning() and worker_module(worker) in removed]
        if "online" in removed:
            workers.extend(w for w in self._download_workers.values() if w not in workers)
        if any(not callable(getattr(worker, "cancel", None)) or type(worker).__name__ in {
            "BiliUploadWorker", "TufSubmitWorker", "UmmActionWorker", "LevelOrganizeWorker",
            "ChartArchiveWorker", "GameOpenWorker",
        } for worker in workers):
            self.toast.show_message("相关任务正在执行，请等任务完成后再停用。", "warn", 6000)
            return
        if workers:
            if QMessageBox.question(self, "停用功能", "取消相关任务，等待任务退出后停用所选功能？") != QMessageBox.StandardButton.Yes:
                return
            self._stopping_modules = removed
            for worker in workers:
                worker.cancel()

        def finish():
            if self._closing:
                return
            if (any(thread.isRunning() and worker_module(worker) in removed
                    for thread, worker in self._jobs.items())
                    or ("online" in removed and self._download_threads)):
                QTimer.singleShot(100, self, finish)
                return
            self._stopping_modules = frozenset()
            try:
                self.modules.apply(enabled, actions, nav_order=nav_order,
                                   home_order=home_order, hidden_sections=hidden_sections)
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self, "功能设置未保存", str(exc))
                return
            if "publish" in enabled:
                self._refresh_history()
            self._apply_module_views()
            self.toast.show_message("功能与个性化设置已保存", "ok")

        finish()
