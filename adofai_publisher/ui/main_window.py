from __future__ import annotations

import logging
import os
import shutil
import stat
import sys
import threading
import time
from pathlib import Path
from copy import deepcopy
from dataclasses import replace
from typing import Any

from PySide6.QtCore import QEvent, Qt, QThread, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from .. import __version__
from ..modules import ModuleManager
from .module_control import ModuleControl, allowed
from ..accuracy import format_accuracy
from ..adofaitools import clear_token, load_token
from ..ard_parser import ARDProfile
from ..browser import (
    build_diagnostics,
    clean_browser_error,
    friendly_browser_error,
    redact_secrets,
)
from ..compliance import check_draft
from ..continuation import ContinuationItem, build_continuations
from ..config import (
    DEFAULT_SETTINGS,
    Settings,
    base_dir,
    browser_profile_dir,
    level_dir,
    organize_history_dir,
    preview_dir,
)
from ..download_tasks import (
    ACTIVE_STATUSES,
    STATUS_CANCELLING,
    STATUS_PENDING,
    DownloadQueue,
    DownloadTask,
    load_queue,
    save_queue,
)
from ..game_bridge import (
    GameBridgeError,
    chart_file_from_entry,
    get_bridge_status,
    install_bridge_mod,
)
from ..hotkey import GlobalHotkey, bring_window_to_front
from ..histdb import HistoryDB
from ..level_paths import category_for_path
from ..level_library import (
    LibraryConflictError,
    LevelLibraryDB,
    is_archive_source,
    local_fields_from_profile,
    parse_chart_source,
)
from ..level_organizer import (
    OrganizePlan,
    infer_organize_root,
    latest_manifest,
    list_organize_manifests,
)
from ..models import Draft, LevelInfo
from ..obs_launcher import (
    OBS_SEARCH_LOCATIONS,
    find_obs_executable,
    is_obs_running,
    launch_obs,
)
from ..obs_ws import ObsClient
from ..resources import icon_path
from ..sav import check_strict
from ..self_update import (
    SelfUpdateCancelled,
    find_checksum_asset,
    install_target,
    pick_exe_asset,
)
from ..update_handoff import prepare_install_helper as launch_install_helper
from ..submission_status import is_tuf_submitted, next_status_after_bvid
from ..tuf_submitter import (
    DEFAULT_ADOFIA_VERSION,
    format_judgement_summary,
    prepare_submission_judgements,
)
from ..umm import UmmError, launch_game
from ..updates import UpdateError, normalize_repo
from ..wizard_state import (
    clear_draft,
    draft_recovery_info,
    draft_to_record,
    load_draft,
    save_draft,
)
from ..workers import (
    ARDProfileWorker,
    BatchLevelLookupWorker,
    BiliUploadWorker,
    ChartDownloadWorker,
    ChartArchiveWorker,
    GameOpenWorker,
    LevelLookupWorker,
    LevelOrganizePreviewWorker,
    LevelOrganizeWorker,
    LevelScanWorker,
    LoginWorker,
    SessionCheckWorker,
    TufBrowseWorker,
    TufChartAnalyzeWorker,
    TufMetaWorker,
    TufReviewSyncWorker,
    TufSubmissionListWorker,
    TufSubmitWorker,
    AdofaiToolsLoginWorker,
    AdofaiToolsDownloadWorker,
    AdofaiToolsListWorker,
    AdofaiToolsDetailWorker,
    UmmActionWorker,
    UmmUpdateWorker,
    UpdateCheckWorker,
    UpdateDownloadWorker,
    UpdateVerifyWorker,
)
from .batch_bind import BatchBindDialog
from .chart_library import (
    ChartDetailDialog,
    ChartItem,
    ChartLibraryPage,
    ChartVariantSwitchWorker,
    needs_background_variant_io,
    pending_charts,
    submitted_record_index,
    SubmissionQueueDialog,
)
from .chart_analyzer import ChartAnalyzerDialog
from .collection_manager import CollectionManagerDialog
from .disk_organizer import DiskOrganizerDialog
from .download_center import DownloadTasksDialog
from .home_page import HomePage
from .organize_history import OrganizeHistoryDialog
from .pages import (
    HistoryPage,
    LevelProfileDialog,
    PreviewPage,
    SettingsPage,
    TufSubmissionListDialog,
    WorkspacePage,
)
from .shell import AnimatedStack, SideBar, StatusLine
from .theme import active_theme, apply_appearance, text_scale, theme_bus
from .appearance import BackgroundWidget
from .umm_page import UmmPage
from .widgets import Toast, chip
from .window_placement import (
    DEFAULT_WINDOW_SIZE,
    MIN_WINDOW_SIZE,
    Placement,
    Rect,
    rect_from_value,
    recover_window_rect,
    resolve_window_rect,
)

NAV_ITEMS = [
    ("home", "⌂", "首页", "工具箱首页", "常用操作、待续办与最近动态。"),
    ("workspace", "◈", "工作台", "投稿工作台", "视频与封面 → 谱面与成绩 → 文案预览与发布。"),
    ("preview", "✦", "文案预览", "文案预览", "B 站与 TUF 的最终字段，一眼核对。"),
    ("history", "☰", "历史", "投稿历史", "随时载入旧记录，复用文案与判定。"),
    ("library", "▤", "谱面库", "在线 TUF / 本地谱面", "浏览、筛选、下载与管理 TUF 谱面。"),
    ("umm", "⬡", "模组", "内置 UMM 模组加载器", "一键安装 UMM 与 ADOFAI 相关 mod。"),
    ("settings", "⚙", "设置", "设置", "浏览器、模板、账号、OBS 与软件更新。"),
]


def is_safe_profile_path(profile: str | Path, root: Path | None = None) -> bool:
    root_path = (root or base_dir()).resolve()
    target = Path(profile).resolve()
    return root_path in target.parents


def _post_to_ui_thread(owner: QWidget, callback: Any, *args: Any) -> None:
    """Schedule a worker-originated callback on the owner's event loop."""
    QTimer.singleShot(0, owner, lambda: callback(*args))


def _warn_if_not_ui_thread(what: str) -> bool:
    """后台线程直接碰 Qt 控件会触发原生崩溃（0xc0000005），这里只记日志。

    返回 True 表示当前不在主线程。调用方应跳过界面更新，但继续跑下载逻辑，
    绝不抛异常打断后台任务。
    """
    app = QApplication.instance()
    if app is None or QThread.currentThread() is app.thread():
        return False
    logging.getLogger("adofai").warning(
        "%s 在非主线程执行，已跳过这次界面刷新", what
    )
    return True


class MainWindow(ModuleControl, QMainWindow):
    def __init__(self, settings: Settings) -> None:
        super().__init__()
        self.settings = settings
        self.modules = ModuleManager(settings)
        self._stopping_modules = frozenset()
        self._obs_active = False
        self._initializing = True
        self._reported_recovery_backups: set[str] = set()
        self._storage_errors: dict[str, str] = {}
        self.db = HistoryDB()
        self.draft = load_draft() if settings.get("restore_last_draft") else None
        self.draft = self.draft or Draft(partition=settings.get("default_partition") or "单机游戏")
        self._jobs: dict[QThread, Any] = {}
        self._archive_jobs: set[str] = set()
        self._download_queue = DownloadQueue(max_active=2)
        self._download_workers: dict[str, ChartDownloadWorker] = {}
        self._download_threads: dict[str, QThread] = {}
        self._download_attempts: dict[str, object] = {}
        self._download_dialog: DownloadTasksDialog | None = None
        # 关闭流程中为 True：worker.cancel() 触发的 cancelled/failed 回调
        # 不能覆盖 closeEvent 刚给未完成任务设好的「等待中」。
        self._closing = False
        self._close_decision_active = False
        self._deferred_download_outcomes: dict[str, tuple[str, str]] = {}
        self._download_dispatch_deferred = False
        self._deferred_update_outcome: tuple[str, str] | None = None
        self._current_history_id = ""
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(700)
        self._save_timer.timeout.connect(self._persist_draft)
        self._busy = False
        self._browser_job = ""
        self._profile_thread: QThread | None = None
        self._active_browser_worker: Any = None
        self._active_upload_worker: BiliUploadWorker | None = None
        self._active_upload_thread: QThread | None = None
        self._batch_worker: BatchLevelLookupWorker | None = None
        self._batch_thread: QThread | None = None
        self._batch_dialog: BatchBindDialog | None = None
        self._batch_token: object | None = None
        self._organize_previews: dict[DiskOrganizerDialog, tuple[object, LevelOrganizePreviewWorker]] = {}
        self._variant_switches: dict[ChartDetailDialog, dict[str, Any]] = {}
        self._tuf_list_dialog: Any = None
        self._tuf_list_worker: TufSubmissionListWorker | None = None
        # 最近一次浏览器/登录失败原文，设置页「复制诊断信息」会带上（脱敏后）。
        self._last_login_error = ""
        self._meta_loading = False
        self._meta_failed = False
        self._online_browse_deferred = False
        self._umm_update_worker: UmmUpdateWorker | None = None
        self._umm_action_worker: UmmActionWorker | None = None
        self._umm_action = ""
        self._update_check_worker: UpdateCheckWorker | None = None
        self._startup_update_deferred = False
        self._update_verify_worker: UpdateVerifyWorker | None = None
        self._update_verify_dialog: QProgressDialog | None = None
        self._update_download_worker: UpdateDownloadWorker | None = None
        # 最近一次检查结果（下载安装包时要用其中的 assets）。
        self._update_result: dict[str, Any] = {}
        # 已下载并校验、等待退出后替换的更新包。
        self._pending_update: dict[str, Any] | None = None
        self._rejected_update: dict[str, Any] | None = None
        self._install_update_on_close = False
        self._tools_login_worker: AdofaiToolsLoginWorker | None = None
        self._obs = ObsClient(self)
        self._obs_launch_timer = QTimer(self)
        self._obs_launch_timer.setSingleShot(True)
        self._obs_launch_timer.setInterval(5000)
        self._obs_launch_timer.timeout.connect(self._obs_test_connection)
        self._startup_update_timer = QTimer(self)
        self._startup_update_timer.setSingleShot(True)
        self._startup_update_timer.setInterval(4000)
        self._startup_update_timer.timeout.connect(self._check_updates_on_startup)
        self._hotkey = GlobalHotkey(self)
        self._hotkey.activated.connect(self._on_hotkey_activated)
        self._hotkey_started = False
        self._active_workers = 0
        self._styleguide_page = None

        self.setWindowTitle("ADOFAI GO")
        self.setWindowIcon(QIcon(str(icon_path())))
        self._window_state_applied = False
        self._visibility_timer = QTimer(self)
        self._visibility_timer.setSingleShot(True)
        self._visibility_timer.setInterval(100)
        self._visibility_timer.timeout.connect(self._enforce_window_visible)
        self._placement_screens: list[Any] = []
        self._restore_maximized = bool(self.settings.get("window_maximized"))
        self._restore_window_geometry()
        self._build_ui()
        self._download_save_error_shown = False
        self._download_save_timer = QTimer(self)
        self._download_save_timer.setSingleShot(True)
        self._download_save_timer.setInterval(1000)
        self._download_save_timer.timeout.connect(self._save_download_queue)
        self._download_ui_timer = QTimer(self)
        self._download_ui_timer.setSingleShot(True)
        self._download_ui_timer.setInterval(50)
        self._download_ui_timer.timeout.connect(self._sync_download_ui)
        self._restore_download_queue()
        theme_bus().changed.connect(self._on_theme_changed)
        self._apply_theme()
        if self.modules.enabled & {"online", "local"}:
            self._persist_inferred_level_root()
        self._bind_shortcuts()
        self._load_initial_draft()
        if allowed(self, "publish"):
            self._refresh_history()
        self._restore_pending_update()
        self._initializing = False
        self._apply_module_views()
        if self.modules.damaged:
            self.toast.show_message("功能配置异常，请在功能与个性化中恢复默认布局。", "warn", 9000)
        self._show_data_recovery_status()
        shutil.rmtree(preview_dir(), ignore_errors=True)
        if allowed(self, "publish") and os.environ.get("ADOFAI_NO_AUTOLOGIN") != "1":
            QTimer.singleShot(400, self._check_login)
        if bool(self.settings.get("auto_check_updates", True)):
            self._startup_update_timer.start()

    # ---- 窗口位置 -------------------------------------------------------
    # 位置由我们自己保存和恢复，不再交给 Windows / Qt 猜。保存的矩形是窗口
    # 客户区的屏幕坐标；恢复前用纯函数 window_placement 校验，屏幕断开或
    # 坐标跑到屏幕外时回落到主屏居中。

    def _screen_rects(self) -> tuple[list[Rect], int]:
        screens = QGuiApplication.screens()
        rects = []
        for screen in screens:
            geometry = screen.availableGeometry()
            rects.append(Rect(geometry.x(), geometry.y(), geometry.width(), geometry.height()))
        primary = QGuiApplication.primaryScreen()
        primary_index = 0
        for index, screen in enumerate(screens):
            if screen is primary:
                primary_index = index
                break
        return rects, primary_index

    def _resolve_placement(
        self,
        saved: Rect | None,
        screens: tuple[list[Rect], int] | None = None,
    ) -> Placement:
        rects, primary_index = screens or self._screen_rects()
        return resolve_window_rect(
            saved,
            rects,
            primary_index=primary_index,
            default_size=DEFAULT_WINDOW_SIZE,
            min_size=MIN_WINDOW_SIZE,
        )

    def _apply_placement(self, placement: Placement) -> None:
        rect = placement.rect
        self.setMinimumSize(*placement.minimum_size)
        self.setGeometry(rect.x, rect.y, rect.width, rect.height)

    def _restore_window_geometry(self) -> None:
        saved = rect_from_value(self.settings.get("window_rect"))
        placement = self._resolve_placement(saved)
        if placement.fell_back and saved is not None:
            logging.getLogger("adofai").info(
                "上次的窗口位置 %s 已不在任何屏幕内，改在主屏居中显示", saved.as_list()
            )
        self._apply_placement(placement)

    def _window_rect_for_settings(self) -> Rect:
        # 最大化/最小化时 geometry() 不是用户想要的普通矩形，用 normalGeometry()。
        if self.isMaximized() or self.isMinimized() or self.isFullScreen():
            geometry = self.normalGeometry()
        else:
            geometry = self.geometry()
        return Rect(geometry.x(), geometry.y(), geometry.width(), geometry.height())

    def _save_window_state(self) -> None:
        rect = self._window_rect_for_settings()
        if rect.is_empty:
            return
        self.settings.set("window_rect", rect.as_list())
        self.settings.set("window_maximized", self.isMaximized())
        self.settings.save()

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        self.setWindowIcon(QIcon(str(icon_path())))
        if self._window_state_applied:
            return
        self._window_state_applied = True
        handle = self.windowHandle()
        if handle is not None:
            handle.screenChanged.connect(self._schedule_window_visibility_check)
        app = QGuiApplication.instance()
        if app is not None:
            app.screenAdded.connect(self._watch_window_screens)
            app.screenRemoved.connect(self._watch_window_screens)
        self._watch_window_screens()
        if self._restore_maximized:
            self.showMaximized()
        # 窗口管理器可能在 show 时改写位置，下一轮事件循环按真实边框再校准一次。
        QTimer.singleShot(0, self, self._enforce_window_visible)

    def _watch_window_screens(self, *_args: Any) -> None:
        screens = QGuiApplication.screens()
        # 不保留已拔出显示器的失效 Qt 包装对象。
        self._placement_screens = [s for s in self._placement_screens if s in screens]
        for screen in screens:
            if screen in self._placement_screens:
                continue
            self._placement_screens.append(screen)
            screen.availableGeometryChanged.connect(self._schedule_window_visibility_check)
            screen.geometryChanged.connect(self._schedule_window_visibility_check)
            screen.logicalDotsPerInchChanged.connect(self._schedule_window_visibility_check)
        self._schedule_window_visibility_check()

    def _schedule_window_visibility_check(self, *_args: Any) -> None:
        if getattr(self, "_window_state_applied", False) and not self._closing:
            self._visibility_timer.start()

    def _enforce_window_visible(self) -> None:
        if self._closing or self.isMaximized() or self.isMinimized() or self.isFullScreen():
            return
        # 拖动尚未松手时不和窗口管理器抢位置。
        if QApplication.mouseButtons() != Qt.MouseButton.NoButton:
            self._schedule_window_visibility_check()
            return
        frame = self.frameGeometry()
        current = Rect(frame.x(), frame.y(), frame.width(), frame.height())
        extra_width = max(0, current.width - self.width())
        extra_height = max(0, current.height - self.height())
        # Qt 的 frame/client/availableGeometry 均使用逻辑像素，不再乘 DPI。
        border = 0
        if sys.platform == "win32" and QGuiApplication.platformName() == "windows":
            border = max(0, self.geometry().x() - frame.x())
        placement = recover_window_rect(
            current, self._screen_rects()[0],
            min_size=(MIN_WINDOW_SIZE[0] + extra_width, MIN_WINDOW_SIZE[1] + extra_height),
            invisible_border=border,
        )
        minimum = (max(1, placement.minimum_size[0] - extra_width),
                   max(1, placement.minimum_size[1] - extra_height))
        if (self.minimumWidth(), self.minimumHeight()) != minimum:
            self.setMinimumSize(*minimum)
        target = placement.rect
        width = max(1, target.width - extra_width)
        height = max(1, target.height - extra_height)
        if (width, height) != (self.width(), self.height()):
            self.resize(width, height)
        if (target.x, target.y) != (current.x, current.y):
            self.move(target.x, target.y)

    def _build_ui(self) -> None:
        self._appearance_preview: dict[str, Any] | None = None
        root = BackgroundWidget()
        self.background = root
        root.setObjectName("AppRoot")
        self.setCentralWidget(root)
        root_layout = QHBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        self.sidebar = SideBar(
            [(key, label) for key, _icon, label, _title, _subtitle in NAV_ITEMS]
        )
        self.sidebar.navigate.connect(self._navigate)
        self.nav_buttons = self.sidebar.buttons
        self.nav_group = self.sidebar.group

        content_wrap = QWidget()
        content_wrap.setObjectName("ContentWrap")
        wrap_layout = QVBoxLayout(content_wrap)
        wrap_layout.setContentsMargins(10, 10, 10, 10)
        wrap_layout.setSpacing(0)

        sheet = QFrame()
        sheet.setObjectName("ContentSheet")
        main_layout = QVBoxLayout(sheet)
        main_layout.setContentsMargins(1, 1, 1, 1)
        main_layout.setSpacing(0)
        wrap_layout.addWidget(sheet, 1)

        top_bar = QFrame()
        top_bar.setObjectName("TopBar")
        top_layout = QHBoxLayout(top_bar)
        top_layout.setContentsMargins(28, 14, 24, 14)
        top_layout.setSpacing(12)
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        self.page_title = QLabel("投稿工作台")
        self.page_title.setObjectName("PageTitle")
        self.page_subtitle = QLabel("视频与封面 → 谱面与成绩 → 文案预览与发布。")
        self.page_subtitle.setObjectName("PageSubtitle")
        self.page_subtitle.setWordWrap(True)
        title_box.addWidget(self.page_title)
        title_box.addWidget(self.page_subtitle)
        top_layout.addLayout(title_box, 1)
        self.bili_chip = chip("B 站：未检测", clickable=True)
        self.tuf_chip = chip("TUF：未检测", clickable=True)
        for login_chip in (self.bili_chip, self.tuf_chip):
            login_chip.setToolTip("点击前往设置登录")
            login_chip.clicked.connect(self._open_login_settings)
        self._accounts = accounts = QWidget()
        account_layout = QHBoxLayout(accounts)
        account_layout.setContentsMargins(0, 0, 0, 0)
        account_layout.setSpacing(6)
        account_layout.addWidget(self.bili_chip)
        account_layout.addWidget(self.tuf_chip)
        self.check_button = QPushButton("检查登录")
        self.check_button.setObjectName("GhostButton")
        self.check_button.clicked.connect(self._on_check_button)
        account_menu = QMenu(self)
        self._account_status_action = account_menu.addAction("")
        self._account_status_action.setEnabled(False)
        account_menu.aboutToShow.connect(
            lambda: self._account_status_action.setText(
                f"{self.bili_chip.text()} · {self.tuf_chip.text()}"
            )
        )
        check_action = QWidgetAction(account_menu)
        check_action.setDefaultWidget(self.check_button)
        account_menu.addAction(check_action)
        account_menu.addAction("账号与浏览器设置", self._open_login_settings)
        self.account_menu_button = QToolButton()
        self.account_menu_button.setText("账号")
        self.account_menu_button.setAccessibleName("账号操作")
        self.account_menu_button.setToolTip("检查登录、账号与浏览器设置")
        self.account_menu_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.account_menu_button.setMenu(account_menu)
        account_layout.addWidget(self.account_menu_button)
        top_layout.addWidget(accounts)
        self.help_button = QPushButton("帮助与反馈")
        self.help_button.setObjectName("GhostButton")
        self.help_button.setAccessibleName("帮助与反馈")
        self.help_button.setToolTip("查看操作指引、复制反馈模板（F1）")
        self.help_button.clicked.connect(self._open_help)
        top_layout.addWidget(self.help_button)
        main_layout.addWidget(top_bar)
        # 谱面库与工作台收紧页眉，把空间留给列表和阶段编辑区。
        self._top_bar = top_bar
        self._top_bar_layout = top_layout
        self._top_bar_title_box = title_box
        self._top_bar_compact = False

        self.stack = AnimatedStack()
        self.home = HomePage()
        from .home_controls import HomeControls
        self.home_controls = HomeControls(self)
        self.home.resumeDraftRequested.connect(lambda: self._navigate("workspace"))
        self.home.continuationRequested.connect(self._open_continuation_item)
        self.home.continuationCancelRequested.connect(self._cancel_continuation_item)
        self.home.continuationRemoveRequested.connect(self._remove_continuation_item)
        self.home.continuationRestoreRequested.connect(self._restore_continuation_items)
        self.home.newDraftRequested.connect(self._new_draft)
        self._workspace_page = None
        self._workspace_accounts: tuple[bool, bool, str] | None = None
        self._preview_page = None
        self._history_page = None
        self._history_error = ""
        self.library_db = LevelLibraryDB()
        self._library_page = None
        self._scan_report: dict[str, Any] | None = None
        self._umm_page = None
        self._hotkey_status = None
        self.settings_page = SettingsPage(self.settings)
        self.settings_page.restore_data_callback = self._restore_user_data
        self.settings_page.appearancePreviewRequested.connect(self._preview_appearance)
        self.settings_page.appearancePreviewCancelled.connect(self._cancel_appearance_preview)
        self.pages = {
            "home": self.home,
            "workspace": QWidget(),
            "preview": QWidget(),
            "history": QWidget(),
            "library": QWidget(),
            "umm": QWidget(),
            "settings": self.settings_page,
        }
        for key, _icon, _label, _title, _subtitle in NAV_ITEMS:
            self.stack.addWidget(self.pages[key])
        main_layout.addWidget(self.stack, 1)

        self.status_line = StatusLine()
        self.status_line.set_meta(f"ADOFAI GO v{__version__} · 本地运行")
        main_layout.addWidget(self.status_line)

        root_layout.addWidget(self.sidebar)
        root_layout.addWidget(content_wrap, 1)

        self.status_line.show_message("就绪")
        self.toast = Toast(self)

        self.home.queueRequested.connect(self._open_submission_queue)
        self.home.analyzeRequested.connect(self._open_chart_analyzer)
        self.home.browseTufRequested.connect(
            lambda: self.open_page("library", "online")
        )
        self.home.importRequested.connect(self._import_level_dir)
        self.home.batchBindRequested.connect(self._open_batch_bind)
        self.home.organizeRequested.connect(self._open_disk_organizer)
        self.home.openDirRequested.connect(self._open_level_dir)
        self.home.ummRequested.connect(lambda: self._navigate("umm"))
        self.home.launchGameRequested.connect(self._launch_game)
        self.home.chartRequested.connect(self._show_chart_detail)
        self.home.personalRequested.connect(self._open_personal_library)
        self.home.recordRequested.connect(self._load_record)
        self.home.guideWorkspaceRequested.connect(lambda: self._navigate("workspace"))
        self.home.guidePageRequested.connect(self._guide_page)
        self.home.obsLaunchRequested.connect(self._obs_launch)
        self.home.obsSettingsRequested.connect(self._open_obs_settings)
        self.home.actionRequested.connect(self._module_action)
        self.settings_page.modulesRequested.connect(self._manage_modules)
        self.settings_page.persist_settings_callback = self._save_settings
        self.settings_page.loginRequested.connect(self._login)
        self.settings_page.clearLoginRequested.connect(self._clear_login_data)
        self.settings_page.diagnosticsRequested.connect(self._copy_diagnostics)
        self.settings_page.savRequested.connect(self._check_sav)
        self.settings_page.obsLaunchRequested.connect(self._obs_launch)
        self.settings_page.obsTestRequested.connect(self._obs_test_connection)
        self.settings_page.obsStartRequested.connect(self._obs_start_recording)
        self.settings_page.obsStopRequested.connect(self._obs_stop_recording)
        self.settings_page.obsOpenFolderRequested.connect(self._open_folder)
        self.settings_page.updateCheckRequested.connect(self._check_update)
        self.settings_page.updateOpenRequested.connect(self._open_update_page)
        self.settings_page.updateInstallRequested.connect(self._start_update_download)
        self.settings_page.updateCancelRequested.connect(self._cancel_update_download)

        self._obs.test_succeeded.connect(self._on_obs_test_ok)
        self._obs.record_started.connect(self._on_obs_record_started)
        self._obs.record_stopped.connect(self._on_obs_record_stopped)
        self._obs.failed.connect(self._on_obs_failed)

    def _install_page(self, key, page):
        placeholder = self.pages[key]
        index = self.stack.indexOf(placeholder)
        self.stack.removeWidget(placeholder)
        placeholder.deleteLater()
        self.pages[key] = page
        self.stack.insertWidget(index, page)

    @property
    def workspace(self) -> WorkspacePage:
        if self._workspace_page is not None:
            return self._workspace_page
        page = WorkspacePage(self.settings)
        page.set_modules(self.modules.enabled)
        page.step_bar.set_theme(active_theme())
        page.set_navigation_button_geometry()
        # 回填时控件会发出 changed，接线前完成，避免将半份表单写回草稿。
        page.load_draft(self.draft)
        if allowed(self, "publish"):
            page.set_recent(self.db.all())
        if self._workspace_accounts is not None:
            page.publish_panel.set_accounts(*self._workspace_accounts)
            page.set_account_state(*self._workspace_accounts)
        page.changed.connect(self._on_draft_changed)
        page.lookupRequested.connect(self._lookup_level)
        page.previewRequested.connect(self._open_preview)
        page.recentRequested.connect(self._load_record)
        page.uploadRequested.connect(self._start_upload)
        page.tufRequested.connect(self._start_tuf)
        page.bvidCommitted.connect(self._on_bvid_committed)
        page.publish_panel.manualDoneRequested.connect(self._on_manual_done)
        page.publish_panel.manualCancelRequested.connect(self._on_manual_cancel)
        page.historyRequested.connect(lambda: self._navigate("history"))
        page.draftRestoreRequested.connect(self._resume_saved_draft)
        page.loginCheckRequested.connect(self._check_login)
        page.openBiliRequested.connect(
            lambda: QDesktopServices.openUrl(
                QUrl("https://member.bilibili.com/platform/upload/video/frame")
            )
        )
        page.publish_panel.reviewSyncRequested.connect(self._sync_review)
        self._workspace_page = page
        self.draft = page.collect()
        self.modules.ensure_loaded("create")
        self._install_page("workspace", page)
        return page

    @property
    def publish_panel(self):
        return self.workspace.publish_panel

    def _update_workspace_accounts(self, bili: bool, tuf: bool, tuf_error: str = "") -> None:
        self._workspace_accounts = (bili, tuf, tuf_error)
        if self._workspace_page is not None:
            self._workspace_page.publish_panel.set_accounts(bili, tuf, tuf_error)
            self._workspace_page.set_account_state(bili, tuf, tuf_error)

    def _replace_draft(self, draft: Draft) -> None:
        self.draft = draft
        if self._workspace_page is not None:
            self._workspace_page.load_draft(draft)
        else:
            # 未创建编辑器时没有 changed 信号，仍需更新首页和安排草稿保存。
            self._on_draft_changed()

    @property
    def history(self):
        if self._history_page is not None:
            return self._history_page
        page = HistoryPage()
        page.loadRequested.connect(self._load_record)
        page.deleteRequested.connect(self._delete_record)
        page.refreshRequested.connect(self._refresh_history)
        page.clearRequested.connect(self._clear_history)
        page.reviewSyncRequested.connect(self._sync_review)
        page.tufListRequested.connect(self._open_tuf_submission_list)
        page.set_records(self.db.all())
        page.set_error(self._history_error)
        page.review_sync_button.setEnabled(self._browser_job != "review")
        page.tuf_list_button.setEnabled(self._browser_job != "tuf-list")
        self._history_page = page
        self.modules.ensure_loaded("publish")
        self._install_page("history", page)
        return page

    @property
    def library(self):
        if self._library_page is not None:
            return self._library_page
        page = ChartLibraryPage()
        page.set_modules(self.modules.enabled)
        page.set_theme(active_theme())
        if allowed(self, "publish"):
            page.set_submitted_records(self.db.all())
        self._populate_library(page)
        page.set_download_tasks(self._download_queue.tasks())
        page.refreshRequested.connect(self._refresh_library)
        page.searchRequested.connect(self._browse_tuf)
        page.online_button.clicked.connect(self._resume_online_browse)
        page.loadMoreRequested.connect(self._browse_tuf_more)
        page.downloadRequested.connect(self._download_library_card)
        page.downloadTasksRequested.connect(self._show_download_tasks)
        page.detailRequested.connect(self._show_chart_detail)
        page.queueRequested.connect(self._open_submission_queue)
        page.profileRequested.connect(self._show_level_profile)
        page.importRequested.connect(self._import_level_dir)
        page.rescanRequested.connect(lambda: self._import_level_dir(force_rescan=True))
        page.reportRequested.connect(self._show_scan_report)
        page.personalRequested.connect(self._edit_personal)
        page.report_action.setEnabled(self._scan_report is not None)
        page.gameOpenRequested.connect(self._open_chart_in_game)
        page.publishRequested.connect(self._start_submission_from_level)
        page.locateRequested.connect(self._locate_chart_source)
        page.pruneRequested.connect(self._prune_library)
        page.openDirRequested.connect(self._open_level_dir)
        page.redownloadRequested.connect(self._redownload_library_entry)
        page.deleteRequested.connect(self._delete_library_entry)
        page.deleteManyRequested.connect(self._delete_library_entries)
        page.batchBindRequested.connect(self._open_batch_bind)
        page.manageCollectionsRequested.connect(self._manage_collections)
        page.diskOrganizeRequested.connect(self._open_disk_organizer)
        page.organizeHistoryRequested.connect(
            self._open_organize_history_from_library
        )
        self._library_page = page
        for module in ("online", "local"):
            self.modules.ensure_loaded(module)
        self._install_page("library", page)
        return page

    @property
    def preview(self):
        if self._preview_page is None:
            page = PreviewPage(self.settings)
            page.editRequested.connect(self._edit_draft)
            page.publishRequested.connect(self._open_publish)
            page.set_modules(self.modules.enabled)
            self._preview_page = page
            self.modules.ensure_loaded("create")
            self._install_page("preview", page)
        return self._preview_page

    @property
    def umm(self):
        if self._umm_page is not None:
            return self._umm_page
        page = UmmPage(self.settings)
        page.set_local_enabled(allowed(self, "local"))
        self._umm_page = page
        self.modules.ensure_loaded("mods")
        self._install_page("umm", page)
        page.openFolderRequested.connect(
            lambda path: QDesktopServices.openUrl(QUrl.fromLocalFile(path))
        )
        page.openLogRequested.connect(
            lambda path: QDesktopServices.openUrl(QUrl.fromLocalFile(path))
        )
        page.launchRequested.connect(self._launch_game)
        page.updateRequested.connect(self._start_umm_update)
        page.updateCancelRequested.connect(self._cancel_umm_update)
        page.actionRequested.connect(self._start_umm_action)
        page.toolsLoginRequested.connect(self._login_adofaitools)
        page.toolsRefreshRequested.connect(self._load_adofaitools_mods)
        page.toolsDetailRequested.connect(self._load_adofaitools_detail)
        page.toolsDownloadRequested.connect(self._download_adofaitools_mod)
        page.hotkeyChanged.connect(self._reload_hotkey)
        page.hotkeyRecordingChanged.connect(self._hotkey.set_paused)
        if self._hotkey_status:
            page.set_hotkey_status(*self._hotkey_status)
        return page

    def _bind_shortcuts(self) -> None:
        QShortcut(QKeySequence("F1"), self, activated=self._open_help)
        QShortcut(QKeySequence("Ctrl+,"), self, activated=self._search_settings)
        find = QShortcut(QKeySequence("Ctrl+F"), self.settings_page, activated=self._search_settings)
        find.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        QShortcut(QKeySequence("Ctrl+N"), self, activated=self._new_draft)
        QShortcut(QKeySequence("Ctrl+J"), self, activated=self._shortcut_publish)
        for index, (key, *_rest) in enumerate(NAV_ITEMS):
            number = 0 if key == "home" else index
            QShortcut(
                QKeySequence(f"Ctrl+{number}"),
                self,
                activated=lambda _=False, k=key: self._navigate(k),
            )

    def _search_settings(self) -> None:
        if self.stack.currentWidget() is not self.settings_page:
            self._navigate("settings")
        if self.stack.currentWidget() is self.settings_page:
            self.settings_page.focus_search()

    def _open_help(self) -> None:
        from .help_dialog import HelpDialog

        if self._closing:
            return
        dialog = self.findChild(HelpDialog)
        if dialog is not None and dialog.isVisible():
            dialog.raise_()
            dialog.activateWindow()
            return
        HelpDialog(self).open()

    def _restore_user_data(self, plan: dict[str, Any], selected: set[str]) -> tuple[bool, str]:
        from ..data_restore import restore_backup
        from ..download_tasks import DownloadQueue
        from ..models import Draft
        self._prune_jobs()
        if (self._download_queue.active_tasks() or self._download_save_timer.isActive()
                or self._download_threads or any(thread.isRunning() for thread in self._jobs)):
            return False, "后台任务仍在运行，请先等待任务结束，再恢复数据。"
        try:
            # 先从已校验的恢复计划构造队列，避免写盘后再解析失败。
            restored_queue = None
            if "download_queue.json" in selected:
                value = next(item["value"] for item in plan["items"]
                             if item["path"] == "download_queue.json")
                restored_queue = DownloadQueue.from_dict(value, max_active=2)
            restored_draft = None
            if "draft.json" in selected:
                value = next(item["value"] for item in plan["items"] if item["path"] == "draft.json")
                restored_draft = Draft.from_dict(value, strict=True)
            previous_queue, previous_draft = self._download_queue, self.draft
            previous_settings, previous_modules = self.settings, self.modules
            save_pending = self._save_timer.isActive()

            def refresh(rollback: bool = False) -> None:
                # 先统一各页面持有的对象，再调用可能触发信号或失败的界面刷新。
                if restored_queue is not None:
                    self._download_queue = previous_queue if rollback else restored_queue
                if restored_draft is not None:
                    self.draft = previous_draft if rollback else restored_draft
                if "settings.json" in selected:
                    candidate = previous_settings if rollback else Settings(previous_settings.path)
                    if not rollback and (candidate.modules_damaged or candidate.recovery_error):
                        raise ValueError("恢复后的设置无法正常读入。")
                    self.settings = candidate
                    self.modules = previous_modules if rollback else ModuleManager(candidate)
                    for page in (self.settings_page, self._workspace_page, self._preview_page, self._umm_page):
                        if page is not None:
                            page.settings = candidate
                if "records.json" in selected:
                    self.db.load()
                if "level_library.json" in selected:
                    self.library_db.load(save_migration=False)
                if restored_draft is not None:
                    try:
                        self._replace_draft(self.draft)
                    finally:
                        if rollback and not save_pending:
                            self._save_timer.stop()
                if restored_queue is not None:
                    self._sync_download_ui()
                    self._refresh_home_continuations()
                if "records.json" in selected:
                    self._refresh_history()
                if "level_library.json" in selected:
                    self._refresh_library()
                if restored_draft is not None:
                    self._refresh_home()
                if "settings.json" in selected:
                    self.settings_page.load()
                    self._apply_module_views()
                    self._apply_theme()

            result = restore_backup(
                plan, selected, local_settings=previous_settings.as_dict(),
                apply_runtime=refresh, rollback_runtime=lambda: refresh(rollback=True),
            )
        except Exception as exc:
            logging.getLogger("adofai").exception("受控恢复失败")
            return False, f"恢复未完成：{exc}"
        return True, f"已恢复 {len(result['restored'])} 个文件。\n恢复前数据保存在：{result['safety_backup']}\n不会自动恢复登录凭据或执行撤销计划。"

    def start_hotkey_listener(self) -> None:
        self._hotkey_started = True
        self._reload_hotkey()

    def _reload_hotkey(self) -> None:
        if not self._hotkey_started:
            return
        if not allowed(self, "local") or not bool(self.settings.get("game_hotkey_enabled", True)):
            self._hotkey.stop()
            self._hotkey_status = ("已关闭", False)
            if self._umm_page is not None:
                self.umm.set_hotkey_status(*self._hotkey_status)
            return
        hotkey = str(self.settings.get("game_hotkey") or DEFAULT_SETTINGS["game_hotkey"])
        ok, message = self._hotkey.start(hotkey)
        self._hotkey_status = (message, ok)
        if self._umm_page is not None:
            self.umm.set_hotkey_status(message, ok)

    def _on_hotkey_activated(self) -> None:
        if not allowed(self, "local"):
            return
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()
        QTimer.singleShot(
            0,
            lambda: bring_window_to_front(int(self.winId())),
        )

    def _load_initial_draft(self) -> None:
        self._navigate("home")
        if allowed(self, "create") and (self.draft.video_path or self.draft.level or self.draft.title):
            self.toast.show_message("已恢复上次未完成的投稿草稿", "ok")

    def open_page(self, key: str, tab: str = "", *, stage: str = "") -> None:
        if key == "styleguide":
            self._open_styleguide()
            return
        if key in {"analyzer", "analyze"}:
            self._navigate("home")
            QTimer.singleShot(0, self._open_chart_analyzer)
            return
        if key in self.pages:
            self._navigate(key)
            if self.stack.currentWidget() is not self.pages[key]:
                return
            if key == "library" and tab:
                self.library.show_tab(tab)
            elif key == "umm" and tab:
                self.umm.show_tab(1 if tab in {"tools", "adofaitools", "online"} else 0)
            elif key == "settings" and tab:
                self.settings_page.show_tab(tab)
            elif key == "workspace":
                if stage:
                    self.workspace.open_stage(stage)
                elif tab:
                    self.workspace.open_step_argument(tab)
            return
        if key:
            available = "、".join([*self.pages, "analyzer"])
            logging.getLogger(__name__).warning(
                "未知页面 %r，已回退首页；可用页面：%s", key, available
            )
            print(
                f"[ADOFAI GO] 未知页面「{key}」，已回退首页。可用页面：{available}",
                file=sys.stderr,
            )
            self._navigate("home")

    def _open_styleguide(self) -> None:
        """懒创建隐藏样张页；不占 7 个导航页的位置。"""
        if not self._may_leave_settings("home"):
            return
        self._cancel_appearance_preview()
        if self._styleguide_page is None:
            from .styleguide_page import StyleGuidePage

            self._styleguide_page = StyleGuidePage()
            self.stack.addWidget(self._styleguide_page)
        self.stack.setCurrentIndex(self.stack.indexOf(self._styleguide_page))
        self.status_line.set_compact(False)
        self._set_top_bar_compact(False)
        self.page_title.setText("控件样张")
        self.page_subtitle.setText(
            "按钮四态、表单、卡片、Chip、Issue、步骤条、Toast 与状态行。"
        )

    def _navigate(self, key: str, *, reload_settings: bool = True, browse_online: bool = True) -> None:
        if key not in self.modules.available_pages():
            self.toast.show_message("该功能已停用，可在「功能与个性化」中开启。", "warn")
            self._manage_modules()
            return
        already_settings = self.stack.currentWidget() is self.settings_page
        if not self._may_leave_settings(key):
            return
        if key != "settings":
            self._cancel_appearance_preview()
        if key == "workspace":
            _ = self.workspace
        else:
            self._sync_workspace()
        first_history = key == "history" and self._history_page is None
        first_library = key == "library" and self._library_page is None
        if first_history:
            _ = self.history
        elif first_library:
            _ = self.library
        elif key == "preview":
            _ = self.preview
        elif key == "umm":
            _ = self.umm
        index = list(self.pages).index(key)
        self.stack.setCurrentIndex(index)
        self.status_line.set_compact(key == "workspace")
        self.sidebar.set_current(key)
        self._set_top_bar_compact(key in ("library", "workspace"))
        self._update_module_title(key)
        if key == "home":
            self._refresh_home()
        elif key == "workspace":
            self.workspace.set_publish_mode(self._publish_mode())
        elif key == "preview":
            self.preview.refresh(self.draft)
        elif key == "library":
            if not first_library:
                self._refresh_library()
            self._online_browse_deferred = not browse_online
            if browse_online:
                self._ensure_online_browse()
        elif key == "history" and not first_history:
            self._refresh_history()
        elif key == "settings" and reload_settings and not already_settings:
            self.settings_page.load()
        elif key == "umm":
            self.umm.refresh()

    def _update_module_title(self, key):
        for nav_key, _icon, _label, title, subtitle in NAV_ITEMS:
            if nav_key == key:
                if not allowed(self, "publish"):
                    if key == "workspace":
                        title, subtitle = "创作工作台", "视频与封面 → 谱面与成绩 → 文案预览。"
                    elif key == "home":
                        subtitle = "常用功能与任务概览。"
                    elif key == "preview":
                        subtitle = "核对并复制文案。"
                    elif key == "settings":
                        subtitle = "功能、外观、数据与软件更新。"
                if key == "library" and not allowed(self, "online"):
                    title, subtitle = "本地谱面", "扫描、整理与管理本地谱面。"
                elif key == "library" and not allowed(self, "local"):
                    title, subtitle = "在线谱面", "浏览、筛选与下载 TUF 谱面。"
                self.page_title.setText(title)
                self.page_subtitle.setText(subtitle)
                break

    def _set_top_bar_compact(self, compact: bool) -> None:
        """页眉紧凑模式：谱面库与工作台减少留白，其它页恢复默认间距。"""
        compact = bool(compact)
        if compact == self._top_bar_compact:
            return
        self._top_bar_compact = compact
        self._top_bar_layout.setContentsMargins(
            28, 4 if compact else 14, 24, 4 if compact else 14
        )
        self._top_bar_title_box.setSpacing(0 if compact else 2)
        # 立即重排，切页时不出现一帧旧高度。
        self._top_bar_layout.activate()
        self._top_bar.updateGeometry()

    def _may_leave_settings(self, key: str) -> bool:
        """设置页有未保存修改时先确认；返回 False 表示留在设置页。"""
        if key == "settings" or key not in self.pages:
            return True
        if self.stack.currentWidget() is not self.settings_page:
            return True
        if not self.settings_page.is_dirty():
            return True
        choice = self._ask_save_settings()
        if choice == "save":
            saved = self.settings_page.save() is not False
            if not saved:
                self.sidebar.set_current("settings")
            return saved
        if choice == "discard":
            self.settings_page.discard_changes()
            return True
        self.sidebar.set_current("settings")
        return False

    def _ask_save_settings(self) -> str:
        """问用户怎么处理未保存的设置，返回 save / discard / cancel。"""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("设置尚未保存")
        box.setText("设置页还有未保存的修改，直接离开会丢失。")
        box.setInformativeText("要保存后再离开吗？")
        save_button = box.addButton("保存并离开", QMessageBox.ButtonRole.AcceptRole)
        discard_button = box.addButton(
            "不保存离开", QMessageBox.ButtonRole.DestructiveRole
        )
        cancel_button = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(save_button)
        box.setEscapeButton(cancel_button)
        box.exec()
        clicked = box.clickedButton()
        if clicked is save_button:
            return "save"
        if clicked is discard_button:
            return "discard"
        return "cancel"

    def _sync_workspace(self) -> None:
        if not allowed(self, "create"):
            return
        if self._workspace_page is None:
            return
        self.draft = self._workspace_page.collect()
        if self.settings.get("restore_last_draft"):
            self._save_timer.start()

    def _on_draft_changed(self) -> None:
        if not allowed(self, "create"):
            return
        if self._workspace_page is not None:
            self.draft = self._workspace_page.collect()
        self.home.set_has_draft(bool(self.draft.video_path or self.draft.level or self.draft.title))
        if self.stack.currentWidget() is self.home:
            self._refresh_home_continuations()
        if self.settings.get("restore_last_draft"):
            self._save_timer.start()

    def _storage_error(self, kind: str, error: Exception) -> None:
        message = f"{kind}未保存：{error}"
        logging.getLogger("adofai").warning("%s", redact_secrets(message))
        self.status_line.show_message(message)
        if self._storage_errors.get(kind) != message:
            self.toast.show_message(message, "bad", 10000)
            self._storage_errors[kind] = message

    def _show_data_recovery_status(self) -> None:
        messages = [str(error) for error in (
            self.settings.recovery_error,
            self.db.recovery_error,
            self.library_db.recovery_error,
            draft_recovery_info().get("error"),
        ) if error]
        if messages:
            self.status_line.show_message("数据恢复提示：发现异常数据，原文件已保护，详情见运行日志。")
            self.toast.show_message("\n".join(messages), "warn", 12000)
            for message in messages:
                logging.getLogger("adofai").warning("%s", redact_secrets(message))

    def _report_recovery_backup(self, kind: str, path: str) -> None:
        if path and path not in self._reported_recovery_backups:
            self._reported_recovery_backups.add(path)
            self.toast.show_message(f"{kind}原文已备份，新数据已保存。备份：{path}", "warn", 12000)

    def _write_history(self, operation: str, *args: Any) -> tuple[bool, Any]:
        try:
            result = getattr(self.db, operation)(*args)
        except (OSError, ValueError, TypeError) as exc:
            self._storage_error("历史记录", exc)
            return False, None
        self._storage_errors.pop("历史记录", None)
        self._report_recovery_backup("历史记录", self.db.recovery_backup_path)
        return True, result

    def _persist_draft(self) -> bool:
        if not allowed(self, "create"):
            return True
        try:
            save_draft(self.draft)
        except (OSError, ValueError, TypeError) as exc:
            self._storage_error("草稿", exc)
            return False
        self._storage_errors.pop("草稿", None)
        self._report_recovery_backup("草稿", str(draft_recovery_info().get("backup_path") or ""))
        return True

    def _open_preview(self) -> None:
        if not allowed(self, "create"):
            return
        self._on_draft_changed()
        self._navigate("preview")

    def _open_publish(self) -> None:
        if not allowed(self, "publish"):
            return
        self._on_draft_changed()
        self._navigate("workspace")
        self.workspace.open_publish_step()

    def _edit_draft(self) -> None:
        self._navigate("workspace")
        self.workspace.open_step_argument("copy")

    def _resume_saved_draft(self) -> None:
        draft = load_draft()
        if draft is None:
            if draft_recovery_info().get("error"):
                self._show_data_recovery_status()
                return
            QMessageBox.information(
                self, "没有草稿", "还没有保存过的草稿，从下一步开始新投稿吧。"
            )
            return
        self._replace_draft(draft)
        self._navigate("workspace")
        self.toast.show_message("已恢复上次草稿", "ok")

    def _shortcut_publish(self) -> None:
        if not allowed(self, "publish"):
            return
        if (
            self._workspace_page is not None
            and self.stack.currentWidget() is self._workspace_page
            and self._workspace_page.current_step == 2
            and self.draft.bvid
            and self._publish_mode() == "dual"
        ):
            self._start_tuf()
        else:
            self._open_publish()

    def _new_draft(self) -> None:
        if not allowed(self, "create"):
            return
        if QMessageBox.question(
            self, "新建投稿", "新建会清空当前草稿，继续吗？"
        ) != QMessageBox.StandardButton.Yes:
            return
        try:
            clear_draft()
        except (OSError, ValueError) as exc:
            self._storage_error("草稿", exc)
            return
        self._replace_draft(Draft(partition=self.settings.get("default_partition") or "单机游戏"))
        self._current_history_id = ""
        self._navigate("workspace")
        self.toast.show_message("已新建投稿草稿", "ok")

    def _lookup_level(self, query: str) -> None:
        if not allowed(self, "online"):
            return
        worker = LevelLookupWorker(query)
        self._start_worker(
            worker,
            on_finished=self.workspace.show_lookup_results,
            on_failed=self.workspace.set_lookup_error,
        )

    def _load_tuf_meta(self) -> None:
        if not allowed(self, "online"):
            return
        if self._meta_loading:
            return
        self._meta_loading = True
        self._meta_failed = False
        self.library.set_meta_loading()
        worker = TufMetaWorker()
        self._start_worker(
            worker,
            on_finished=self._on_tuf_meta,
            on_failed=self._on_tuf_meta_failed,
        )

    def _on_tuf_meta(self, meta: dict[str, Any]) -> None:
        self._meta_loading = False
        self.library.set_meta(meta)
        if self.stack.currentWidget() is self.library:
            self._ensure_online_browse()

    def _on_tuf_meta_failed(self, message: str) -> None:
        self._meta_loading = False
        self._meta_failed = True
        self.library.set_meta_error(message)
        if self.stack.currentWidget() is self.library:
            self.library.start_search()

    def _resume_online_browse(self) -> None:
        if self._online_browse_deferred:
            self._online_browse_deferred = False
            if not self.library._loading:
                self._ensure_online_browse()

    def _ensure_online_browse(self) -> None:
        if not allowed(self, "online"):
            return
        if self.library.online_model.items():
            return
        if not self.library.meta():
            if self._meta_failed:
                self.library.start_search()
                return
            self._load_tuf_meta()
            return
        self.library.start_search()

    def _browse_tuf(self, state: dict[str, Any]) -> None:
        if not allowed(self, "online"):
            return
        worker = TufBrowseWorker(state)
        self._start_worker(
            worker,
            on_finished=lambda payload: self.library.set_page(payload, append=False),
            on_failed=lambda message: self.library.set_error(message, state.get("request_id")),
        )

    def _browse_tuf_more(self, state: dict[str, Any]) -> None:
        if not allowed(self, "online"):
            return
        worker = TufBrowseWorker(state)
        self._start_worker(
            worker,
            on_finished=lambda payload: self.library.set_page(payload, append=True),
            on_failed=lambda message: self.library.set_error(message, state.get("request_id")),
        )

    def _level_root(self) -> Path:
        configured = str(self.settings.get("level_dir") or "").strip()
        if configured:
            return level_dir(configured)
        inferred = infer_organize_root(self.library_db.all())
        return inferred or level_dir("")

    def _persist_inferred_level_root(self) -> None:
        if str(self.settings.get("level_dir") or "").strip():
            return
        entries = self.library_db.all()
        if len(entries) < 3:
            return
        inferred = infer_organize_root(entries)
        if inferred is None:
            return
        try:
            if inferred.resolve() == level_dir("").resolve():
                return
        except OSError:
            pass
        self.settings.set("level_dir", str(inferred))
        self.settings.save()
        self.settings_page.load()

    def _download_library_card(self, level: LevelInfo, refresh_metadata: bool = False) -> None:
        if not allowed(self, "online"):
            return
        if not isinstance(level, LevelInfo) or not level.tuf_id:
            self.toast.show_message("该谱面没有 TUF 编号，无法下载", "warn")
            return
        existing = self._download_queue.find_unfinished(level.tuf_id)
        if existing is not None:
            self.toast.show_message(f"「{existing.title}」已经在下载队列中", "warn")
            self._show_download_tasks()
            return
        task = self._download_queue.add(
            level,
            refresh_metadata=refresh_metadata,
        )
        self.status_line.show_message(f"已加入下载队列：{task.title}")
        self._save_download_queue()
        self._sync_download_ui()
        self._pump_download_queue()

    def _restore_download_queue(self) -> None:
        """重开工具时只恢复任务列表，绝不自动开始下载。"""
        self._download_queue = load_queue(max_active=2)
        self._sync_download_ui()
        unfinished = self._download_queue.unfinished_tasks()
        if unfinished:
            self.status_line.show_message(
                f"有 {len(unfinished)} 个未完成下载任务，可在下载任务中心继续"
            )

    def _save_download_queue(self) -> None:
        timer = getattr(self, "_download_save_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()
        if save_queue(self._download_queue):
            self._download_save_error_shown = False
            return
        if not getattr(self, "_download_save_error_shown", False):
            self._download_save_error_shown = True
            toast = getattr(self, "toast", None)
            if toast is not None:
                toast.show_message(
                    "下载队列保存失败，重启后可能丢失任务",
                    "warn",
                    6000,
                )

    def _resume_download_queue(self) -> None:
        if not allowed(self, "online"):
            return
        pending = self._download_queue.pending_tasks()
        if not pending:
            return
        self.status_line.show_message(f"继续下载 {len(pending)} 个任务")
        self._pump_download_queue()
        self._save_download_queue()

    def _download_settings(self) -> tuple[str, str, bool, bool]:
        dest = str(self._level_root())
        template = str(self.settings.get("level_filename_template") or "")
        organize = bool(self.settings.get("organize_levels", True))
        extract = bool(self.settings.get("auto_extract_levels", True))
        return dest, template, organize, extract

    def _pump_download_queue(self) -> None:
        if not allowed(self, "online"):
            return
        if self._closing or self._close_decision_active:
            self._download_dispatch_deferred = True
            return
        while True:
            task = self._download_queue.take_next()
            if task is None:
                break
            try:
                self._start_download_task(task)
            except Exception as exc:
                self._download_queue.mark_failed(task.task_id, str(exc))
                self.toast.show_message(f"下载任务启动失败：{exc}", "bad", 6000)
        self._sync_download_ui()
        self._save_download_queue()
        self._refresh_home()

    def _start_download_task(self, task: DownloadTask) -> None:
        dest, template, organize, extract = self._download_settings()
        worker = ChartDownloadWorker(
            task.level,
            dest,
            template,
            refresh_metadata=task.refresh_metadata,
            organize=organize,
            extract=extract,
            cancel_event=threading.Event(),
        )
        task_id = task.task_id
        # 同一任务重试复用 task_id；必须在 start() 前登记本轮身份，
        # 否则旧线程的延迟信号或收尾回调可能覆盖、回收新一轮下载。
        token = object()
        self._download_attempts[task_id] = token
        worker.log.connect(
            lambda text: _post_to_ui_thread(
                self, self._deliver_download_attempt, task_id, token, "_on_worker_log", text
            )
        )
        # worker 的信号在下载线程发出；连到 lambda 时 lambda 会直接在下载线程执行，
        # 里面再碰 QTableWidget / QProgressBar 就是原生访问违例。统一转发回主线程。
        worker.progress.connect(
            lambda payload, tid=task_id: _post_to_ui_thread(
                self, self._deliver_download_attempt, tid, token,
                "_on_download_task_progress", tid, payload
            )
        )
        worker.stage.connect(
            lambda stage, tid=task_id: _post_to_ui_thread(
                self, self._deliver_download_attempt, tid, token,
                "_on_download_task_stage", tid, stage
            )
        )
        try:
            thread = self._start_worker(
                worker,
                on_finished=lambda payload: self._deliver_download_attempt(
                    task_id, token, "_on_download_task_completed", task_id, payload
                ),
                on_failed=lambda message: self._deliver_download_attempt(
                    task_id, token, "_on_download_task_failed", task_id, message
                ),
                on_cancelled=lambda message: self._deliver_download_attempt(
                    task_id, token, "_on_download_task_cancelled", task_id, message
                ),
                on_thread_finished=lambda: self._deliver_download_attempt(
                    task_id, token, "_on_download_thread_finished", task_id
                ),
            )
        except Exception:
            if self._download_attempts.get(task_id) is token:
                self._download_attempts.pop(task_id, None)
                self._download_workers.pop(task_id, None)
                self._download_threads.pop(task_id, None)
            raise
        self._download_workers[task_id] = worker
        self._download_threads[task_id] = thread

    def _deliver_download_attempt(
        self, task_id: str, token: object, callback: str, *args: Any,
    ) -> None:
        # 所有入口已通过 _post_to_ui_thread 或 _start_worker 转回 UI 线程；
        # 不在信号发射线程读取主窗口状态或访问控件。
        if self._download_attempts.get(task_id) is token:
            getattr(self, callback)(*args)

    def _on_download_task_progress(self, task_id: str, payload: Any) -> None:
        if not isinstance(payload, dict):
            return
        try:
            received = int(payload.get("received") or 0)
            total = int(payload.get("total") or 0)
        except (TypeError, ValueError):
            return
        self._download_queue.update_progress(task_id, received, total)
        if not self._download_ui_timer.isActive():
            self._download_ui_timer.start()
        # 进度信号很密，最多每 1 秒落盘一次。只有定时器空闲时才启动，
        # 否则 start() 会不断重新计时，持续下载时可能一直不落盘。
        if not self._download_save_timer.isActive():
            self._download_save_timer.start()

    def _on_download_task_stage(self, task_id: str, stage: str) -> None:
        # 关闭期间排队的阶段信号会把刚设回 pending 的任务改回 downloading，
        # 直接忽略，保证落盘状态是「等待中」。
        if getattr(self, "_closing", False):
            return
        self._download_queue.set_stage(task_id, stage)
        self._sync_download_ui()
        self._save_download_queue()
        self._refresh_home()

    def _on_download_task_completed(self, task_id: str, payload: dict[str, Any]) -> None:
        path = str(payload.get("path") or "")
        self._download_queue.mark_completed(task_id, path)
        if getattr(self, "_closing", False):
            # 关闭前真正跑完的任务保留「已完成」并照常登记谱面库，
            # 但不要再启动队列里剩下的任务（那会让关闭流程重新拉线程）。
            try:
                self._on_chart_downloaded(payload)
            except Exception:  # pragma: no cover - 关闭路径兜底，不能把异常抛回事件循环
                logging.getLogger("adofai").exception("关闭期间登记下载结果失败")
            finally:
                self._save_download_queue()
            return
        try:
            self._on_chart_downloaded(payload)
        finally:
            self._sync_download_ui()
            self._save_download_queue()
            self._pump_download_queue()

    def _on_download_task_failed(self, task_id: str, message: str) -> None:
        if self._close_decision_active:
            self._deferred_download_outcomes[task_id] = ("failed", message)
            return
        if getattr(self, "_closing", False):
            # 线程被强制 quit 可能报错；失败不能盖掉 closeEvent 设好的 pending。
            return
        self._download_queue.mark_failed(task_id, message)
        if self._library_page is not None:
            self._library_page.online_status.setText(f"下载失败：{message}")
        self.toast.show_message(message, "bad", 6000)
        self._sync_download_ui()
        self._save_download_queue()
        self._pump_download_queue()
        self._refresh_home()

    def _on_download_task_cancelled(self, task_id: str, message: str) -> None:
        if self._close_decision_active:
            self._deferred_download_outcomes[task_id] = ("cancelled", message)
            return
        if getattr(self, "_closing", False):
            # 这是 closeEvent 主动 worker.cancel() 的回声，不是用户取消：
            # 状态由 closeEvent 的 interrupted→pending 逻辑决定。
            return
        self._download_queue.mark_cancelled(task_id, message)
        if self._library_page is not None:
            self._library_page.online_status.setText("下载已取消，未完成文件已清理")
        self.status_line.show_message(message or "下载已取消")
        self._sync_download_ui()
        self._save_download_queue()
        self._pump_download_queue()
        self._refresh_home()

    def _on_download_thread_finished(self, task_id: str) -> None:
        self._download_attempts.pop(task_id, None)
        self._download_workers.pop(task_id, None)
        self._download_threads.pop(task_id, None)
        self._sync_download_ui()

    def _cancel_download_task(self, task_id: str) -> None:
        action = self._download_queue.request_cancel(task_id)
        if action == "active":
            worker = self._download_workers.get(task_id)
            if worker is not None:
                worker.cancel()
                self.status_line.show_message("正在取消下载…")
            else:
                self._download_queue.mark_cancelled(task_id, "任务已停止")
        elif action == "pending":
            self.status_line.show_message("已从队列取消下载任务")
        self._sync_download_ui()
        self._save_download_queue()
        self._refresh_home()
        # 等待任务取消并未释放活动槽位，不借此启动其他尚未确认继续的任务。

    def _retry_download_task(self, task_id: str) -> None:
        if not allowed(self, "online"):
            return
        task = self._download_queue.retry(task_id)
        if task is None:
            return
        self.status_line.show_message(f"已重新加入下载队列：{task.title}")
        self._sync_download_ui()
        self._save_download_queue()
        self._refresh_home()
        self._pump_download_queue()

    def _open_download_folder(self, task_id: str) -> None:
        task = self._download_queue.get(task_id)
        if task is None or not task.path:
            self.toast.show_message("这个任务还没有可打开的目录", "warn")
            return
        folder = Path(task.path)
        if folder.is_file():
            folder = folder.parent
        if not folder.is_dir():
            self.toast.show_message("下载目录不存在，可能已被移动或删除", "warn")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _show_download_tasks(self) -> None:
        if self._download_dialog is None:
            dialog = DownloadTasksDialog(self)
            dialog.cancelRequested.connect(self._cancel_download_task)
            dialog.retryRequested.connect(self._retry_download_task)
            dialog.openFolderRequested.connect(self._open_download_folder)
            dialog.resumeRequested.connect(self._resume_download_queue)
            self._download_dialog = dialog
        self._sync_download_ui()
        self._download_dialog.show()
        self._download_dialog.raise_()
        self._download_dialog.activateWindow()

    def _sync_download_ui(self) -> None:
        if _warn_if_not_ui_thread("_sync_download_ui"):
            return
        self._download_ui_timer.stop()
        tasks = self._download_queue.tasks()
        if self._library_page is not None:
            self._library_page.set_download_tasks(tasks)
        if self._download_dialog is not None:
            self._download_dialog.set_tasks(
                tasks,
                max_active=self._download_queue.max_active,
            )

    def _on_chart_downloaded(self, payload: dict[str, Any]) -> None:
        path = str(payload.get("path") or "")
        level = LevelInfo.from_dict(payload.get("level") or {})
        if level is None:
            return
        folder = Path(path).parent if path else None
        category = ""
        band = ""
        collection = ""
        if folder is not None:
            try:
                relative = folder.relative_to(self._level_root())
                category, band, collection = category_for_path(list(relative.parts))
            except ValueError:
                pass
        entry = self.library_db.upsert(
            level,
            path,
            {
                "source": "download",
                "speed_bpms": (payload.get("level") or {}).get("speed_bpms", []),
                "folder": str(folder) if folder is not None else "",
                "category": category,
                "band": band,
                "collection": collection,
                # 下载 worker 解析失败时保留 TUF 数值，同时把文件问题标出来。
                "parse_error": payload.get("parse_error"),
            },
        )
        if not self._save_library():
            return
        size = int(entry.get("size") or 0)
        if not size and path:
            try:
                size = Path(path).stat().st_size
            except OSError:
                size = 0
        current = self._workspace_page._level if self._workspace_page is not None else self.draft.level
        if current is not None and current.tuf_id == level.tuf_id:
            self.draft.chart_path = path
            if self._workspace_page is not None:
                self._workspace_page.draft.chart_path = path
            self._on_draft_changed()
        if self._library_page is not None:
            self._library_page.mark_downloaded(level.tuf_id, path, entry)
        self._refresh_library()
        self.toast.show_message("谱面已保存到谱面库", "ok")

    def _on_chart_download_failed(self, message: str) -> None:
        if self._library_page is not None:
            self._library_page.set_download_failed(message)
        self.toast.show_message(message, "bad", 6000)

    def _show_chart_detail(self, item: ChartItem) -> None:
        if not isinstance(item, ChartItem):
            return
        if item.source == "local" and item.entry:
            self._remember_chart(item)
        page = self._library_page
        if page is not None:
            records = page.records_for(item.level.tuf_id)
        elif allowed(self, "publish") and item.level.tuf_id:
            records = submitted_record_index(self.db.all())[0].get(int(item.level.tuf_id), [])
        else:
            records = []
        dialog = ChartDetailDialog(
            item,
            page.meta() if page is not None else {},
            records,
            self,
            collections=[name for name, _count in self.library_db.collections()],
        )
        dialog.set_modules(self.modules.enabled)
        dialog.downloadRequested.connect(
            lambda level: self._download_library_card(level, refresh_metadata=item.source == "local")
        )
        dialog.publishRequested.connect(
            lambda level: self._detail_publish(dialog, level)
        )
        dialog.recordLoadRequested.connect(
            lambda record: self._detail_load_record(dialog, record)
        )
        dialog.profileRequested.connect(self._show_level_profile)
        dialog.bindSearchRequested.connect(
            lambda query: self._search_bind_candidates(dialog, query)
        )
        dialog.bindRequested.connect(
            lambda level: self._bind_library_entry(dialog, item, level)
        )
        dialog.collectionAssignRequested.connect(
            lambda key, name: self._assign_library_collection(dialog, key, name)
        )
        dialog.unbindRequested.connect(
            lambda key: self._unbind_library_entry(dialog, key)
        )
        dialog.variantRequested.connect(
            lambda member: self._apply_library_variant(dialog, item, member)
        )
        self._ensure_variant_switch_hooks(dialog)
        dialog.tufFillRequested.connect(
            lambda key: self._fill_tuf_metadata(dialog, item, key)
        )
        dialog.gameOpenRequested.connect(
            lambda opened_item: self._open_chart_in_game(opened_item, dialog)
        )
        dialog.analyzeOnlineRequested.connect(
            lambda level_id: self._open_chart_analyzer_from_detail(dialog, level_id)
        )

        def remove_entry(key: str) -> None:
            dialog.accept()
            self._delete_library_entry(key)

        dialog.removeRequested.connect(remove_entry)
        try:
            dialog.exec()
        finally:
            self._cancel_variant_switch(dialog, dialog_closed=True)

    def _open_chart_analyzer_from_detail(
        self, dialog: ChartDetailDialog, level_id: int
    ) -> None:
        dialog.accept()
        QTimer.singleShot(0, lambda: self._open_chart_analyzer(int(level_id)))

    def _ensure_bridge_ready_for_open(self) -> bool:
        status = get_bridge_status(self.settings)
        if not status.get("game_dir"):
            QMessageBox.warning(
                self,
                "未找到游戏目录",
                "请先在「05 模组」页选择或自动探测 ADOFAI 游戏目录。",
            )
            return False
        if status.get("installed") and status.get("version_ok"):
            return True
        if bool(self.settings.get("bridge_auto_install", False)):
            return True
        return self._prompt_bridge_install(bool(status.get("installed")))

    def _prompt_bridge_install(self, updating: bool) -> bool:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("需要 ADOFAI GO Bridge")
        box.setText(
            "要更新 ADOFAI GO Bridge 吗？"
            if updating
            else "要从软件直接让游戏编辑器打开谱面，需要安装 ADOFAI GO Bridge。"
        )
        box.setInformativeText(
            "安装范围：只写入 Mods\\ADOFAIGOBridge，不会修改游戏本体、存档或其他模组，"
            "之后可以随时卸载。\n\n"
            "不安装也能正常使用谱面库、下载、整理、投稿等桌面功能，"
            "仅无法从软件直接让游戏编辑器打开谱面。\n\n"
            "安装或更新后，如果游戏正在运行，需要完全重启一次游戏。"
        )
        install_button = box.addButton(
            "一键安装并打开" if not updating else "一键更新并打开",
            QMessageBox.ButtonRole.AcceptRole,
        )
        box.addButton("暂不安装", QMessageBox.ButtonRole.RejectRole)
        auto = QCheckBox("以后自动安装，不再询问")
        auto.setChecked(bool(self.settings.get("bridge_auto_install", False)))
        box.setCheckBox(auto)
        box.exec()
        if box.clickedButton() is not install_button:
            self.toast.show_message(
                "已跳过 Bridge 安装；其他桌面功能不受影响",
                "info",
                5000,
            )
            return False
        self.settings.set("bridge_auto_install", bool(auto.isChecked()))
        self.settings.save()
        try:
            install_bridge_mod(self.settings)
        except GameBridgeError as exc:
            QMessageBox.critical(self, "Bridge 安装失败", str(exc))
            return False
        self.umm.refresh()
        return True

    def _open_chart_in_game(
        self, item: ChartItem, dialog: ChartDetailDialog | None = None,
    ) -> None:
        if not allowed(self, "local"):
            return
        if not isinstance(item, ChartItem) or not item.entry:
            return
        archive = str(item.entry.get("path") or "")
        if archive and is_archive_source(archive):
            current = self.library_db.get(str(item.entry.get("key") or ""))
            if current is None or current != item.entry:
                QMessageBox.critical(self, "无法在游戏中打开", "谱面条目已变化，请刷新后重试")
                return
            self._start_chart_archive(
                archive,
                expected_entry=deepcopy(current),
                on_finished=lambda payload: self._on_game_archive_ready(item, dialog, payload),
                on_failed=lambda message: QMessageBox.critical(
                    self, "无法在游戏中打开", f"压缩包解压或入库失败：{message}",
                ),
            )
            return
        try:
            chart = chart_file_from_entry(item.entry)
        except GameBridgeError as exc:
            QMessageBox.critical(self, "无法在游戏中打开", str(exc))
            return

        if not self._ensure_bridge_ready_for_open():
            return
        self.toast.show_message("正在通知游戏载入谱面…", "info", 3000)
        worker = GameOpenWorker(self.settings, str(chart), auto_install=True)
        self._start_worker(
            worker,
            on_finished=lambda result: self._game_chart_opened(item, result),
            on_failed=self._on_game_open_failed,
        )

    def _start_chart_archive(
        self, archive: str, *, on_finished: Any, on_failed: Any,
        expected_entry: dict[str, Any] | None = None,
        level: LevelInfo | None = None, extra: dict[str, Any] | None = None,
    ) -> None:
        identity = os.path.normcase(os.path.abspath(archive))
        if identity in self._archive_jobs:
            self.toast.show_message("该压缩包正在解压，请稍候", "info")
            return
        self._archive_jobs.add(identity)
        worker = ChartArchiveWorker(
            str(self.library_db.path), archive, expected_entry=expected_entry,
            level=level, extra=extra,
        )

        def finish(payload: dict[str, Any]) -> None:
            self._archive_jobs.discard(identity)
            self.library_db.load()
            self._refresh_library()
            on_finished(payload)

        def fail(message: str) -> None:
            self._archive_jobs.discard(identity)
            if not self._closing:
                on_failed(message)

        self.toast.show_message("正在安全解压并登记谱面…", "info", 5000)
        self._start_worker(
            worker, on_finished=finish, on_failed=fail,
            on_cancelled=lambda message: fail(message),
            on_thread_finished=lambda: self._archive_jobs.discard(identity),
        )

    def _on_game_archive_ready(
        self, item: ChartItem, dialog: ChartDetailDialog | None,
        payload: dict[str, Any],
    ) -> None:
        entry = payload["entry"]
        current = self.library_db.get(str(entry.get("key") or ""))
        if current != entry:
            QMessageBox.critical(self, "无法在游戏中打开", "解压后的条目已变化，请刷新后重试")
            return
        item.entry = deepcopy(entry)
        level = LevelInfo.from_dict(entry)
        if level is not None:
            item.level = level
        if dialog is not None and self._dialog_alive(dialog):
            dialog.refresh_entry(entry, note="已安全解压，原压缩包已保留")
        if not self._closing and not self._close_decision_active:
            self._open_chart_in_game(item, dialog)

    def _game_chart_opened(self, item: ChartItem, result: Any) -> None:
        self._remember_chart(item)
        self._on_game_open_finished(result)

    def _on_game_open_finished(self, result: Any) -> None:
        suffix = "（已启动游戏）" if getattr(result, "launched", False) else ""
        self.toast.show_message(
            f"已载入：{result.chart_path.name}{suffix}；"
            "若被游戏内全屏界面遮挡，按 Esc",
            "ok",
            8000,
        )

    def _on_game_open_failed(self, message: str) -> None:
        QMessageBox.warning(self, "无法在游戏中打开", str(message))

    def _detail_publish(self, dialog: ChartDetailDialog, level: LevelInfo) -> None:
        if not allowed(self, "create"):
            return
        dialog.accept()
        QTimer.singleShot(0, lambda: self._start_submission_from_level(level))

    def _detail_load_record(
        self, dialog: ChartDetailDialog, record: dict[str, Any]
    ) -> None:
        dialog.accept()
        QTimer.singleShot(0, lambda: self._load_record(record))

    def _pending_charts(self) -> list[ChartItem]:
        if self._library_page is not None:
            return self._library_page.pending_items()
        # 尚未打开谱面库时使用默认的最近更新降序。
        _, counts = submitted_record_index(self.db.all())
        items = pending_charts(self.library_db.all(), set(counts))
        return sorted(items, key=lambda item: str((item.entry or {}).get("updated_at") or ""), reverse=True)

    def _open_submission_queue(self) -> None:
        if not allowed(self, "publish"):
            return
        dialog = SubmissionQueueDialog(self._pending_charts(), self)
        dialog.publishRequested.connect(
            lambda item: self._queue_publish(dialog, item)
        )
        dialog.detailRequested.connect(
            lambda item: self._queue_detail(dialog, item)
        )
        dialog.refreshRequested.connect(
            lambda: dialog.set_items(self._pending_charts())
        )
        dialog.exec()

    def _queue_publish(
        self, dialog: SubmissionQueueDialog, item: ChartItem
    ) -> None:
        dialog.accept()
        QTimer.singleShot(0, lambda: self._start_submission_from_level(item.level))

    def _queue_detail(
        self, dialog: SubmissionQueueDialog, item: ChartItem
    ) -> None:
        dialog.accept()
        QTimer.singleShot(0, lambda: self._show_chart_detail(item))

    def _open_chart_analyzer(self, level_id: int | None = None) -> None:
        if not allowed(self, "online"):
            return
        dialog = ChartAnalyzerDialog(self)
        dialog.addRequested.connect(
            lambda level: self._add_analyzed_level(dialog, level)
        )
        dialog.publishRequested.connect(
            lambda level: self._publish_analyzed_level(dialog, level)
        )
        dialog.onlineAnalyzeRequested.connect(
            lambda number: self._analyze_tuf_chart(dialog, number)
        )
        if level_id:
            dialog.request_online(int(level_id))
        dialog.exec()

    def _analyze_tuf_chart(
        self, dialog: ChartAnalyzerDialog, level_id: int
    ) -> None:
        if not allowed(self, "online"):
            return
        worker = TufChartAnalyzeWorker(int(level_id))
        self._start_worker(
            worker,
            on_finished=lambda payload: self._on_tuf_chart_analyzed(dialog, payload),
            on_failed=lambda message: dialog.set_status(f"在线谱面分析失败：{message}"),
        )

    def _on_tuf_chart_analyzed(
        self, dialog: ChartAnalyzerDialog, payload: dict[str, Any]
    ) -> None:
        from ..chart_analyzer import ChartAnalysis

        raw = payload.get("analysis") if isinstance(payload, dict) else None
        if not isinstance(raw, dict):
            dialog.set_status("在线谱面分析失败：没有返回分析结果")
            return
        try:
            analysis = ChartAnalysis(**raw)
            analysis.segments = tuple(payload.get("segments") or ())
        except TypeError:
            dialog.set_status("在线谱面分析失败：结果格式不正确")
            return
        level = LevelInfo.from_dict(payload.get("level"))
        dialog.present_online(analysis, level)

    def _add_analyzed_level(
        self, dialog: ChartAnalyzerDialog, level: LevelInfo
    ) -> None:
        analysis = dialog.analysis
        if analysis is None or not analysis.ok:
            return
        path = Path(analysis.path)
        if is_archive_source(path):
            self._start_chart_archive(
                str(path), level=level,
                extra={"source": "analyze", "folder": str(path.parent),
                       "game_difficulty": analysis.game_difficulty, "parse_error": ""},
                on_finished=lambda payload: dialog.set_status(
                    f"已安全解压并加入本地谱面库：{payload['entry'].get('song') or path.name}"
                ) if self._dialog_alive(dialog) else None,
                on_failed=lambda message: dialog.set_status(f"加入谱面库失败：{message}")
                if self._dialog_alive(dialog) else None,
            )
            return
        category = ""
        band = ""
        collection = ""
        try:
            relative = path.parent.relative_to(self._level_root())
            category, band, collection = category_for_path(list(relative.parts))
        except ValueError:
            pass
        # 分析器只给出物量/中旋；再解析一次拿到自动砖与可击物量，
        # 保证 analyze 来源的条目也是完整的本地数值。
        local: dict[str, Any] = {}
        if analysis.source != "tuf":
            try:
                local = local_fields_from_profile(parse_chart_source(path))
            except Exception:
                local = {}
        for field, value in local.items():
            setattr(level, field, value)
        entry = self.library_db.upsert(
            level,
            path,
            {
                "source": "analyze",
                "speed_bpms": local.get("speed_bpms", []),
                "category": category,
                "band": band,
                "collection": collection,
                "folder": str(path.parent),
                "game_difficulty": analysis.game_difficulty,
                # 能走到这里说明 analysis.ok，之前的解析失败状态要清掉。
                "parse_error": "",
                **local,
            },
        )
        if not self._save_library():
            return
        self._refresh_library()
        dialog.set_status(
            f"已加入本地谱面库：{entry.get('song') or path.name}"
        )
        self.toast.show_message("已加入本地谱面库", "ok")

    def _publish_analyzed_level(
        self, dialog: ChartAnalyzerDialog, level: LevelInfo
    ) -> None:
        if not allowed(self, "create"):
            return
        dialog.accept()
        QTimer.singleShot(0, lambda: self._start_submission_from_level(level))

    def _draft_has_content(self) -> bool:
        draft = self.draft
        return bool(
            draft.level
            or draft.video_path
            or draft.cover_path
            or draft.cover_path_43
            or draft.title.strip()
            or draft.bvid
        )

    def _start_submission_from_level(self, level: LevelInfo) -> None:
        if not isinstance(level, LevelInfo):
            return
        if self._draft_has_content():
            answer = QMessageBox.question(
                self,
                "用这张谱面投稿",
                f"当前草稿已有内容，用《{level.song or '未命名谱面'}》新建投稿会清空它，继续吗？",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        try:
            clear_draft()
        except (OSError, ValueError) as exc:
            self._storage_error("草稿", exc)
            return
        draft = Draft(
            partition=self.settings.get("default_partition") or "单机游戏"
        )
        draft.level = level
        self._current_history_id = ""
        self._replace_draft(draft)
        self.workspace.bind_level(level)
        self.draft = self.workspace.collect()
        persisted = self._persist_draft()
        self._navigate("workspace")
        # 从谱面库/待投稿队列/分析器进来的投稿，先回到第 1 步「发布方式」，
        # 让用户自己确认发布方式并选择视频；谱面保持预绑定，第 3 步会直接带上。
        self.workspace.go_step(0)
        if persisted is False:
            self.status_line.show_message("谱面已载入当前草稿，但草稿未保存；请保留窗口后重试。")
            return
        self.toast.show_message(
            f"已载入《{level.song or '未命名谱面'}》，先选择发布方式并选择视频；"
            "第 3 步会自动带上这张谱面",
            "ok",
        )

    def _assign_library_collection(
        self,
        dialog: ChartDetailDialog,
        key: str,
        name: str,
    ) -> None:
        try:
            entry = self.library_db.assign_collection(key, name)
        except (KeyError, ValueError) as exc:
            current = self.library_db.get(key) or {}
            dialog.set_collection_result(
                str(current.get("collection") or ""),
                f"合集更新失败：{exc}",
            )
            return
        if not self._save_library():
            return
        self._refresh_library()
        collection = str(entry.get("collection") or "")
        message = (
            f"已归入合集「{collection}」。本地文件未移动。"
            if collection
            else "已移出合集。本地文件未移动。"
        )
        dialog.set_collection_result(collection, message)
        self.toast.show_message(message, "ok", 5000)

    def _manage_collections(self) -> None:
        dialog = CollectionManagerDialog(self.library_db.collections(), self)

        def refresh(message: str) -> None:
            self._refresh_library()
            dialog.set_collections(self.library_db.collections())
            dialog.set_status(message)

        def create(name: str) -> None:
            try:
                created = self.library_db.create_collection(name)
            except ValueError as exc:
                dialog.set_status(str(exc))
                return
            if not self._save_library():
                return
            refresh(f"已新建合集「{created}」。")

        def rename(old: str, new: str) -> None:
            try:
                changed = self.library_db.rename_collection(old, new)
            except ValueError as exc:
                dialog.set_status(str(exc))
                return
            if not self._save_library():
                return
            refresh(f"已改名「{old}」→「{new}」，更新 {changed} 条谱面。")

        def dissolve(name: str) -> None:
            try:
                changed = self.library_db.dissolve_collection(name)
            except ValueError as exc:
                dialog.set_status(str(exc))
                return
            if not self._save_library():
                return
            refresh(f"已解散「{name}」，{changed} 条谱面回到原分类。")

        dialog.createRequested.connect(create)
        dialog.renameRequested.connect(rename)
        dialog.dissolveRequested.connect(dissolve)
        dialog.exec()

    def _open_disk_organizer(self) -> None:
        if not allowed(self, "local"):
            return
        root = self._organize_root()
        if not self.library_db.all():
            self.toast.show_message("谱面库没有可整理的条目", "warn")
            return
        dialog = DiskOrganizerDialog(
            OrganizePlan(str(root)),
            str(self.settings.get("theme") or "dark"),
            undo_available=latest_manifest(organize_history_dir()) is not None,
            parent=self,
        )
        dialog.refreshRequested.connect(
            lambda: self._refresh_disk_organizer(dialog)
        )
        dialog.applyRequested.connect(
            lambda keys: self._start_organize_worker(
                dialog,
                "apply",
                selected_keys=keys,
            )
        )
        dialog.undoRequested.connect(
            lambda: self._start_organize_worker(dialog, "undo")
        )
        dialog.historyRequested.connect(
            lambda: self._open_organize_history(dialog)
        )
        self._refresh_disk_organizer(dialog)
        try:
            dialog.exec()
        finally:
            self._cancel_organize_preview(dialog)

    def _organize_root(self) -> Path:
        return self._level_root()

    def _cancel_organize_preview(self, dialog: DiskOrganizerDialog) -> None:
        pending = self._organize_previews.pop(dialog, None)
        if pending is not None:
            pending[1].cancel()

    def _refresh_disk_organizer(
        self, dialog: DiskOrganizerDialog, *, status_message: str = "",
    ) -> None:
        if not self._dialog_alive(dialog):
            return
        self._cancel_organize_preview(dialog)
        if not getattr(dialog, "_organize_preview_connected", False):
            dialog.finished.connect(lambda _result: self._cancel_organize_preview(dialog))
            dialog.destroyed.connect(lambda: self._cancel_organize_preview(dialog))
            dialog._organize_preview_connected = True
        dialog._organize_preview_message = status_message
        loading = "正在生成整理预览…"
        dialog.set_busy(True, f"{status_message}\n{loading}" if status_message else loading)
        dialog.refresh_button.setEnabled(True)
        worker = LevelOrganizePreviewWorker(str(self.library_db.path), str(self._organize_root()))
        token = object()
        self._organize_previews[dialog] = (token, worker)
        self._start_worker(
            worker,
            on_finished=lambda plan: self._finish_organize_preview(dialog, token, plan, status_message),
            on_failed=lambda message: self._fail_organize_preview(dialog, token, message, status_message),
            on_cancelled=lambda message: self._fail_organize_preview(
                dialog, token, message, status_message, cancelled=True
            ),
        )

    def _finish_organize_preview(
        self, dialog: DiskOrganizerDialog, token: object, plan: OrganizePlan, status_message: str,
    ) -> None:
        pending = self._organize_previews.get(dialog)
        if pending is None or pending[0] is not token:
            return
        self._organize_previews.pop(dialog, None)
        if not self._dialog_alive(dialog) or not dialog.isVisible():
            return
        dialog.set_plan(plan)
        dialog.set_busy(False)
        dialog.set_undo_available(latest_manifest(organize_history_dir()) is not None)
        dialog.set_status(status_message or "预览已刷新，尚未移动任何文件。")

    def _fail_organize_preview(
        self, dialog: DiskOrganizerDialog, token: object, message: str, status_message: str,
        *, cancelled: bool = False,
    ) -> None:
        pending = self._organize_previews.get(dialog)
        if pending is None or pending[0] is not token:
            return
        self._organize_previews.pop(dialog, None)
        if not self._dialog_alive(dialog) or not dialog.isVisible():
            return
        dialog.set_plan(OrganizePlan(str(self._organize_root())))
        dialog.set_busy(False)
        outcome = "预览已取消" if cancelled else "预览失败"
        note = f"{outcome}：{message}"
        dialog.set_status(f"{status_message}\n{note}" if status_message else note)

    def _start_organize_worker(
        self,
        dialog: DiskOrganizerDialog,
        action: str,
        selected_keys: list[str] | None = None,
    ) -> None:
        if not self._dialog_alive(dialog):
            return
        if dialog in self._organize_previews:
            return
        dialog.set_busy(
            True,
            "正在撤销上次整理…" if action == "undo" else "正在整理磁盘…",
        )
        worker = LevelOrganizeWorker(
            str(self.library_db.path),
            str(self._organize_root()),
            str(organize_history_dir()),
            action=action,
            selected_keys=selected_keys,
            preview_plan=dialog.preview_plan() if action == "apply" else None,
        )
        self._start_worker(
            worker,
            on_finished=lambda payload: self._finish_organize_worker(dialog, payload),
            on_failed=lambda message: self._fail_organize_worker(dialog, message),
        )

    def _finish_organize_worker(
        self,
        dialog: DiskOrganizerDialog,
        payload: dict[str, Any],
    ) -> None:
        self.library_db.load()
        self._refresh_library()
        if not self._dialog_alive(dialog):
            return
        mode = str(payload.get("mode") or "organize")
        moved = int(payload.get("moved") or 0)
        failed = int(payload.get("failed") or 0)
        verb = "撤销" if mode == "undo" else "整理"
        message = f"{verb}完成：移动 {moved} 张谱面，失败 {failed} 张。"
        manifest = str(payload.get("manifest_path") or "")
        if manifest:
            message += f"\n清单：{manifest}"
        errors = payload.get("errors") or []
        if errors:
            message += "\n首个错误：" + str(errors[0])
        self._refresh_disk_organizer(dialog, status_message=message)
        self.toast.show_message(
            f"磁盘{verb}完成：{moved} 张谱面"
            + (f"，失败 {failed}" if failed else ""),
            "ok" if not failed else "warn",
            6000,
        )

    def _fail_organize_worker(
        self,
        dialog: DiskOrganizerDialog,
        message: str,
    ) -> None:
        self.library_db.load()
        self._refresh_library()
        if self._dialog_alive(dialog):
            dialog.set_busy(False)
            dialog.set_status(f"操作失败：{message}")
        self.toast.show_message(f"磁盘整理失败：{message}", "bad", 7000)

    def _open_organize_history(self, owner: DiskOrganizerDialog) -> None:
        self._show_organize_history(owner)

    def _open_organize_history_from_library(self) -> None:
        self._show_organize_history(None)

    def _show_organize_history(
        self,
        owner: DiskOrganizerDialog | None,
    ) -> None:
        records = list_organize_manifests(organize_history_dir())
        if not records:
            self.toast.show_message("还没有磁盘整理记录", "warn")
            return
        dialog = OrganizeHistoryDialog(
            records,
            str(self.settings.get("theme") or "dark"),
            parent=owner or self,
        )
        dialog.refreshRequested.connect(
            lambda: self._refresh_organize_history(dialog)
        )
        dialog.undoRequested.connect(
            lambda path: self._start_organize_history_undo(
                dialog,
                owner,
                path,
            )
        )
        dialog.undoItemsRequested.connect(
            lambda path, keys: self._start_organize_history_undo(
                dialog,
                owner,
                path,
                selected_keys=keys,
            )
        )
        dialog.exec()
        if owner is not None and self._dialog_alive(owner):
            self._refresh_disk_organizer(
                owner, status_message=getattr(owner, "_organize_preview_message", "")
            )

    def _refresh_organize_history(
        self,
        dialog: OrganizeHistoryDialog,
    ) -> None:
        if not self._dialog_alive(dialog):
            return
        current = dialog.selected_record() or {}
        dialog.set_records(
            list_organize_manifests(organize_history_dir()),
            select_path=str(current.get("path") or ""),
        )
        dialog.set_status("整理历史已刷新。")

    def _start_organize_history_undo(
        self,
        dialog: OrganizeHistoryDialog,
        owner: DiskOrganizerDialog | None,
        manifest_path: str,
        selected_keys: list[str] | None = None,
    ) -> None:
        if not self._dialog_alive(dialog):
            return
        dialog.set_busy(
            True,
            "正在撤销选中谱面…"
            if selected_keys is not None
            else "正在撤销所选整理记录…",
        )
        worker = LevelOrganizeWorker(
            str(self.library_db.path),
            str(self._organize_root()),
            str(organize_history_dir()),
            action="undo_manifest",
            manifest_path=manifest_path,
            selected_keys=selected_keys,
        )
        self._start_worker(
            worker,
            on_finished=lambda payload: self._finish_organize_history_undo(
                dialog,
                owner,
                payload,
            ),
            on_failed=lambda message: self._fail_organize_history_undo(
                dialog,
                owner,
                message,
            ),
        )

    def _finish_organize_history_undo(
        self,
        dialog: OrganizeHistoryDialog,
        owner: DiskOrganizerDialog | None,
        payload: dict[str, Any],
    ) -> None:
        self.library_db.load()
        self._refresh_library()
        manifest_path = str(payload.get("manifest_path") or "")
        moved = int(payload.get("moved") or 0)
        failed = int(payload.get("failed") or 0)
        message = f"撤销完成：移回 {moved} 张谱面，失败 {failed} 张。"
        errors = payload.get("errors") or []
        if errors:
            message += "\n首个错误：" + str(errors[0])
        if self._dialog_alive(dialog):
            dialog.set_records(
                list_organize_manifests(organize_history_dir()),
                select_path=manifest_path,
            )
            dialog.set_busy(False)
            dialog.set_status(message)
            self.toast.show_message(
                f"撤销完成：{moved} 张谱面"
                + (f"，失败 {failed}" if failed else ""),
                "ok" if not failed else "warn",
                6000,
            )
        if owner is not None and self._dialog_alive(owner):
            self._refresh_disk_organizer(owner, status_message=message)

    def _fail_organize_history_undo(
        self,
        dialog: OrganizeHistoryDialog,
        owner: DiskOrganizerDialog | None,
        message: str,
    ) -> None:
        self.library_db.load()
        self._refresh_library()
        if self._dialog_alive(dialog):
            dialog.set_busy(False)
            dialog.set_status(f"撤销失败：{message}")
        if owner is not None and self._dialog_alive(owner):
            self._refresh_disk_organizer(owner)
        self.toast.show_message(f"撤销失败：{message}", "bad", 7000)

    def _search_bind_candidates(self, dialog: ChartDetailDialog, query: str) -> None:
        if not allowed(self, "online"):
            return
        raw = query.strip().lstrip("#")
        level_id = int(raw) if raw.isdigit() else None
        worker = LevelLookupWorker("" if level_id else raw, level_id=level_id)
        self._start_worker(
            worker,
            on_finished=lambda results: self._deliver_bind_results(dialog, results),
            on_failed=lambda message: self._deliver_bind_error(dialog, message),
        )

    @staticmethod
    def _dialog_alive(dialog: QWidget) -> bool:
        try:
            dialog.isVisible()
            return True
        except RuntimeError:
            return False

    def _deliver_bind_results(
        self,
        dialog: ChartDetailDialog,
        results: list[LevelInfo],
    ) -> None:
        if self._dialog_alive(dialog):
            dialog.set_bind_results(results)

    def _deliver_bind_error(self, dialog: ChartDetailDialog, message: str) -> None:
        if self._dialog_alive(dialog):
            dialog.set_bind_error(message)

    def _bind_library_entry(
        self,
        dialog: ChartDetailDialog,
        item: ChartItem,
        level: LevelInfo,
    ) -> None:
        if not level or not level.tuf_id:
            dialog.reset_bind_action("绑定失败：没有 TUF 编号")
            return
        if level.dl_link:
            self._apply_bind(dialog, item, level)
            return
        dialog.bind_status.setText("正在获取 TUF 详情…")
        worker = LevelLookupWorker(level_id=int(level.tuf_id))
        self._start_worker(
            worker,
            on_finished=lambda results: self._apply_bind(
                dialog,
                item,
                results[0] if results else level,
            ),
            on_failed=lambda message: self._deliver_bind_error(
                dialog,
                f"获取详情失败：{message}",
            ),
        )

    def _apply_bind(
        self,
        dialog: ChartDetailDialog,
        item: ChartItem,
        level: LevelInfo,
    ) -> None:
        if not self._dialog_alive(dialog):
            return
        key = str((item.entry or {}).get("key") or "")
        if not key or not level.tuf_id:
            dialog.reset_bind_action("绑定失败：条目缺少 key 或 TUF 编号")
            return
        current = self.library_db.get(key)
        if current is None or current.get("path") != (item.entry or {}).get("path"):
            item.entry = None
            dialog.reject()
            self.toast.show_message("条目已移动或移除，请从谱面库重新打开详情。", "bad", 8000)
            return
        ok, merged, message, new_key = self._bind_entry_to_level(key, level, dialog)
        if not ok:
            dialog.reset_bind_action(message)
            return
        if not self._save_library():
            current = self.library_db.get(key)
            if current is not None and current.get("path") == (item.entry or {}).get("path"):
                dialog.refresh_entry(dict(current))
                dialog.reset_bind_action("绑定未保存：并发修改冲突或写入失败，已刷新条目，请重试。")
            else:
                # A worker may have moved/deleted/rekeyed the chart. Do not leave
                # the open detail dialog able to bind using its obsolete key.
                item.entry = None
                dialog.reject()
                self.toast.show_message("绑定未保存：条目已移动或移除，请从谱面库重新打开详情。", "bad", 8000)
            return
        self._refresh_library()
        item.entry = self.library_db.get(new_key)
        note = f"，已合并 {merged} 条重复记录" if merged else ""
        self.toast.show_message(f"已绑定 TUF #{level.tuf_id}{note}", "ok")
        dialog.accept()

    def _bind_entry_to_level(
        self,
        key: str,
        level: LevelInfo,
        parent: Any,
        duplicate_mode: str = "ask",
    ) -> tuple[bool, int, str, str]:
        duplicates = self.library_db.find_by_tuf(int(level.tuf_id), exclude_key=key)
        merge = False
        if duplicates:
            if duplicate_mode == "merge":
                merge = True
            elif duplicate_mode == "keep":
                merge = False
            else:
                choice = self._ask_duplicate(parent, level, duplicates)
                if choice == "cancel":
                    return False, 0, "已取消绑定", key
                merge = choice == "merge"
        try:
            mode = "merge" if merge else "keep" if duplicates else "error"
            bound = self.library_db.bind_tuf(
                key, level, duplicate_mode=mode
            )
        except (KeyError, OSError, ValueError) as exc:
            return False, 0, f"绑定失败：{exc}", key
        return True, len(duplicates) if merge else 0, "", str(bound["key"])

    def _ask_duplicate(
        self,
        parent: Any,
        level: LevelInfo,
        duplicates: list[tuple[str, dict[str, Any]]],
    ) -> str:
        lines = "\n".join(
            f"· {entry.get('song') or '未命名'}（{entry.get('path') or entry.get('folder') or '无路径'}）"
            for _dup_key, entry in duplicates[:4]
        )
        more = f"\n…另有 {len(duplicates) - 4} 条" if len(duplicates) > 4 else ""
        box = QMessageBox(parent)
        box.setWindowTitle("该 TUF 编号已在谱面库中")
        box.setText(
            f"要绑定的 TUF #{level.tuf_id} 已存在于谱面库：\n{lines}{more}\n\n"
            "合并后只保留当前条目，另一条的索引会移除，磁盘文件不会被删除。"
        )
        merge_button = box.addButton("合并为一条", QMessageBox.ButtonRole.AcceptRole)
        keep_button = box.addButton("保留双份", QMessageBox.ButtonRole.ActionRole)
        cancel_button = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked is cancel_button:
            return "cancel"
        return "keep" if clicked is keep_button else "merge"

    def _unbind_library_entry(self, dialog: ChartDetailDialog, key: str) -> None:
        entry = self.library_db.get(key)
        if entry is None:
            return
        name = entry.get("song") or entry.get("filename") or key
        if QMessageBox.question(
            dialog,
            "解除 TUF 绑定",
            f"确定解除「{name}」的 TUF 绑定？\n本地文件不会被修改或删除。",
        ) != QMessageBox.StandardButton.Yes:
            return
        try:
            self.library_db.unbind_tuf(key)
        except (KeyError, OSError, ValueError) as exc:
            self.toast.show_message(f"解除绑定失败：{exc}", "bad", 8000)
            return
        if not self._save_library():
            return
        self._refresh_library()
        self.toast.show_message("已解除 TUF 绑定", "ok")
        dialog.accept()

    def _apply_library_variant(
        self,
        dialog: ChartDetailDialog,
        item: ChartItem,
        member: str,
    ) -> None:
        """切换到谱面包里的某个玩法变体，并原地刷新详情。"""
        if not self._dialog_alive(dialog):
            return
        key = str((item.entry or {}).get("key") or "")
        if not key:
            dialog.set_variant_error("切换失败：条目缺少 key")
            return
        self._ensure_variant_switch_hooks(dialog)
        if needs_background_variant_io(item.entry):
            dialog.set_variant_switching(member)
            state = self._variant_switches.get(dialog)
            if state is not None:
                state["pending"] = (item, member)
                state["worker"].cancel()
                return
            self._start_variant_switch(dialog, item, member)
            return
        try:
            entry = self.library_db.set_variant(key, member)
        except (KeyError, OSError, ValueError) as exc:
            dialog.set_variant_error(f"切换失败：{exc}")
            return
        if not self._save_library():
            return
        self._refresh_library()
        item.entry = entry
        level = LevelInfo.from_dict(entry)
        if level is not None:
            item.level = level
        dialog.refresh_entry(entry, note=f"已切换到变体：{member}")
        self.toast.show_message(f"已切换谱面变体：{member}", "ok")

    def _ensure_variant_switch_hooks(self, dialog: ChartDetailDialog) -> None:
        if getattr(dialog, "_variant_switch_hooks_installed", False):
            return
        dialog.finished.connect(
            lambda _result: self._cancel_variant_switch(dialog, dialog_closed=True)
        )
        dialog.dialogClosed.connect(
            lambda: self._cancel_variant_switch(dialog, dialog_closed=True)
        )
        dialog._variant_switch_hooks_installed = True

    def _start_variant_switch(
        self,
        dialog: ChartDetailDialog,
        item: ChartItem,
        member: str,
    ) -> None:
        if self._closing or not self._dialog_alive(dialog):
            return
        key = str((item.entry or {}).get("key") or "")
        expected = self.library_db.get(key)
        if not key or expected is None:
            dialog.set_variant_error("切换失败：谱面条目已不存在，请重新打开详情")
            return
        dialog.set_variant_switching(member)
        worker = ChartVariantSwitchWorker(
            str(self.library_db.path),
            key,
            member,
            expected_entry=deepcopy(expected),
        )
        state: dict[str, Any] = {
            "worker": worker,
            "thread": None,
            "item": item,
            "member": member,
            "pending": None,
            "terminal": False,
            "thread_finished": False,
            "outcome": None,
            "dialog_closed": False,
        }
        self._variant_switches[dialog] = state

        def on_finished(entry: dict[str, Any]) -> None:
            self._record_variant_switch(dialog, state, "finished", entry)

        def on_failed(message: str) -> None:
            self._record_variant_switch(dialog, state, "failed", message)

        def on_cancelled(message: str) -> None:
            self._record_variant_switch(dialog, state, "cancelled", message)

        def on_thread_finished() -> None:
            state["thread_finished"] = True
            self._finish_variant_switch(dialog, state)

        state["thread"] = self._start_worker(
            worker,
            on_finished=on_finished,
            on_failed=on_failed,
            on_cancelled=on_cancelled,
            on_thread_finished=on_thread_finished,
        )

    def _record_variant_switch(
        self,
        dialog: ChartDetailDialog,
        state: dict[str, Any],
        outcome: str,
        payload: Any,
    ) -> None:
        if self._variant_switches.get(dialog) is not state or state["terminal"]:
            return
        state["terminal"] = True
        state["outcome"] = (outcome, payload)
        self._finish_variant_switch(dialog, state)

    def _finish_variant_switch(
        self,
        dialog: ChartDetailDialog,
        state: dict[str, Any],
    ) -> None:
        if (
            self._variant_switches.get(dialog) is not state
            or not state["terminal"]
            or not state["thread_finished"]
        ):
            return
        outcome, payload = state["outcome"]
        pending = state["pending"]
        closed = bool(state["dialog_closed"]) or not self._dialog_alive(dialog)
        if outcome == "finished":
            self.library_db.load()
            self._refresh_library()
            if pending is None and not closed:
                item = state["item"]
                key = str((item.entry or {}).get("key") or "")
                entry = self.library_db.get(key) or payload
                item.entry = entry
                level = LevelInfo.from_dict(entry)
                if level is not None:
                    item.level = level
                member = state["member"]
                dialog.refresh_entry(entry, note=f"已切换到变体：{member}")
                self.toast.show_message(f"已切换谱面变体：{member}", "ok")
        elif pending is None and not closed:
            if outcome == "cancelled":
                dialog.set_variant_error(payload or "已取消切换谱面变体")
            else:
                dialog.set_variant_error(f"切换失败：{payload}")
        if pending is not None and not closed and not self._closing:
            self._variant_switches.pop(dialog, None)
            next_item, next_member = pending
            self._start_variant_switch(dialog, next_item, next_member)
        else:
            self._variant_switches.pop(dialog, None)

    def _cancel_variant_switch(
        self,
        dialog: ChartDetailDialog,
        *,
        dialog_closed: bool = False,
    ) -> None:
        state = self._variant_switches.get(dialog)
        if state is None:
            return
        if dialog_closed:
            state["dialog_closed"] = True
        state["pending"] = None
        worker = state.get("worker")
        cancel = getattr(worker, "cancel", None)
        if callable(cancel):
            cancel()

    def _fill_tuf_metadata(
        self,
        dialog: ChartDetailDialog,
        item: ChartItem,
        key: str,
    ) -> None:
        """从 TUF 拉取已识别编号的详情并绑定。"""
        if not allowed(self, "online"):
            return
        if not self._dialog_alive(dialog):
            return
        entry = self.library_db.get(key) or item.entry or {}
        try:
            tuf_id = int(entry.get("tuf_id") or 0)
        except (TypeError, ValueError):
            tuf_id = 0
        if tuf_id <= 0:
            dialog.set_tuf_fill_status("补齐失败：条目没有可用的 TUF 编号", error=True)
            return
        dialog.set_tuf_fill_status(f"正在从 TUF 获取 #{tuf_id}…")
        worker = LevelLookupWorker(level_id=tuf_id)
        self._start_worker(
            worker,
            on_finished=lambda results: self._finish_tuf_fill(
                dialog, item, key, results[0] if results else None
            ),
            on_failed=lambda message: self._deliver_tuf_fill_error(dialog, message),
        )

    def _deliver_tuf_fill_error(
        self, dialog: ChartDetailDialog, message: str
    ) -> None:
        if self._dialog_alive(dialog):
            dialog.set_tuf_fill_status(f"补齐失败：{message}", error=True)

    def _finish_tuf_fill(
        self,
        dialog: ChartDetailDialog,
        item: ChartItem,
        key: str,
        level: LevelInfo | None,
    ) -> None:
        if not self._dialog_alive(dialog):
            return
        if level is None:
            dialog.set_tuf_fill_status("补齐失败：TUF 没有返回这张谱面", error=True)
            return
        entry = self.library_db.get(key)
        if entry is None or entry.get("path") != (item.entry or {}).get("path"):
            item.entry = None
            dialog.reject()
            self.toast.show_message("条目已移动或移除，请从谱面库重新打开详情。", "bad", 8000)
            return
        mismatched: list[str] = []
        for field, label in (("song", "曲名"), ("artist", "曲师"), ("charter", "谱师")):
            local_value = str(entry.get(field) or "").strip()
            remote_value = str(getattr(level, field, "") or "").strip()
            if local_value and remote_value and local_value != remote_value:
                mismatched.append(label)
        ok, _merged, message, new_key = self._bind_entry_to_level(key, level, dialog)
        if not ok:
            dialog.set_tuf_fill_status(f"补齐失败：{message}", error=True)
            return
        if not self._save_library():
            current = self.library_db.get(key)
            if current is not None and current.get("path") == (item.entry or {}).get("path"):
                dialog.refresh_entry(dict(current))
                dialog.set_tuf_fill_status("补齐未保存，请刷新后重试。", error=True)
            else:
                item.entry = None
                dialog.reject()
            return
        self._refresh_library()
        updated = self.library_db.get(new_key) or {}
        item.entry = updated
        new_level = LevelInfo.from_dict(updated)
        if new_level is not None:
            item.level = new_level
        note = ""
        if mismatched:
            note = (
                "本地谱面信息与 TUF 不一致（"
                + "、".join(mismatched)
                + "），已按 TUF 显示。"
            )
        dialog.refresh_entry(updated, note=note)
        self.toast.show_message(f"已从 TUF 补齐 #{level.tuf_id}", "ok")

    def _open_batch_bind(self) -> None:
        if not allowed(self, "online"):
            return
        if self._batch_dialog is not None:
            self._batch_dialog.show()
            self._batch_dialog.raise_()
            self._batch_dialog.activateWindow()
            return
        entries = [entry for entry in self.library_db.all() if not entry.get("tuf_id")]
        if not entries:
            self.toast.show_message("没有未匹配的谱面", "ok")
            return
        dialog = BatchBindDialog(
            entries,
            str(self.settings.get("theme") or "dark"),
            self,
        )
        dialog.searchRequested.connect(
            lambda targets: self._start_batch_search(dialog, targets)
        )
        dialog.bindRequested.connect(
            lambda rows: self._bind_batch_entries(dialog, rows)
        )
        dialog.cancelSearchRequested.connect(self._stop_batch_search)
        self._batch_dialog = dialog
        try:
            dialog.exec()
        finally:
            if self._batch_dialog is dialog:
                self._stop_batch_search()
                if self._batch_thread is None or not self._batch_thread.isRunning():
                    self._batch_dialog = None

    def _start_batch_search(self, dialog: BatchBindDialog, targets: list[dict[str, Any]]) -> None:
        if not self._dialog_alive(dialog) or not targets:
            return
        if self._batch_worker is not None:
            return
        worker = BatchLevelLookupWorker(targets)
        token = object()
        self._batch_token = token
        self._batch_worker = worker
        self._batch_dialog = dialog
        worker.progress.connect(
            lambda key, results: _post_to_ui_thread(
                self, self._deliver_batch_results, token, dialog, key, results
            )
        )
        worker.finished.connect(worker.deleteLater)
        worker.cancelled.connect(worker.deleteLater)
        worker.failed.connect(worker.deleteLater)
        self._batch_thread = self._start_worker(
            worker,
            on_thread_finished=lambda: self._settle_batch_search(token, dialog, worker),
        )

    def _stop_batch_search(self) -> None:
        worker = getattr(self, "_batch_worker", None)
        if worker is not None:
            worker.cancel()

    def _deliver_batch_results(
        self, token: object, dialog: BatchBindDialog, key: str, results: list[dict[str, Any]]
    ) -> None:
        if (
            token is self._batch_token and dialog is self._batch_dialog
            and self._dialog_alive(dialog) and not dialog._stopping
        ):
            meta = self._batch_worker.row_meta.get(key) if self._batch_worker else None
            dialog.set_row_results(key, results, meta)

    def _settle_batch_search(
        self, token: object, dialog: BatchBindDialog, worker: BatchLevelLookupWorker
    ) -> None:
        if token is not self._batch_token or worker is not self._batch_worker:
            return
        thread = self._batch_thread
        if thread is not None and thread.isRunning():
            return
        outcome = worker.outcome or {"kind": "failed", "message": "搜索未正常完成"}
        self._batch_worker = None
        self._batch_thread = None
        self._batch_token = None
        if thread is not None:
            self._jobs.pop(thread, None)
        if dialog is self._batch_dialog and self._dialog_alive(dialog):
            if outcome["kind"] == "finished":
                dialog.set_search_finished(outcome["count"])
            elif outcome["kind"] == "cancelled":
                dialog.set_search_cancelled(outcome["count"])
            else:
                dialog.set_error(outcome["message"])
            dialog.search_thread_finished()
            if not dialog.isVisible():
                self._batch_dialog = None

    def _bind_batch_entries(
        self,
        dialog: BatchBindDialog,
        rows: list[tuple[str, LevelInfo]],
    ) -> None:
        if not self._dialog_alive(dialog) or not rows:
            return
        conflicts = 0
        for key, level in rows:
            if not level.tuf_id:
                continue
            if self.library_db.find_by_tuf(int(level.tuf_id), exclude_key=key):
                conflicts += 1
        mode = "ask"
        if conflicts:
            box = QMessageBox(dialog)
            box.setWindowTitle("批量绑定：发现重复编号")
            box.setText(
                f"有 {conflicts} 条要绑定的编号已在谱面库中。\n"
                "要如何处理这些重复记录？"
            )
            merge_all = box.addButton("全部合并", QMessageBox.ButtonRole.AcceptRole)
            keep_all = box.addButton("全部保留双份", QMessageBox.ButtonRole.ActionRole)
            box.addButton("逐条询问", QMessageBox.ButtonRole.ActionRole)
            cancel = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
            box.exec()
            clicked = box.clickedButton()
            if clicked is cancel:
                dialog.refresh_bind_button()
                return
            if clicked is merge_all:
                mode = "merge"
            elif clicked is keep_all:
                mode = "keep"
        bound_keys: set[str] = set()
        skipped = 0
        for key, level in rows:
            if not level.tuf_id:
                skipped += 1
                continue
            ok, _merged, _message, _new_key = self._bind_entry_to_level(key, level, dialog, mode)
            if ok:
                bound_keys.add(key)
            else:
                skipped += 1
        if bound_keys:
            if not self._save_library():
                return
            self._refresh_library()
        self.toast.show_message(
            f"批量绑定完成：成功 {len(bound_keys)} 条，未绑定 {skipped} 条",
            "ok" if not skipped else "warn",
            6000,
        )
        dialog.mark_results(bound_keys, skipped)

    def _show_level_profile(self, path: str) -> None:
        if not allowed(self, "online"):
            return
        if not path or not Path(path).is_file():
            self.toast.show_message("谱面文件不存在，请重新下载", "warn")
            return
        worker = ARDProfileWorker(path)
        self._start_worker(
            worker,
            on_finished=self._on_profile_ready,
            on_failed=lambda text: self.toast.show_message(text, "bad", 6000),
        )

    def _on_profile_ready(self, payload: dict[str, Any]) -> None:
        dialog = LevelProfileDialog(ARDProfile(**payload), self)
        dialog.exec()

    def _open_level_dir(self) -> None:
        if not allowed(self, "local"):
            return
        target = self._level_root()
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self.toast.show_message(f"无法创建谱面目录：{exc}", "bad")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def _open_folder(self, path: str) -> None:
        folder = Path(path)
        if folder.is_file():
            folder = folder.parent
        if not folder.is_dir():
            self.toast.show_message("录制保存目录不存在，可能已被移动或删除", "warn")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _launch_game(self) -> None:
        if not allowed(self, "local"):
            return
        try:
            exe = launch_game(self.settings)
        except UmmError as exc:
            self.toast.show_message(str(exc), "bad", 6000)
            return
        self.toast.show_message(f"已启动 ADOFAI：{exe.name}", "ok")

    def _save_library(self) -> bool:
        try:
            self.library_db.save()
        except (OSError, ValueError) as exc:
            # 同条目并发修改明确失败，刷新旧 UI 快照后由用户重试。
            self.library_db.load()
            self._refresh_library()
            self.toast.show_message(f"谱面库未保存：{exc}", "bad", 8000)
            return False
        return True

    def _open_personal_library(self, mode: str) -> None:
        if not allowed(self, "local") or mode not in ("starred", "recent"):
            return
        self._navigate("library", browse_online=False)
        if self.stack.currentWidget() is self.pages.get("library"):
            self.library.show_tab("local")
            self.library.show_personal(mode)

    def _remember_chart(self, item: ChartItem) -> None:
        key = str((item.entry or {}).get("key") or "")
        if key and self.library_db.get(key) == item.entry:
            if self._edit_personal([key], "opened", ""):
                item.entry = dict(self.library_db.get(key))

    def _edit_personal(self, keys: list[str], action: str, value: str) -> bool:
        if not allowed(self, "local"):
            return False
        writers = (LevelScanWorker, LevelOrganizeWorker, ChartArchiveWorker, ChartVariantSwitchWorker)
        if any(isinstance(worker, writers) and thread.isRunning()
               for thread, worker in self._jobs.items()):
            self.toast.show_message("谱面库正在更新，本次未保存个人记录", "warn")
            return False
        page = self._library_page
        renamed = (action == "rename" and page is not None and keys
                   and page.personal_filter.currentData() == "folder:" + keys[0])
        try:
            self.library_db.edit_personal(keys, action, value)
        except (ValueError, OSError, KeyError) as exc:
            if isinstance(exc, LibraryConflictError):
                self.library_db.load()
                self._refresh_library()
            self.toast.show_message(f"个人记录未保存：{exc}", "bad", 6000)
            return False
        self._refresh_library()
        if renamed:
            page.personal_filter.setCurrentIndex(page.personal_filter.findData("folder:" + value.strip()))
        if action != "opened":
            self.toast.show_message("已保存个人谱面设置", "ok")
        return True

    def _populate_library(self, page: ChartLibraryPage) -> None:
        page.set_collection_names([name for name, _count in self.library_db.collections()])
        page.set_local_entries(self.library_db.all(), folders=self.library_db.personal_folders())

    def _refresh_library(self) -> None:
        if self._library_page is not None:
            self._populate_library(self._library_page)
        self._refresh_home()

    def _refresh_home(self) -> None:
        if getattr(self, "_initializing", False):
            return
        if not hasattr(self, "home"):
            return
        self.home.set_has_draft(bool(self.draft.video_path or self.draft.level or self.draft.title))
        entries = [
            entry for entry in self.library_db.all() if isinstance(entry, dict)
        ] if allowed(self, "local") else []
        records = self.db.all() if allowed(self, "publish") else []

        matched_ids: set[int] = set()
        for entry in entries:
            try:
                matched_ids.add(int(entry.get("tuf_id")))
            except (TypeError, ValueError):
                continue
        submitted_ids: set[int] = set()
        for record in records:
            if not is_tuf_submitted(record):
                continue
            try:
                submitted_ids.add(int(record.get("tuf_id")))
            except (TypeError, ValueError):
                continue

        recent_entries = sorted(
            entries,
            key=lambda entry: str(entry.get("updated_at") or ""),
            reverse=True,
        )[:5]
        recent_charts: list[ChartItem] = []
        for entry in recent_entries:
            level = LevelInfo.from_dict(entry)
            if level is None:
                continue
            recent_charts.append(
                ChartItem(
                    level=level,
                    source="local",
                    entry=dict(entry),
                    downloaded=True,
                    matched=bool(level.tuf_id),
                    submitted=1 if level.tuf_id and int(level.tuf_id) in submitted_ids else 0,
                )
            )

        self.home.set_data(
            local_count=len(entries),
            matched_count=len(matched_ids),
            submitted_count=len(matched_ids & submitted_ids),
            collection_count=len(self.library_db.collections()),
            recent_records=records,
            recent_charts=recent_charts,
            continuation_items=self._build_home_continuations(records),
        )

    def _build_home_continuations(
        self, records: list[dict[str, Any]]
    ) -> list[ContinuationItem]:
        dismissed = self._continuation_dismissed_keys()
        self.home.set_continuation_removed_count(len(dismissed))
        items = build_continuations(
            self.draft,
            records,
            self._download_queue.tasks(),
            current_history_id=self._current_history_id,
            publish_mode=self._publish_mode(),
            dismissed_keys=dismissed,
        )
        owners = {"download": "online", "submission": "publish", "draft": "create"}
        visible = [item for item in items if allowed(self, owners[item.kind])]
        if not allowed(self, "publish"):
            return [replace(item, status="创作草稿", detail="继续编辑文案与素材")
                    if item.kind == "draft" else item for item in visible]
        return visible

    def _continuation_dismissed_keys(self) -> list[str]:
        value = self.settings.get("home_continuation_dismissed", [])
        return list(dict.fromkeys(key for key in value if isinstance(key, str) and key)) if isinstance(value, list) else []

    def _save_continuation_dismissed(self, keys: list[str]) -> bool:
        previous = self.settings.get("home_continuation_dismissed", [])
        self.settings.set("home_continuation_dismissed", keys)
        try:
            self.settings.save()
        except (OSError, ValueError):
            self.settings.set("home_continuation_dismissed", previous)
            self.toast.show_message("未能保存待续办设置，请检查数据目录权限后重试", "warn")
            return False
        self._refresh_home_continuations()
        return True

    def _cancel_continuation_item(self, entry: ContinuationItem) -> None:
        if entry.kind != "download":
            return
        task = self._download_queue.get(entry.task_id)
        if task is not None and task.status in ({STATUS_PENDING} | ACTIVE_STATUSES) and task.status != STATUS_CANCELLING:
            self._cancel_download_task(entry.task_id)

    def _remove_continuation_item(self, entry: ContinuationItem) -> None:
        # 重新核对当前投影和任务状态，拒绝使用过期选中行隐藏仍在运行的下载。
        current = next((item for item in self._build_home_continuations(self.db.all())
                        if item.key == entry.key), None)
        if current is None:
            self._refresh_home_continuations()
            return
        if current.kind == "download" and current.download_status in ({STATUS_PENDING} | ACTIVE_STATUSES):
            self.toast.show_message("请先取消下载，等任务停止后再移除", "warn")
            return
        keys = self._continuation_dismissed_keys()
        if current.key not in keys and self._save_continuation_dismissed(keys + [current.key]):
            self.status_line.show_message("已从待续办移除，可用「恢复已移除项」恢复")

    def _restore_continuation_items(self) -> None:
        if self._save_continuation_dismissed([]):
            self.status_line.show_message("已恢复仍需续办的任务")

    def _refresh_home_continuations(self) -> None:
        if not hasattr(self, "home"):
            return
        self.home.set_continuation_items(
            self._build_home_continuations(self.db.all())
        )

    def _open_continuation_item(self, entry: ContinuationItem) -> None:
        """只打开续办所需页面；实际上传、下载与重试仍由用户触发。"""
        if entry.kind == "draft":
            self._navigate("workspace")
            return
        if entry.kind == "submission":
            record = self.db.get(entry.record_id) if entry.record_id else None
            if record is None:
                self._refresh_home()
                self.toast.show_message("这条投稿记录已不存在，请刷新后重试", "warn")
                return
            self._load_record(record)
            return
        if entry.kind == "download":
            self._show_download_tasks()

    def _adopt_import_root(self, directory: str) -> None:
        selected = Path(directory).resolve()
        configured = str(self.settings.get("level_dir") or "").strip()
        try:
            effective = self._level_root().resolve()
        except OSError:
            effective = selected
        if configured:
            try:
                configured_path = level_dir(configured).resolve()
            except OSError:
                configured_path = Path(configured)
            if selected == configured_path or configured_path in selected.parents:
                return
        elif selected == effective or effective in selected.parents:
            if selected == effective:
                self.settings.set("level_dir", str(selected))
                self.settings.save()
                self.settings_page.load()
            return
        if QMessageBox.question(
            self,
            "设为默认谱面目录",
            f"是否把下面的目录设为默认谱面目录？\n\n{selected}\n\n"
            "导入只建立索引，不移动原文件；开启自动解压时会安全解压压缩包并保留原包。设为默认后，"
            "TUF 新下载和磁盘整理都会以这里为根目录。",
        ) != QMessageBox.StandardButton.Yes:
            return
        self.settings.set("level_dir", str(selected))
        self.settings.save()
        self.settings_page.load()
        self.toast.show_message("已将导入目录设为默认谱面目录", "ok", 5000)

    def _locate_chart_source(self, path: str) -> None:
        if not allowed(self, "local") or not path:
            return
        target = Path(path)
        # 对已跳过的联接只打开所在目录，不跟随联接进入目标。
        try:
            info = target.lstat()
            is_directory = stat.S_ISDIR(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400
        except OSError:
            is_directory = False
        folder = target if is_directory else target.parent
        if not folder.is_absolute() or not folder.is_dir():
            self.toast.show_message("找不到谱面所在目录，文件可能已移动", "warn")
        elif not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
            self.toast.show_message("无法打开谱面所在目录", "warn")

    def _show_scan_report(self) -> None:
        if not allowed(self, "local") or not self._scan_report or self._closing:
            return
        from .scan_report import ScanReportDialog

        report = self._scan_report
        dialog = ScanReportDialog(report, self)
        dialog.locateRequested.connect(self._locate_chart_source)
        dialog.retryRequested.connect(lambda paths: self._retry_scan(report, paths))
        dialog.exec()
        dialog.deleteLater()

    def _scan_busy(self) -> bool:
        if any(isinstance(worker, LevelScanWorker) and thread.isRunning()
               for thread, worker in self._jobs.items()):
            self.toast.show_message("正在扫描谱面，请等当前扫描完成", "info")
            return True
        return False

    def _retry_scan(self, report: dict[str, Any], paths: list[str]) -> None:
        if self._closing or not allowed(self, "local") or self._scan_busy():
            return
        if report is not self._scan_report:
            self.toast.show_message("导入报告已更新，请重新打开后选择", "warn")
            return
        allowed_paths = {row["path"] for row in report["issues"] if row["retryable"]}
        selected = list(dict.fromkeys(paths))
        if not selected or not set(selected) <= allowed_paths:
            self.toast.show_message("请只选择可重新扫描的失败项", "warn")
            return
        worker = LevelScanWorker(
            str(self.library_db.path), report["directory"], retry_paths=selected,
            extract_archives=bool(report.get("extract_archives")),
        )
        self.status_line.show_message(f"正在重新扫描 {len(selected)} 个失败项…")
        self._start_worker(
            worker,
            on_finished=lambda payload: self._finish_scan_retry(report, selected, payload),
            on_failed=lambda message: self.toast.show_message(message, "bad", 6000),
            on_cancelled=self._on_scan_cancelled,
        )

    def _finish_scan_retry(
        self, report: dict[str, Any], selected: list[str], payload: dict[str, Any],
    ) -> None:
        # 未勾选的问题继续保留。重试只统计本次入库，避免把同一文件重复计为新增。
        retried = set(selected)
        remaining = [row for row in report["issues"] if row["path"] not in retried]
        updated = dict(payload)
        updated["issues"] = remaining + list(payload.get("issues", []))
        updated["retained_count"] = len(remaining)
        updated["retry_count"] = len(retried)
        self._on_scan_finished(updated)

    def _import_level_dir(self, *, force_rescan: bool = False) -> None:
        if not allowed(self, "local"):
            return
        if self._scan_busy():
            return
        directory = QFileDialog.getExistingDirectory(
            self,
            "强制重新扫描目录（忽略谱面缓存）" if force_rescan else "选择包含谱面文件或压缩包的目录",
            str(self._level_root()),
        )
        if not directory:
            return
        self._adopt_import_root(directory)
        self.status_line.show_message("正在扫描谱面目录…")
        self.toast.show_message("正在扫描谱面目录，谱面多时需要一会儿…", "ok", 4000)
        worker = LevelScanWorker(
            str(self.library_db.path), directory,
            extract_archives=bool(self.settings.get("auto_extract_levels", True)),
            force_rescan=force_rescan,
        )
        self._start_worker(
            worker,
            on_finished=self._on_scan_finished,
            on_failed=lambda message: self.toast.show_message(message, "bad", 6000),
            on_cancelled=self._on_scan_cancelled,
        )

    def _on_scan_cancelled(self, message: str) -> None:
        if not self._closing:
            self.status_line.show_message(message)
            self.toast.show_message(message, "warn", 5000)

    def _on_scan_finished(self, payload: dict[str, Any]) -> None:
        self.library_db.load()
        self._refresh_library()
        count = int(payload.get("count") or 0)
        created = int(payload.get("created", count) or 0)
        updated = int(payload.get("updated") or 0)
        failed = int(payload.get("failed") or 0)
        skipped = int(payload.get("skipped") or 0)
        scan_errors = payload.get("scan_errors") or []
        extracted = int(payload.get("extracted") or 0)
        extract_errors = payload.get("extract_errors") or []
        self._scan_report = dict(payload)
        # 扫描器的旧统计将解压错误单独列出。报告按本轮来源路径计数，
        # 同一个包既解析失败又迁移失败也只算一项。
        latest = payload.get("issues", [])[int(payload.get("retained_count", 0)):]
        if latest:
            failed_paths = {row["path"] for row in latest if "跳过" not in row["kind"]}
            skipped_paths = {row["path"] for row in latest if "跳过" in row["kind"]}
            failed = len(failed_paths)
            skipped = len(skipped_paths - failed_paths)
            self._scan_report.update(failed=failed, skipped=skipped)
        if self._library_page is not None:
            self._library_page.report_action.setEnabled(True)
        for error in scan_errors[:20]:
            logging.getLogger("adofai").warning("%s", redact_secrets(str(error)))
        title = "重扫完成" if payload.get("retry_count") or payload.get("force_rescan") else "扫描完成"
        cached = int(payload.get("cached") or 0)
        cache_note = f"，复用缓存 {cached}" if cached else ""
        detail = (
            f"新增 {created}，更新 {updated}，自动解压 {extracted}，解压失败 {len(extract_errors)}"
            f"，共失败 {failed}，跳过 {skipped}{cache_note}"
        )
        self.status_line.show_message(f"{title}：{count} 个谱面（{detail}）")
        problems = bool(payload.get("issues") or scan_errors or failed or skipped)
        self.toast.show_message(
            f"{title}：新增 {created}，更新 {updated}，失败 {failed}，跳过 {skipped}{cache_note}。",
            "warn" if problems else "ok", 8000 if problems else 5000,
            action_text="查看报告", action=self._show_scan_report,
        )

    def _prune_library(self) -> None:
        removed = self.library_db.prune_missing()
        if not removed:
            self.toast.show_message("没有失效条目", "ok")
            return
        if not self._save_library():
            return
        self._refresh_library()
        self.toast.show_message(f"已清理 {len(removed)} 个失效条目", "ok")

    def _redownload_library_entry(self, entry: dict[str, Any]) -> None:
        level = LevelInfo.from_dict(entry)
        if level is None or not level.tuf_id:
            self.toast.show_message("该条目没有 TUF 编号，无法重新下载", "warn")
            return
        self._download_library_card(level, refresh_metadata=True)

    def _delete_library_entry(self, key: str) -> None:
        entry = self.library_db.get(key)
        if entry is None:
            return
        name = entry.get("song") or entry.get("filename") or key
        if QMessageBox.question(
            self,
            "从谱面库移除",
            f"确定从谱面库移除「{name}」？\n本地文件不会被删除。",
        ) != QMessageBox.StandardButton.Yes:
            return
        self.library_db.delete(key, delete_file=False)
        if not self._save_library():
            return
        self._refresh_library()

    def _delete_library_entries(self, keys: list[str]) -> None:
        """批量从谱面库索引移除；只删索引，不动磁盘文件。"""
        wanted = [str(key) for key in keys if str(key)]
        if not wanted:
            return
        if len(wanted) == 1:
            self._delete_library_entry(wanted[0])
            return
        if QMessageBox.question(
            self,
            "从谱面库移除",
            f"确定从谱面库移除选中的 {len(wanted)} 个谱面？\n本地文件不会被删除。",
        ) != QMessageBox.StandardButton.Yes:
            return
        removed = sum(
            1
            for key in wanted
            if self.library_db.delete(key, delete_file=False)
        )
        if not removed:
            return
        if not self._save_library():
            return
        self._refresh_library()
        self.toast.show_message(
            f"已从谱面库移除 {removed} 个谱面，本地文件未删除",
            "ok",
        )

    def _start_worker(
        self,
        worker: Any,
        on_finished: Any = None,
        on_failed: Any = None,
        on_cancelled: Any = None,
        on_thread_finished: Any = None,
        uses_browser_profile: bool = False,
    ) -> QThread:
        self._prune_jobs()
        if uses_browser_profile and self._profile_thread is not None:
            raise RuntimeError("工具浏览器仍在使用，请等待当前任务清理完成")
        thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        if on_finished is not None:
            worker.finished.connect(
                lambda *args: _post_to_ui_thread(self, on_finished, *args)
            )
        if on_failed is not None:
            worker.failed.connect(
                lambda *args: _post_to_ui_thread(self, on_failed, *args)
            )
        if on_cancelled is not None and hasattr(worker, "cancelled"):
            worker.cancelled.connect(
                lambda *args: _post_to_ui_thread(self, on_cancelled, *args)
            )
        worker.finished.connect(thread.quit)
        if hasattr(worker, "failed"):
            worker.failed.connect(thread.quit)
        if hasattr(worker, "cancelled"):
            worker.cancelled.connect(thread.quit)
        settled = False

        def finish_thread() -> None:
            nonlocal settled
            if settled:
                return
            # finished 发出时原生线程仍可能在退出；不可提前释放 profile。
            if thread.isRunning():
                QTimer.singleShot(10, finish_thread)
                return
            settled = True
            if uses_browser_profile:
                if self._profile_thread is not thread:
                    return
                self._profile_thread = None
            if on_thread_finished is not None:
                on_thread_finished()

        thread.finished.connect(lambda: _post_to_ui_thread(self, finish_thread))
        thread.finished.connect(self._on_worker_thread_finished)
        self._jobs[thread] = worker
        if uses_browser_profile:
            self._profile_thread = thread
        self._active_workers += 1
        self.status_line.set_busy(True)
        try:
            thread.start()
        except Exception as exc:
            self._jobs.pop(thread, None)
            self._on_worker_thread_finished()
            worker.failed.emit(f"任务启动失败：{exc}")
            finish_thread()
            if uses_browser_profile and self._profile_thread is None:
                if self._active_upload_worker is worker:
                    self._active_upload_worker = None
                    self._active_upload_thread = None
                    self.publish_panel.set_busy(False)
                self._on_browser_job_finished()
        return thread

    def _on_worker_thread_finished(self) -> None:
        self._active_workers = max(0, self._active_workers - 1)
        if hasattr(self, "status_line"):
            self.status_line.set_busy(self._active_workers > 0)

    def _prune_jobs(self) -> None:
        for thread in list(self._jobs):
            if not thread.isRunning():
                self._jobs.pop(thread, None)

    def _on_browser_job_finished(self) -> None:
        if self._profile_thread is not None:
            return
        self._busy = False
        self._browser_job = ""
        self._active_browser_worker = None
        self.check_button.setEnabled(True)
        self.check_button.setText("检查登录")
        self.check_button.setToolTip("")
        if self._history_page is not None:
            self.history.review_sync_button.setEnabled(True)
            self.history.tuf_list_button.setEnabled(True)
        # 登录检查会刷掉状态栏，结束后把未完成下载的提示补回来。
        unfinished = self._download_queue.unfinished_tasks()
        if unfinished:
            self.status_line.show_message(
                f"有 {len(unfinished)} 个未完成下载任务，可在下载任务中心继续"
            )

    def _on_browser_log(self, text: str) -> None:
        self.status_line.show_message(text)

    def _on_worker_log(self, text: str) -> None:
        self.status_line.show_message(text)

    def _on_upload_needs_login(self, text: str) -> None:
        self.publish_panel.set_login_pending(text)
        self.status_line.show_message("等待 B 站登录，可取消本次上传")
        self.toast.show_message(text, "warn", 6000)

    def _on_check_button(self) -> None:
        if self._busy:
            if self._browser_job == "login":
                self._cancel_login()
            return
        self._check_login()

    def _check_login(self) -> None:
        if not allowed(self, "publish"):
            return
        if self._busy:
            return
        self._busy = True
        self._browser_job = "check"
        self.check_button.setEnabled(False)
        self.check_button.setText("检查中…")
        self.bili_chip.setText("B 站：检查中")
        self.tuf_chip.setText("TUF：检查中")
        worker = SessionCheckWorker(self.settings)
        self._active_browser_worker = worker
        worker.log.connect(self._on_browser_log)
        self._start_worker(
            worker,
            on_finished=self._on_session_checked,
            on_failed=self._on_session_failed,
            on_thread_finished=self._on_browser_job_finished,
            uses_browser_profile=True,
        )

    def _on_session_checked(self, data: dict[str, Any]) -> None:
        bili = bool(data.get("bili"))
        tuf = bool(data.get("tuf"))
        tuf_error = str(data.get("tuf_error") or "")
        self._set_account_chips(bili, tuf, data.get("tuf_name", ""), tuf_error)
        self._update_workspace_accounts(bili, tuf, tuf_error)
        self.settings_page.set_login_status(bili, tuf)
        if bili and tuf:
            self.toast.show_message("双站登录态正常", "ok")
        elif tuf_error:
            self.toast.show_message(
                "TUF 服务暂不可用，稍后再点“检查登录”重试", "warn", 6000
            )
        else:
            self.toast.show_message("有站点未登录，点“检查登录”旁的浏览器登录入口", "warn")

    def _on_session_failed(self, message: str) -> None:
        self.bili_chip.setText("B 站：未检测")
        self.tuf_chip.setText("TUF：未检测")
        self._last_login_error = redact_secrets(str(message))
        logging.getLogger("adofai").error(
            "登录态检查失败：%s", self._last_login_error
        )
        self.toast.show_message(
            f"登录态检查失败：{friendly_browser_error(message)}",
            "error",
            8000,
        )

    def _set_account_chips(
        self, bili: bool, tuf: bool, tuf_name: str = "", tuf_error: str = ""
    ) -> None:
        self.bili_chip.setText("B 站：已登录" if bili else "B 站：未登录")
        self.bili_chip.setObjectName("ChipOk" if bili else "ChipBad")
        if tuf:
            self.tuf_chip.setText(f"TUF：{tuf_name}" if tuf_name else "TUF：已登录")
            self.tuf_chip.setObjectName("ChipOk")
        elif tuf_error:
            # 服务端临时故障不能显示成「未登录」，否则会误导去重新登录。
            self.tuf_chip.setText("TUF：服务暂不可用")
            self.tuf_chip.setObjectName("ChipWarn")
        else:
            self.tuf_chip.setText("TUF：未登录")
            self.tuf_chip.setObjectName("ChipBad")
        for widget in (self.bili_chip, self.tuf_chip):
            widget.style().unpolish(widget)
            widget.style().polish(widget)

    def _login(self) -> None:
        if not allowed(self, "publish"):
            return
        if self._busy:
            self.toast.show_message("当前有浏览器任务在执行，请先等它结束或关闭登录窗口", "warn", 6000)
            return
        self._busy = True
        self._browser_job = "login"
        self.check_button.setEnabled(True)
        self.check_button.setText("取消登录")
        self.check_button.setToolTip("取消本次登录并释放工具浏览器")
        worker = LoginWorker(self.settings)
        self._active_browser_worker = worker
        worker.log.connect(self._on_browser_log)
        self._start_worker(
            worker,
            on_finished=self._on_login_finished,
            on_failed=self._on_login_failed,
            on_thread_finished=self._on_browser_job_finished,
            uses_browser_profile=True,
        )
        self.toast.show_message(
            "请在打开的浏览器里登录 B 站与 TUF；关闭浏览器窗口可取消登录",
            "info",
            7000,
        )

    def _cancel_login(self) -> None:
        worker = self._active_browser_worker
        if worker is None or not hasattr(worker, "cancel"):
            return
        worker.cancel()
        self.check_button.setEnabled(False)
        self.check_button.setText("正在取消…")
        self.status_line.show_message("正在取消登录…")
        self.toast.show_message("正在取消登录，请稍候…", "info", 3000)

    def _on_login_finished(self, data: dict[str, Any]) -> None:
        bili = bool(data.get("bili"))
        tuf = bool(data.get("tuf"))
        self._set_account_chips(bili, tuf)
        self._update_workspace_accounts(bili, tuf)
        self.settings_page.set_login_status(bili, tuf)
        self.toast.show_message("双站登录完成", "ok")

    def _on_login_failed(self, message: str) -> None:
        self._last_login_error = redact_secrets(str(message))
        logging.getLogger("adofai").error("登录失败：%s", self._last_login_error)
        if message == "登录已取消":
            self.status_line.show_message("登录已取消")
            self.toast.show_message("登录已取消", "info", 5000)
            return
        # 其余四类（浏览器起不来 / 窗口被关 / 等待超时 / 窗口开着没登录）
        # 都由 LoginWorker 给出可操作文案，这里统一弹窗展示。
        self.status_line.show_message("登录未完成")
        self._show_error_dialog("登录失败", message, clean_browser_error(message))

    def _copy_diagnostics(self) -> None:
        """设置页「复制诊断信息」：版本 / 系统 / 浏览器候选 / profile / 最近错误。"""

        text = build_diagnostics(
            self.settings,
            app_version=__version__,
            last_error=self._last_login_error,
        )
        QApplication.clipboard().setText(text)
        self.settings_page.set_diagnostics_status(
            "已复制到剪贴板，可直接粘贴给作者（不含 Cookie）。"
        )
        self.toast.show_message("诊断信息已复制到剪贴板", "ok")

    def _show_error_dialog(self, title: str, summary: str, details: str = "") -> None:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Critical)
        box.setWindowTitle(title)
        box.setText(summary)
        if details and details != summary:
            box.setDetailedText(details)
        box.exec()

    def _validate(self) -> list[str]:
        issues = check_draft(
            self.draft,
            banned_words=self.settings.get("banned_words"),
            check_video_file=True,
            publish_mode=self._publish_mode(),
        )
        return [issue.message for issue in issues if issue.is_error]

    def _publish_mode(self) -> str:
        mode = str(self.settings.get("publish_mode") or "dual")
        return "bili_only" if mode == "bili_only" else "dual"

    def _start_upload(self) -> None:
        if not allowed(self, "publish"):
            return
        if self._busy:
            return
        self._on_draft_changed()
        errors = self._validate()
        if errors:
            QMessageBox.warning(self, "还不能上传", "\n".join(errors))
            return
        if not self.draft.title.strip():
            QMessageBox.warning(self, "还不能上传", "请先填写标题。")
            return
        if QMessageBox.question(
            self,
            "仅上传到 B 站" if self._publish_mode() == "bili_only" else "上传到 B 站",
            (
                "当前为仅 B 站模式：只上传视频，不会提交 TUF。\n"
                if self._publish_mode() == "bili_only"
                else ""
            )
            + "将打开浏览器并自动填写投稿页、上传视频。\n上传期间请不要关闭浏览器，继续吗？",
        ) != QMessageBox.StandardButton.Yes:
            return
        if self._busy:
            return
        self.publish_panel.clear_log()
        self.publish_panel.set_busy(True, "上传 B 站")
        self.publish_panel.set_progress(0)
        self._busy = True
        self.status_line.show_message("正在上传 B 站…")
        self._navigate("workspace")
        self.workspace.open_publish_step()
        worker = BiliUploadWorker(
            self.settings,
            self.draft.video_path,
            self.draft.cover_path,
            self.draft.title,
            self.draft.description,
            self.draft.tags,
            self.draft.partition,
            self.draft.creative_declaration,
            cover_path_43=self.draft.cover_path_43,
        )
        worker.log.connect(self.publish_panel.append_log)
        worker.progress.connect(self.publish_panel.set_progress)
        worker.stage.connect(self.publish_panel.set_stage)
        worker.needs_login.connect(self._on_upload_needs_login)
        worker.needs_manual.connect(self._on_upload_needs_manual)
        worker.manual_resolved.connect(self.publish_panel.clear_manual_pending)
        self._active_browser_worker = worker
        self._active_upload_worker = worker
        self._browser_job = "upload"
        self._active_upload_thread = self._start_worker(
            worker,
            on_thread_finished=lambda: self._settle_upload_job(worker),
            uses_browser_profile=True,
        )
        if self._active_upload_worker is not worker:
            self._active_upload_thread = None

    def _collect_completed_upload(self) -> None:
        worker = self._active_upload_worker
        thread = self._active_upload_thread
        if worker is not None and thread is not None and not thread.isRunning():
            self._settle_upload_job(worker)

    def _settle_upload_job(self, worker: BiliUploadWorker) -> None:
        if self._active_upload_worker is not worker:
            return
        thread = self._active_upload_thread
        if thread is not None and thread.isRunning():
            return
        outcome = worker.outcome
        if outcome is None:
            return
        # 关闭流程可先于排队的 thread.finished 回调收集终态。
        if self._profile_thread is thread:
            self._profile_thread = None
        self._active_upload_worker = None
        self._active_upload_thread = None
        try:
            if outcome["kind"] == "finished":
                self._on_upload_finished(outcome["data"])
            elif outcome["kind"] == "cancelled":
                self._on_upload_cancelled(outcome["message"])
            else:
                self._on_upload_failed(outcome["message"])
            for warning in outcome.get("warnings", ()):
                self.publish_panel.append_log("浏览器清理提示：" + warning)
        finally:
            self.publish_panel.set_busy(False)
            self._on_browser_job_finished()

    def _on_upload_needs_manual(self, message: str) -> None:
        self.publish_panel.set_manual_pending(message)
        self.status_line.show_message("等待你在浏览器里完成投稿")
        self.toast.show_message(
            "请在浏览器里完成界面提示的操作，完成后点「我已完成」；"
            "也可以点「取消并关闭浏览器」",
            "warn",
            9000,
        )

    def _on_manual_done(self) -> None:
        worker = self._active_browser_worker
        if worker is None or not hasattr(worker, "confirm_manual"):
            return
        worker.confirm_manual()
        self.publish_panel.set_manual_accepted()

    def _on_manual_cancel(self) -> None:
        worker = self._active_browser_worker
        if worker is None or not hasattr(worker, "cancel"):
            return
        worker.cancel()
        self.publish_panel.set_manual_cancelling()
        self.status_line.show_message("正在取消上传…")

    def _on_upload_finished(self, data: dict[str, Any]) -> None:
        bvid = str(data.get("bvid") or "").strip()
        self.publish_panel.set_progress(100)
        bili_only = self._publish_mode() == "bili_only"
        status = next_status_after_bvid("draft", self._publish_mode())
        if bvid:
            self.draft.bvid = bvid
            self.workspace.update_bvid(bvid)
            self.publish_panel.set_bvid(bvid)
            self.publish_panel.append_log(
                f"√ B 站投稿完成：https://www.bilibili.com/video/{bvid}"
            )
            self.toast.show_message(f"B 站上传完成：{bvid}", "ok")
            self.status_line.show_message(
                "仅 B 站投稿完成，本次不提交 TUF"
                if bili_only
                else "B 站投稿完成，下一步提交 TUF"
            )
        else:
            # 重新投稿时不能沿用上一条视频的 BV 号。
            self.draft.bvid = ""
            self.workspace.update_bvid("")
            self.publish_panel.append_log(
                "× 页面已确认投稿成功，但没有抓到 BV 号：等待补填 BV，"
                "请到 B 站稿件管理页复制 BV 后点“保存 BV”。"
            )
            self.toast.show_message(
                "投稿成功但没抓到 BV 号，请补填 BV", "warn", 8000
            )
            self.status_line.show_message("B 站投稿完成，等待补填 BV 号")
        self.draft.status = status
        self.publish_panel.set_draft(self.draft)
        draft_saved = self._persist_draft()
        saved = self._save_upload_record(status)
        if draft_saved is False or saved is None:
            message = "B 站已确认投稿成功，但本地数据未能全部保存；请保留当前窗口，不要重复投稿。"
            self.publish_panel.append_log(message)
            self.status_line.show_message(message)
            self.toast.show_message(message, "bad", 10000)

    def _on_upload_failed(self, message: str) -> None:
        detail = clean_browser_error(message)
        self.publish_panel.append_log("× " + detail)
        logging.getLogger("adofai").error(
            "B 站上传失败：%s", redact_secrets(message)
        )
        if not self._closing and not self._close_decision_active:
            self._show_error_dialog(
                "B 站上传失败",
                friendly_browser_error(message),
                detail,
            )
        self.status_line.show_message("B 站上传失败")
        if self.draft.video_path or self.draft.title:
            self._save_upload_record("draft", last_error=detail[:500])

    def _on_upload_cancelled(self, message: str) -> None:
        self.publish_panel.append_log(message)
        self.status_line.show_message(message)
        if not self._closing and not self._close_decision_active:
            self.toast.show_message(message, "info")
        if self.draft.video_path or self.draft.title:
            self._save_upload_record("draft")

    def _save_upload_record(self, status: str, **extra: Any) -> dict[str, Any] | None:
        """把本次上传结果落库：已有草稿记录就更新，否则新建一条。"""

        current = (
            self.db.get(self._current_history_id) if self._current_history_id else None
        )
        record = draft_to_record(
            self.draft,
            format_accuracy(self.draft.judgements),
            status=status,
            **extra,
        )
        if current is not None and current.get("status") == "draft":
            ok, saved = self._write_history("update", self._current_history_id, record)
            saved = saved or record
        else:
            ok, saved = self._write_history("add", record)
        if not ok:
            return None
        self._current_history_id = saved.get("id", "")
        self._refresh_history()
        return saved

    def _start_tuf(self) -> None:
        if not allowed(self, "publish"):
            return
        if self._busy:
            return
        self._on_draft_changed()
        if self._publish_mode() == "bili_only":
            self.toast.show_message("当前是仅 B 站模式，本次不会提交 TUF", "warn")
            return
        if not self.draft.bvid:
            self.toast.show_message("先拿到 BV 号，才能提交 TUF", "warn")
            return
        if not self.draft.level or not self.draft.level.tuf_id:
            self.toast.show_message("缺少 TUF 谱面信息", "error")
            return
        if not self.draft.feeling_rating.strip():
            self.toast.show_message("TUF 投稿需要体感难度，例如 G12", "warn")
            return
        # 弹窗里的判定摘要与实际提交同源：同一组判定值、默认版本与中旋规则。
        preview_judgements, midspin_reduced = prepare_submission_judgements(
            self.draft.judgements,
            int(getattr(self.draft.level, "midspin_count", 0) or 0),
            DEFAULT_ADOFIA_VERSION,
        )
        summary = format_judgement_summary(
            preview_judgements,
            midspin_reduced,
            DEFAULT_ADOFIA_VERSION,
            self.draft.x_perfect,
        )
        if QMessageBox.question(
            self,
            "提交 TUF",
            f"将向 TUF 提交：{self.draft.level.song}（ID {self.draft.level.tuf_id}）\n"
            f"准确率 {format_accuracy(self.draft.judgements)}\n"
            f"{summary}\n继续吗？",
        ) != QMessageBox.StandardButton.Yes:
            return
        if self._busy:
            return
        self.publish_panel.set_busy(True, "提交 TUF")
        self._busy = True
        self.publish_panel.append_log("正在提交 TUF 记录…")
        self.status_line.show_message("正在提交 TUF…")
        worker = TufSubmitWorker(
            self.settings,
            self.draft.level,
            self.draft.bvid,
            self.draft.judgements,
            self.draft.speed,
            self.draft.feeling_rating,
            self.draft.is_no_hold_tap,
            self.draft.is_12k,
            self.draft.is_16k,
            self.draft.x_perfect,
        )
        worker.log.connect(self.publish_panel.append_log)
        self._start_worker(
            worker,
            on_finished=self._on_tuf_finished,
            on_failed=self._on_tuf_failed,
            on_thread_finished=self._on_browser_job_finished,
            uses_browser_profile=True,
        )

    def _on_tuf_finished(self, data: dict[str, Any]) -> None:
        self.publish_panel.set_busy(False)
        record_id = data.get("record_id", "")
        self.draft.tuf_record_id = record_id
        self.draft.status = "submitted"
        # 提交后回读到的审核字段（可能为空）：只写 review_*，不碰 status。
        review = data.get("review")
        if isinstance(review, dict):
            for key, value in review.items():
                if hasattr(self.draft, key):
                    setattr(self.draft, key, value)
            self.publish_panel.set_review(
                self.draft.review_status,
                self.draft.review_checked_at,
                self.draft.review_message,
            )
        self.publish_panel.set_draft(self.draft)
        self.publish_panel.set_tuf_ok(record_id)
        self.publish_panel.append_log(f"√ TUF 提交成功 {record_id}".strip())
        draft_saved = self._persist_draft()
        updates = {
            "status": "submitted",
            "tuf_record_id": record_id,
            "accuracy": format_accuracy(self.draft.judgements),
            "bvid": self.draft.bvid,
        }
        if isinstance(review, dict) and review:
            updates.update(review)
        if data.get("review_mismatch"):
            updates["review_mismatch"] = True
        if self._current_history_id and self.db.get(self._current_history_id):
            saved_ok, _ = self._write_history("update", self._current_history_id, updates)
        else:
            existing = next(
                (item for item in self.db.all() if item.get("bvid") == self.draft.bvid),
                None,
            )
            if existing:
                saved_ok, _ = self._write_history("update", existing["id"], updates)
                if saved_ok:
                    self._current_history_id = existing["id"]
            else:
                saved_ok, saved = self._write_history("add",
                    draft_to_record(self.draft, format_accuracy(self.draft.judgements), **updates)
                )
                if saved_ok:
                    self._current_history_id = saved["id"]
        self._refresh_history()
        if not saved_ok:
            self.status_line.show_message("TUF 已提交，本地历史未保存；请保留当前草稿，不要重复提交。")
            return
        if draft_saved is False:
            message = "TUF 已提交且历史已保存，但草稿未保存；请保留当前窗口，不要重复提交。"
            self.status_line.show_message(message)
            self.toast.show_message(message, "bad", 10000)
            return
        if data.get("review_mismatch"):
            # 提交已经成功；这里只是回读自检发现判定对不上，提示去 TUF 核对。
            self.publish_panel.append_log(
                "! 回读判定与提交值不一致，请到 TUF 记录页核对"
            )
            self.toast.show_message(
                "TUF 已提交，但回读判定与提交值不一致，请到 TUF 核对",
                "warn",
                9000,
            )
        else:
            self.toast.show_message("双投完成！TUF 记录已提交", "ok", 5000)
        self.status_line.show_message("双投完成")

    def _on_tuf_failed(self, message: str) -> None:
        self.publish_panel.set_busy(False)
        self.publish_panel.append_log("× " + message)
        logging.getLogger("adofai").error("TUF 提交失败：%s", message)
        first_line = (message or "TUF 提交失败").splitlines()[0][:180]
        self.toast.show_message(f"TUF 提交失败：{first_line}", "error", 8000)
        self.status_line.show_message("TUF 提交失败")

    def _set_history_error(self, message: str) -> None:
        self._history_error = message
        if self._history_page is not None:
            self._history_page.set_error(message)

    def _sync_review(self) -> None:
        """读回 TUF 审核状态；未登录只提示，绝不修改本地记录。"""

        if not allowed(self, "publish"):
            return
        if self._busy:
            self.toast.show_message(
                "当前有浏览器任务在执行，请稍后再同步审核状态", "warn", 6000
            )
            return
        records = [
            dict(item)
            for item in self.db.all()
            if is_tuf_submitted(item)
            and (item.get("tuf_record_id") or item.get("bvid"))
        ]
        if not records:
            self.toast.show_message("没有可同步审核状态的已投稿记录", "warn")
            return
        self._busy = True
        self._browser_job = "review"
        if self._history_page is not None:
            self._history_page.review_sync_button.setEnabled(False)
        self.status_line.show_message("正在同步 TUF 审核状态…")
        worker = TufReviewSyncWorker(self.settings, records)
        worker.log.connect(self._on_browser_log)
        self._start_worker(
            worker,
            on_finished=self._on_review_synced,
            on_failed=self._on_review_failed,
            on_thread_finished=self._on_browser_job_finished,
            uses_browser_profile=True,
        )

    def _on_review_synced(self, data: dict[str, Any]) -> None:
        if self._history_page is not None:
            self._history_page.review_sync_button.setEnabled(True)
        updates = data.get("updates") or []
        current_review: dict[str, Any] | None = None
        applied = 0
        save_failed = False
        draft_saved = True
        for update in updates:
            if not isinstance(update, dict):
                continue
            record_id = str(update.get("id") or "")
            values = {key: value for key, value in update.items() if key != "id"}
            if not record_id or not values:
                continue
            ok, saved = self._write_history("update", record_id, values)
            if not ok:
                save_failed = True
                break
            if saved is None:
                continue
            applied += 1
            if record_id == self._current_history_id:
                current_review = values
                if self.draft is not None:
                    for key, value in values.items():
                        if hasattr(self.draft, key):
                            setattr(self.draft, key, value)
        if current_review is not None and self.draft is not None:
            if self._workspace_page is not None:
                self._workspace_page.publish_panel.set_review(
                    self.draft.review_status,
                    self.draft.review_checked_at,
                    self.draft.review_message,
                )
            draft_saved = self._persist_draft() is not False
        if applied:
            self._refresh_history()
        if save_failed:
            self._set_history_error("审核结果未能全部保存，请检查目录权限或磁盘空间后重试。")
            return
        if not draft_saved:
            message = "历史审核结果已更新，但草稿未保存；请保留当前窗口后重试。"
            self._set_history_error(message)
            self.status_line.show_message(message)
            self.toast.show_message(message, "bad", 10000)
            return

        message = str(data.get("message") or "")
        if data.get("auth_error"):
            self._set_history_error(message or "TUF 未登录，审核状态未更新。请登录后重新同步。")
            self.toast.show_message(
                message or "TUF 未登录，审核状态未更新", "warn", 7000
            )
            self.status_line.show_message("审核状态未同步：TUF 未登录")
            return
        if data.get("retryable"):
            self._set_history_error(message or "TUF 服务暂不可用，请稍后重新同步。")
            self.toast.show_message(
                message or "TUF 服务暂不可用，请稍后重试", "warn", 7000
            )
            self.status_line.show_message("审核状态未同步：服务暂不可用")
            return
        failed = data.get("failed") or []
        self._set_history_error(f"{len(failed)} 条审核记录读取失败，可重新同步。" if failed else "")
        if applied:
            self.toast.show_message(f"审核状态已同步：更新 {applied} 条", "ok", 5000)
        else:
            self.toast.show_message("没有匹配到可更新的审核记录", "warn", 6000)
        self.status_line.show_message(
            f"审核同步完成，{len(failed)} 条读取失败" if failed else "审核状态同步完成"
        )

    def _on_review_failed(self, message: str) -> None:
        if self._history_page is not None:
            self._history_page.review_sync_button.setEnabled(True)
        first_line = (message or "同步审核状态失败").splitlines()[0][:180]
        self._set_history_error(f"同步审核状态失败：{first_line}。可重新同步。")
        logging.getLogger("adofai").error("同步审核状态失败：%s", first_line)
        self.toast.show_message(f"同步审核状态失败：{first_line}", "error", 8000)
        self.status_line.show_message("同步审核状态失败")

    def _open_tuf_submission_list(self) -> None:
        """打开 TUF 只读投稿列表；不读也不写本地记录。"""

        if not allowed(self, "publish"):
            return
        if self._busy:
            self.toast.show_message(
                "当前有浏览器任务正在执行，请稍后再查看 TUF 投稿记录", "warn", 6000
            )
            return
        if self._tuf_list_dialog is None:
            dialog = TufSubmissionListDialog(self)
            dialog.refreshRequested.connect(self._reload_tuf_submission_list)
            dialog.finished.connect(self._cancel_tuf_submission_list)
            self._tuf_list_dialog = dialog
        self._tuf_list_dialog.set_loading()
        self._tuf_list_dialog.show()
        self._tuf_list_dialog.raise_()
        self._tuf_list_dialog.activateWindow()
        self._start_tuf_submission_list()

    def _reload_tuf_submission_list(self) -> None:
        if self._busy:
            if self._tuf_list_dialog is not None:
                self._tuf_list_dialog.set_failed(
                    "当前有浏览器任务正在执行，请稍后再点「重新读取」"
                )
            return
        if self._tuf_list_dialog is not None:
            self._tuf_list_dialog.set_loading()
        self._start_tuf_submission_list()

    def _start_tuf_submission_list(self) -> None:
        if not allowed(self, "publish"):
            return
        if self._busy:
            return
        self._busy = True
        self._browser_job = "tuf-list"
        if self._history_page is not None:
            self._history_page.tuf_list_button.setEnabled(False)
        self.status_line.show_message("正在读取 TUF 投稿记录…")
        worker = TufSubmissionListWorker(self.settings)
        self._tuf_list_worker = worker

        def ready(data: dict[str, Any]) -> None:
            if self._tuf_list_worker is worker:
                self._on_tuf_submission_list(data)

        def failed(message: str) -> None:
            if self._tuf_list_worker is worker:
                self._on_tuf_submission_list_failed(message)

        def stopped() -> None:
            self._tuf_list_worker = None
            self._on_browser_job_finished()

        self._start_worker(
            worker,
            on_finished=ready,
            on_failed=failed,
            on_thread_finished=stopped,
            uses_browser_profile=True,
        )

    def _cancel_tuf_submission_list(self, _result: int) -> None:
        worker = self._tuf_list_worker
        if worker is not None:
            # 丢弃已排队的旧结果，但浏览器占用必须等线程退出后再释放。
            self._tuf_list_worker = None
            worker.cancel()
            self.status_line.show_message("已取消读取 TUF 投稿记录")

    def _on_tuf_submission_list(self, data: dict[str, Any]) -> None:
        local_ids = {
            str(item.get("tuf_record_id"))
            for item in self.db.all()
            if item.get("tuf_record_id")
        }
        if self._tuf_list_dialog is not None:
            self._tuf_list_dialog.set_result(data, local_ids)
        items = data.get("items") or []
        if data.get("auth_error"):
            self.status_line.show_message("TUF 投稿记录：未登录")
        elif data.get("retryable"):
            self.status_line.show_message("TUF 投稿记录：服务暂不可用")
        elif data.get("message") and data.get("failed"):
            self.status_line.show_message("TUF 投稿记录：部分页读取失败")
        else:
            self.status_line.show_message(f"TUF 投稿记录：{len(items)} 条")

    def _on_tuf_submission_list_failed(self, message: str) -> None:
        first_line = (message or "读取 TUF 投稿记录失败").splitlines()[0][:180]
        if self._tuf_list_dialog is not None:
            self._tuf_list_dialog.set_failed(first_line)
        logging.getLogger("adofai").error("读取 TUF 投稿记录失败：%s", first_line)
        self.toast.show_message(f"读取 TUF 投稿记录失败：{first_line}", "error", 8000)
        self.status_line.show_message("读取 TUF 投稿记录失败")

    def _refresh_history(self) -> None:
        records = self.db.all()
        if self._history_page is not None:
            self._history_page.set_records(records)
        if self._workspace_page is not None:
            self._workspace_page.set_recent(records)
        if self._library_page is not None:
            self._library_page.set_submitted_records(records)
        self._refresh_home()

    def _load_record(self, record: dict[str, Any]) -> None:
        if not allowed(self, "publish"):
            return
        draft = self._draft_from_record(record)
        current = replace(self.draft, updated_at="")
        empty = Draft(partition=self.settings.get("default_partition") or "单机游戏")
        if current != draft and current != empty:
            box = QMessageBox(self)
            box.setWindowTitle("载入历史投稿")
            box.setText("载入后，当前草稿会被替换。要先把当前内容另存到投稿历史吗？")
            save = box.addButton("另存并载入", QMessageBox.ButtonRole.AcceptRole)
            discard = box.addButton("放弃并载入", QMessageBox.ButtonRole.DestructiveRole)
            cancel = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(cancel)
            box.setEscapeButton(cancel)
            box.exec()
            if box.clickedButton() is save:
                snapshot = draft_to_record(current, format_accuracy(current.judgements))
                if not self._write_history("add", snapshot)[0]:
                    return
                self._refresh_history()
            elif box.clickedButton() is not discard:
                return
        self._current_history_id = record.get("id", "")
        self._replace_draft(draft)
        self._navigate("workspace")
        self._refresh_home_continuations()
        self.toast.show_message("已载入历史记录，可修改后重新发布", "ok")

    def _delete_record(self, record_id: str) -> None:
        if not self._write_history("delete", record_id)[0]:
            return
        if self._current_history_id == record_id:
            self._current_history_id = ""
        self._refresh_history()

    def _clear_history(self) -> None:
        if not self._write_history("clear")[0]:
            return
        self._current_history_id = ""
        self._refresh_history()
        self.toast.show_message("历史记录已清空", "ok")

    def _draft_from_record(self, record: dict[str, Any]) -> Draft:
        level = LevelInfo(
            tuf_id=record.get("tuf_id"),
            song=record.get("song", ""),
            artist=record.get("artist", ""),
            charter=record.get("charter", ""),
            bpm=record.get("bpm"),
            duration_ms=record.get("duration_ms"),
            difficulty=record.get("difficulty", ""),
            base_score=record.get("base_score"),
            video_link=record.get("level_video_link", ""),
            tilecount=record.get("tilecount"),
            auto_tile_count=int(record.get("auto_tile_count") or 0),
        )
        return Draft(
            video_path=record.get("video_path", ""),
            chart_path=record.get("chart_path", ""),
            cover_path=record.get("cover_path", ""),
            # 旧记录没有这个键，按空串处理，副槽留空即可。
            cover_path_43=record.get("cover_path_43", ""),
            level=level if level.song or level.tuf_id else None,
            judgements=dict(record.get("judgements") or {}),
            speed=float(record.get("speed") or 1.0),
            feeling_rating=record.get("feeling_rating", ""),
            title=record.get("title", ""),
            description=record.get("description", ""),
            tags=list(record.get("tags") or []),
            partition=record.get("partition") or "单机游戏",
            creative_declaration=record.get("creative_declaration") or "内容无需标注",
            bvid=record.get("bvid", ""),
            tuf_record_id=record.get("tuf_record_id", ""),
            review_status=record.get("review_status") or "",
            review_checked_at=record.get("review_checked_at") or "",
            review_message=record.get("review_message") or "",
            review_assignee=record.get("review_assignee") or "",
            review_flags=record.get("review_flags")
            if isinstance(record.get("review_flags"), (list, dict))
            else None,
            review_judgements=dict(record.get("review_judgements") or {}),
            status=record.get("status") or "draft",
            is_no_hold_tap=bool(record.get("is_no_hold_tap", False)),
            is_12k=bool(record.get("is_12k", False)),
            is_16k=bool(record.get("is_16k", False)),
            x_perfect=bool(record.get("x_perfect", False)),
        )

    def _on_bvid_committed(self, bvid: str) -> None:
        self.draft.bvid = bvid
        self.workspace.update_bvid(bvid)
        self._persist_draft()
        if self._current_history_id and self.db.get(self._current_history_id):
            current = self.db.get(self._current_history_id) or {}
            status = next_status_after_bvid(
                current.get("status"), self._publish_mode()
            )
            self._write_history("update",
                self._current_history_id,
                {
                    "bvid": bvid,
                    "bili_url": f"https://www.bilibili.com/video/{bvid}",
                    "status": status,
                },
            )
            self._refresh_history()

    def _save_settings(self, values: dict[str, Any]) -> bool:
        previous = dict(self.settings._data)
        self.settings.update(values)
        try:
            self.settings.save()
        except ValueError as exc:
            self.settings._data = previous
            self.settings_page._appearance_error(str(exc))
            return False
        except OSError:
            self.settings._data = previous
            self.settings_page._appearance_error("无法写入设置文件，请检查目录权限或磁盘空间后重试。")
            return False
        self._appearance_preview = None
        self._apply_theme()
        if self._preview_page is not None:
            self.preview.settings = self.settings
        if self._workspace_page is not None:
            self._workspace_page.settings = self.settings
            self._workspace_page.refresh_snippets()
            self._workspace_page.set_publish_mode(self._publish_mode())
        self.toast.show_message("设置已保存", "ok")
        return True

    def _clear_login_data(self) -> None:
        if self._busy:
            self.toast.show_message("当前有任务在执行，请稍后再清除", "warn")
            return
        root = base_dir().resolve()
        profile = Path(self.settings.get("browser_profile_dir") or str(browser_profile_dir())).resolve()
        if not is_safe_profile_path(profile, root):
            QMessageBox.warning(
                self,
                "已拒绝自动删除",
                "当前浏览器配置目录不在工具数据目录内。\n"
                "为避免误删你日常使用的 Edge/Chrome 配置，工具不会自动删除，请手动处理。",
            )
            return
        if QMessageBox.question(
            self,
            "清除登录数据",
            "将删除工具专用浏览器配置里的登录 Cookie。\n"
            "不会影响你日常使用的 Edge/Chrome。\n\n继续吗？",
        ) != QMessageBox.StandardButton.Yes:
            return
        # 确认对话框会运行嵌套事件循环，返回后重新核对占用。
        if self._busy or self._profile_thread is not None:
            self.toast.show_message("当前有任务在执行，请稍后再清除", "warn")
            return
        import shutil

        try:
            if profile.exists():
                shutil.rmtree(profile)
        except OSError as exc:
            self.toast.show_message(f"清除失败：{exc}", "error", 6000)
            return
        self._set_account_chips(False, False)
        self._update_workspace_accounts(False, False)
        self.settings_page.set_login_status(False, False)
        self.toast.show_message("登录数据已清除，下次使用需要重新登录", "ok")

    def _start_umm_update(self, mirror: str) -> None:
        if not allowed(self, "mods"):
            return
        if self._umm_update_worker is not None:
            return
        worker = UmmUpdateWorker(mirror)
        self._umm_update_worker = worker
        worker.progress.connect(
            lambda message, percent: _post_to_ui_thread(
                self, self.umm.set_update_progress, message, percent
            )
        )
        worker.finished.connect(
            lambda version, target: _post_to_ui_thread(
                self, self.umm.set_update_done, version, target
            )
        )
        worker.failed.connect(
            lambda message: _post_to_ui_thread(self, self.umm.set_update_failed, message)
        )
        worker.cancelled.connect(
            lambda _message: _post_to_ui_thread(self, self.umm.set_update_cancelled)
        )
        thread = self._start_worker(
            worker,
            on_thread_finished=self._on_umm_update_finished,
        )
        worker._thread = thread  # type: ignore[attr-defined]

    def _cancel_umm_update(self) -> None:
        if self._umm_update_worker is not None:
            self._umm_update_worker.cancel()

    def _on_umm_update_finished(self) -> None:
        self._umm_update_worker = None

    def _start_umm_action(self, action: str, payload: dict[str, Any]) -> None:
        """把模组页的文件操作放进后台线程，避免界面假死。"""
        if not allowed(self, "mods"):
            return
        if self._umm_action:
            self.toast.show_message("已有模组操作正在进行，请稍候", "warn")
            return
        payload = dict(payload or {})
        self._umm_action = action
        self.umm.set_action_busy(True, self.umm.action_label(action))
        worker = UmmActionWorker(self.settings, action, payload)
        self._umm_action_worker = worker
        self._start_worker(
            worker,
            on_finished=lambda finished_action, result: self._on_umm_action_finished(
                finished_action, payload, result
            ),
            on_failed=lambda message: self._on_umm_action_failed(
                action, payload, message
            ),
        )

    def _on_umm_action_finished(
        self, action: str, payload: dict[str, Any], result: Any
    ) -> None:
        self._umm_action = ""
        self._umm_action_worker = None
        if action == "uninstall_bridge":
            self.settings.set("bridge_auto_install", False)
            self.settings.save()
        self.umm.set_action_busy(False)
        self.umm.refresh()
        self.umm.show_action_result(action, payload, result)
        self.toast.show_message(self._umm_action_toast(action, payload), "ok", 4000)

    def _on_umm_action_failed(
        self, action: str, payload: dict[str, Any], message: str
    ) -> None:
        self._umm_action = ""
        self._umm_action_worker = None
        self.umm.set_action_busy(False)
        self.umm.refresh()
        self.umm.show_action_error(action, str(message))

    @staticmethod
    def _umm_action_toast(action: str, payload: dict[str, Any]) -> str:
        name = str(payload.get("display_name") or payload.get("mod_id") or "模组")
        if action == "install_umm":
            return "UMM 已安装"
        if action == "uninstall_umm":
            return "UMM 已卸载"
        if action == "install_local_update":
            return "本地更新包已安装"
        if action == "install_local_mod":
            return "本地模组已安装"
        if action == "install_mod":
            return f"{name} 已安装"
        if action == "uninstall_mod":
            return "模组已卸载"
        if action == "set_mod_enabled":
            enabled = bool(payload.get("enabled"))
            return f"{name} 已{'启用' if enabled else '禁用'}"
        if action == "install_bridge":
            return "Bridge 已安装"
        if action == "repair_bridge":
            return "Bridge 已修复"
        if action == "uninstall_bridge":
            return "Bridge 已卸载"
        return "操作完成"

    def _check_updates_on_startup(self) -> None:
        """启动后静默检查一次；不打断已开始的手动检查。"""
        if not bool(self.settings.get("auto_check_updates", True)):
            return
        repo = str(self.settings.get("update_repo") or "").strip()
        if not repo:
            repo = str(DEFAULT_SETTINGS["update_repo"] or "").strip()
        if not repo or self._update_check_worker is not None:
            return
        self._check_update(repo, silent=True)

    def _resume_deferred_update_check(self) -> None:
        if self._startup_update_deferred and not self._closing and not self._close_decision_active:
            self._startup_update_deferred = False
            self._startup_update_timer.start()

    def _check_update(self, repo: str, *, silent: bool = False) -> None:
        if self._update_check_worker is not None:
            return
        self._clear_missing_pending_update()
        if self._update_verify_worker is not None:
            if silent:
                self._startup_update_deferred = True
            return
        if self._close_decision_active or self._closing:
            return
        if self._update_download_worker is not None:
            # 下载安装包期间不并发检查，避免刷新界面把进度区冲掉。
            if not silent:
                self.toast.show_message("更新包正在下载中，请稍候", "warn")
            return
        try:
            repo = normalize_repo(repo)
        except UpdateError as exc:
            if silent:
                logging.getLogger("adofai").info(
                    "启动时检查更新失败：%s", exc
                )
            else:
                self.settings_page.set_update_error(str(exc))
                if not (repo or "").strip():
                    self.toast.show_message("未配置更新仓库", "warn")
                else:
                    self.toast.show_message(str(exc), "error", 6000)
            return
        self.settings.set("update_repo", repo)
        self.settings.save()
        worker = UpdateCheckWorker(repo, __version__)
        self._update_check_worker = worker
        if not silent:
            self.settings_page.set_update_busy(True)
        self._start_worker(
            worker,
            on_finished=(
                (lambda result: self._handle_update_checked(result, silent=True))
                if silent
                else self._on_update_checked
            ),
            on_failed=(
                (lambda message: self._handle_update_check_failed(message, silent=True))
                if silent
                else self._on_update_check_failed
            ),
            on_thread_finished=self._on_update_check_finished,
        )

    def _on_update_checked(self, result: dict[str, Any]) -> None:
        self._handle_update_checked(result, silent=False)

    def _handle_update_checked(
        self, result: dict[str, Any], *, silent: bool
    ) -> None:
        self.settings_page.set_update_busy(False)
        self.settings_page.show_update_result(result)
        self._update_result = dict(result)
        self.home_controls.update_notice(result)
        if result.get("has_update"):
            # 整卡点击只切到设置页的「软件更新」卡片，不依赖 html_url：
            # 离线演示的 release JSON 没有发布页地址，同样要能点。
            latest = str(result.get("latest") or "").strip()
            hint = (
                f"发现新版本 {latest}，点击前往设置页更新"
                if latest
                else "发现新版本，点击前往设置页更新"
            )
            self.toast.show_message(
                hint,
                "warn",
                5000,
                card_action=self._goto_update_section,
            )
        elif not silent:
            self.toast.show_message("当前已是最新版本", "ok")

    def _on_update_check_failed(self, message: str) -> None:
        self._handle_update_check_failed(message, silent=False)

    def _handle_update_check_failed(self, message: str, *, silent: bool) -> None:
        self._update_result = {}
        if silent:
            logging.getLogger("adofai").info("启动时检查更新失败：%s", message)
            return
        self.settings_page.set_update_busy(False)
        self.settings_page.set_update_error(message)
        self.toast.show_message(f"检查更新失败：{message}", "error", 6000)

    def _on_update_check_finished(self) -> None:
        self._update_check_worker = None

    def _goto_update_section(self) -> None:
        """定位软件更新，保留检查结果、下载进度及未保存的设置。"""
        if self.stack.currentWidget() is not self.settings_page:
            # _navigate 仍检查 _may_leave_settings；此入口不重新 load()，
            # 否则会隐藏刚查到的更新按钮，或清掉正在显示的下载进度。
            self._navigate("settings", reload_settings=False)
        if self.stack.currentWidget() is not self.settings_page:
            return
        # 首次切页要等布局完成后再定位滚动区域。
        QTimer.singleShot(0, self.settings_page.focus_update_section)

    def _open_update_page(self, url: str) -> None:
        if not url.startswith(("https://", "http://")):
            self.toast.show_message("下载页地址无效", "error")
            return
        QDesktopServices.openUrl(QUrl(url))

    # -- 应用内下载并替换更新 ---------------------------------------------

    def _start_update_download(self) -> None:
        """用户点「下载并安装更新」后才开始下载，绝不静默进行。"""
        if self._update_download_worker is not None:
            self.toast.show_message("更新包正在下载中，请稍候", "warn")
            return
        self._clear_missing_pending_update()
        if self._update_verify_worker is not None or self._close_decision_active or self._closing:
            return
        self._startup_update_timer.stop()
        result = self._update_result or {}
        assets = result.get("assets")
        if not isinstance(assets, list):
            assets = []
        exe_asset = pick_exe_asset(assets)
        if exe_asset is None:
            self.toast.show_message(
                "这个版本没有可下载的 exe 安装包，请打开发布页手动更新",
                "warn",
                6000,
            )
            return
        if self._pending_update:
            answer = QMessageBox.question(
                self, "替换保留的更新包",
                "已有保留的更新包。是否放弃其待安装记录，下载本次检查到的版本？\n"
                "原文件不会被删除；选择「否」继续保留原更新。",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            self._discard_pending_update()
        checksum_asset = find_checksum_asset(assets, exe_asset)
        worker = UpdateDownloadWorker(exe_asset, checksum_asset)
        self._rejected_update = None
        self._update_download_worker = worker
        worker.progress.connect(
            lambda received, total: _post_to_ui_thread(
                self, self._on_update_download_progress, received, total
            )
        )
        worker.stage.connect(
            lambda stage: _post_to_ui_thread(
                self, self._on_update_download_stage, stage
            )
        )
        self.settings_page.set_update_download_started()
        self._start_worker(
            worker,
            on_finished=self._on_update_download_finished,
            on_failed=self._on_update_download_failed,
            on_cancelled=self._on_update_download_cancelled,
            on_thread_finished=self._on_update_download_worker_finished,
        )

    def _cancel_update_download(self) -> None:
        worker = self._update_download_worker
        if worker is None:
            return
        self.settings_page.set_update_download_cancelling()
        worker.cancel()

    def _on_update_download_finished(self, result: dict[str, Any]) -> None:
        payload = dict(result or {})
        if not payload or payload == self._pending_update or payload == self._rejected_update:
            return
        # 成功结果不能因关闭/取消与信号投递交错而被丢掉。
        self._pending_update = payload
        self._rejected_update = None
        self._persist_pending_update()
        auto_install = install_target() is not None
        self.settings_page.set_update_download_finished(
            payload, auto_install=auto_install
        )
        verified = (
            "并通过 SHA256 校验"
            if payload.get("checksum_verified")
            else "（发布未提供 SHA256 校验文件）"
        )
        if auto_install:
            message = f"更新包已下载{verified}，关闭窗口时可选择安装或保留，不会直接替换"
        else:
            message = (
                f"更新包已下载{verified}；当前是源码运行，不会自动替换"
                "（更新包会保留，关闭窗口不会直接安装）"
            )
        level = "ok" if payload.get("checksum_verified") and auto_install else "warn"
        self.toast.show_message(message, level, 7000)

    def _on_update_download_progress(self, received: int, total: int) -> None:
        if not self._closing and not self._pending_update and not self._rejected_update:
            self.settings_page.set_update_download_progress(received, total)

    def _on_update_download_stage(self, stage: str) -> None:
        if not self._closing and not self._pending_update and not self._rejected_update:
            self.settings_page.set_update_download_stage(stage)

    def _on_update_download_failed(self, message: str) -> None:
        if self._close_decision_active:
            self._deferred_update_outcome = ("failed", message)
            return
        if self._closing or self._pending_update:
            return
        self.settings_page.set_update_download_error(message)
        self.toast.show_message(f"更新下载失败：{message}", "error", 7000)

    def _on_update_download_cancelled(self, _message: str) -> None:
        if self._close_decision_active:
            self._deferred_update_outcome = ("cancelled", _message)
            return
        if self._closing or self._pending_update:
            return
        self.settings_page.set_update_download_cancelled()
        self.toast.show_message("已取消下载更新", "info")

    def _collect_completed_update(self) -> None:
        worker = self._update_download_worker
        result = getattr(worker, "result", None)
        if result:
            self._on_update_download_finished(result)

    def _on_update_download_worker_finished(self) -> None:
        self._collect_completed_update()
        self._update_download_worker = None

    def _persist_pending_update(self) -> bool:
        target = install_target()
        self.settings.set("pending_update", {
            "payload": self._pending_update,
            "target": str(target) if target else "",
        })
        try:
            self.settings.save()
        except OSError:
            logging.getLogger("adofai").exception("无法保存待安装更新")
            return False
        return True

    def _discard_pending_update(self) -> None:
        self._rejected_update = self._pending_update
        self._pending_update = None
        self.settings.set("pending_update", {})
        try:
            self.settings.save()
        except OSError:
            logging.getLogger("adofai").exception("无法清理待安装更新记录")

    def _clear_missing_pending_update(self) -> None:
        if self._pending_update and not Path(str(self._pending_update.get("path") or "")).is_file():
            self._discard_pending_update()
            self.settings_page.set_update_download_error("保留的更新包已丢失，请重新下载")

    def _restore_pending_update(self) -> None:
        saved = self.settings.get("pending_update")
        if not isinstance(saved, dict) or not saved:
            return
        payload = saved.get("payload")
        target = install_target()
        if not isinstance(payload, dict) or saved.get("target") != (str(target) if target else ""):
            return
        if not Path(str(payload.get("path") or "")).is_file():
            self._discard_pending_update()
            return
        # 构造窗口只启动后台工作，绝不在 GUI 线程读完整个包。
        self._verify_update_package(payload, restoring=True)

    def _verify_update_package(self, payload: dict[str, Any], *, restoring: bool = False) -> bool:
        if self._update_verify_worker is not None:
            return False
        worker = UpdateVerifyWorker(payload)
        self._update_verify_worker = worker
        dialog = QProgressDialog("正在重新校验保留更新包的 SHA256…", "取消校验", 0, 0, self)
        dialog.setWindowTitle("校验更新包")
        dialog.setWindowModality(Qt.WindowModality.WindowModal)
        dialog.setMinimumDuration(0)
        dialog.setAutoClose(False)
        dialog.setAutoReset(False)
        self._update_verify_dialog = dialog
        self.settings_page.set_update_status("正在后台校验保留的更新包，可取消…", None)
        stopped = []
        # cancel() 只设置 Event；不能排进正在 run() 中的 worker 事件循环。
        dialog.canceled.connect(lambda: worker.cancel())

        def finished() -> None:
            stopped.append(True)
            self._update_verify_worker = None
            self._update_verify_dialog = None
            if worker.outcome == "finished":
                if restoring:
                    self._on_update_download_finished(payload)
                dialog.accept()
            elif worker.outcome == "failed":
                self._rejected_update = payload
                self._discard_pending_update()
                self._rejected_update = payload
                self.settings_page.set_update_download_error(worker.message)
                dialog.reject()
            else:
                # 取消校验不是丢弃缓存。安装校验取消后保留原包；启动
                # 校验取消后保留记录供下次启动，但不宣称已校验。
                if restoring:
                    self._pending_update = dict(payload)
                if not self._closing:
                    self.settings_page.set_update_status("已取消校验，更新包未安装；可重新检查更新", "warn")
                dialog.reject()
            dialog.deleteLater()
            self._resume_deferred_update_check()

        self._start_worker(worker, on_thread_finished=finished)
        if restoring:
            dialog.show()
            return False
        # 嵌套循环仅用于显示可取消进度；整包读取在 worker 线程。
        dialog.exec()
        if not stopped:
            worker.cancel()
            return False
        return worker.outcome == "finished"

    def _confirm_pending_update_close(self) -> str:
        path = str((self._pending_update or {}).get("path") or "")
        if install_target() is None:
            answer = QMessageBox.question(
                self, "更新包已就绪",
                f"当前是源码运行，不会自动替换。更新包保留在：\n{path}\n\n"
                "选择「是」仅退出并保留更新包；「取消」返回应用。",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            return "keep" if answer == QMessageBox.StandardButton.Yes else "cancel"
        answer = QMessageBox.question(
            self, "更新包已就绪",
            f"更新包已下载，尚未安装：\n{path}\n\n"
            "选择「是」安装并退出；「否」仅退出并保留更新包；「取消」返回应用。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        return {QMessageBox.StandardButton.Yes: "install", QMessageBox.StandardButton.No: "keep"}.get(answer, "cancel")

    def _launch_pending_update_install(self) -> bool:
        """仅在用户明确选择安装后交接；失败时窗口必须保留。"""
        pending = self._pending_update
        target = install_target()
        if not pending or target is None:
            return False
        new_file = Path(str(pending.get("path") or ""))
        sha256 = str(pending.get("sha256") or "")
        verification_started = time.monotonic()
        logging.getLogger("adofai").info("update phase=install-validation-start")
        verified = self._verify_update_package(pending)
        logging.getLogger("adofai").info(
            "update phase=install-validation-finished accepted=%s elapsed_ms=%.1f",
            verified, (time.monotonic() - verification_started) * 1000,
        )
        if not verified:
            return False
        if self._pending_update != pending or any(t.isRunning() for t in self._jobs):
            return False
        dialog = QProgressDialog("正在等待安装助手确认接管，确认后才会退出……", "取消", 0, 0, self)
        dialog.setWindowTitle("准备安装更新")
        dialog.setWindowModality(Qt.WindowModality.WindowModal)
        dialog.setMinimumDuration(0)
        dialog.show()

        def keep_waiting() -> bool:
            QApplication.processEvents()
            return (not dialog.wasCanceled() and self._pending_update == pending
                    and not any(t.isRunning() for t in self._jobs))

        try:
            script = launch_install_helper(target, new_file, sha256, keep_waiting)
        except Exception as exc:
            if isinstance(exc, SelfUpdateCancelled):
                self.settings_page.set_update_status("已取消安装交接，应用未退出，更新包仍保留", "warn")
                return False
            logging.getLogger("adofai").exception("无法启动更新替换脚本")
            QMessageBox.warning(self, "未能安装更新", f"安装交接失败，应用未退出，更新包仍保留。\n{exc}")
            return False
        finally:
            dialog.close()
            dialog.deleteLater()
        logging.getLogger("adofai").info(
            "update phase=gui-exit-authorized script=%s target=%s", script, target
        )
        return True

    def _login_adofaitools(self) -> None:
        if not allowed(self, "mods"):
            return
        if self._busy or self._tools_login_worker is not None:
            self.toast.show_message("当前有浏览器任务在执行，请先等待它结束", "warn")
            return
        self._busy = True
        self._browser_job = "tools-login"
        worker = AdofaiToolsLoginWorker(self.settings)
        self._tools_login_worker = worker
        worker.log.connect(
            lambda message: _post_to_ui_thread(self, self.umm.set_tools_login_progress, message)
        )
        worker.finished.connect(
            lambda _token: _post_to_ui_thread(self, self.umm.set_tools_login_done)
        )
        worker.failed.connect(
            lambda message: _post_to_ui_thread(self, self.umm.set_tools_login_failed, message)
        )
        self._start_worker(
            worker,
            on_thread_finished=self._on_tools_login_finished,
            uses_browser_profile=True,
        )

    def _on_tools_login_finished(self) -> None:
        if self._profile_thread is not None:
            return
        self._tools_login_worker = None
        self._on_browser_job_finished()

    def _load_adofaitools_mods(self, request: dict[str, Any]) -> None:
        if not allowed(self, "mods"):
            return
        request = dict(request)
        token = load_token(self.settings)
        if not token:
            self.umm.set_tools_error("请先登录 ADOFAI Tools", request)
            return
        worker = AdofaiToolsListWorker(token, request["resource_type"], request["page"],
                                      keyword=request["keyword"], request_id=request["request_id"])
        self._start_worker(
            worker, on_finished=self.umm.set_tools_items,
            on_failed=lambda message: self._on_adofaitools_list_failed(message, request),
        )

    def _on_adofaitools_list_failed(self, message: str, request: dict[str, Any]) -> None:
        if not self.umm.accepts_tools_response(request):
            return
        if "登录已失效" in str(message):
            clear_token()
            self.settings.set("adofaitools_token", "")
            self.settings.save()
        self.umm.set_tools_error(message, request)

    def _load_adofaitools_detail(self, item: dict[str, Any]) -> None:
        if not allowed(self, "mods"):
            return
        item = dict(item)
        token = load_token(self.settings)
        if not token:
            self.umm.set_tools_detail_error("请先登录 ADOFAI Tools", item)
            return
        worker = AdofaiToolsDetailWorker(token, item)
        self._start_worker(worker, on_finished=self.umm.set_tools_detail,
                           on_failed=lambda message: self.umm.set_tools_detail_error(message, item))

    def _download_adofaitools_mod(self, item: Any) -> None:
        if not allowed(self, "mods"):
            return
        token = load_token(self.settings)
        if not token:
            self.umm.set_tools_download_failed("请先登录 ADOFAI Tools")
            return
        worker = AdofaiToolsDownloadWorker(token, dict(item), self.settings)
        worker.progress.connect(lambda message: _post_to_ui_thread(self, self.umm.set_tools_download_progress, message))
        self._start_worker(worker, on_finished=self.umm.set_tools_download_done,
                           on_failed=self.umm.set_tools_download_failed)

    def _apply_theme(self) -> None:
        apply_appearance(self.settings, QApplication.instance())
        self._on_theme_changed(active_theme())

    def _preview_appearance(self, values: dict[str, Any]) -> None:
        self._appearance_preview = dict(values)
        apply_appearance(values, QApplication.instance())
        self._on_theme_changed(active_theme())

    def _cancel_appearance_preview(self) -> None:
        if self._appearance_preview is None:
            return
        self._appearance_preview = None
        self._apply_theme()

    def _on_theme_changed(self, theme: str) -> None:
        """主题变化的统一分发点（UI-4 起由 theme_bus 触发）。"""
        appearance = self._appearance_preview if self._appearance_preview is not None else self.settings
        if hasattr(self, "background"):
            self.background.set_appearance(appearance)
        if hasattr(self, "home"):
            self.home.set_appearance(appearance)
        if hasattr(self, "sidebar"):
            self.sidebar.refresh_theme()
        self._adapt_top_bar()
        if hasattr(self, "status_line"):
            self.status_line.refresh_theme()
        if hasattr(self, "toast"):
            self.toast.update()
        if getattr(self, "_workspace_page", None) is not None:
            self._workspace_page.step_bar.set_theme(theme)
            self._workspace_page.set_navigation_button_geometry()
        if getattr(self, "_library_page", None) is not None:
            self._library_page.set_theme(theme)
        for page in getattr(self, "pages", {}).values():
            refresh = getattr(page, "refresh_theme", None)
            if callable(refresh):
                refresh()
        styleguide = getattr(self, "_styleguide_page", None)
        if styleguide is not None:
            refresh = getattr(styleguide, "refresh_theme", None)
            if callable(refresh):
                refresh()
        dialog = getattr(self, "_download_dialog", None)
        if dialog is not None:
            refresh = getattr(dialog, "refresh_theme", None)
            if callable(refresh):
                refresh()
            else:
                dialog.set_theme(theme)

    def _open_login_settings(self) -> None:
        """点 TopBar 登录芯片：跳到设置页的登录区。

        已经在设置页时不重新 ``load()``，避免冲掉未保存的修改。
        """

        if not allowed(self, "publish"):
            return
        already_there = self.stack.currentWidget() is self.settings_page
        self._navigate("settings", reload_settings=not already_there)
        QTimer.singleShot(0, self.settings_page.focus_login_section)

    def _open_obs_settings(self) -> None:
        self._navigate("settings")
        QTimer.singleShot(0, self.settings_page.focus_obs_section)

    def _obs_settings(self) -> tuple[str, int, str]:
        values = self.settings_page.collect()
        self.settings.update(
            {
                "obs_host": values.get("obs_host") or "127.0.0.1",
                "obs_port": values.get("obs_port") or 4455,
                "obs_password": values.get("obs_password") or "",
                "obs_exe_path": values.get("obs_exe_path") or "",
            }
        )
        self.settings.save()
        host = str(self.settings.get("obs_host") or "127.0.0.1").strip() or "127.0.0.1"
        try:
            port = int(self.settings.get("obs_port") or 4455)
        except (TypeError, ValueError):
            port = 4455
        password = str(self.settings.get("obs_password") or "")
        return host, port, password

    def _obs_set_busy(self, busy: bool, text: str = "") -> None:
        self._obs_active = busy or getattr(self, "_recording", False)
        self.settings_page.set_obs_busy(busy, text)
        self.home.set_obs_busy(busy)

    def _obs_test_connection(self) -> None:
        if not allowed(self, "create"):
            return
        self._obs_launch_timer.stop()
        host, port, password = self._obs_settings()
        self._obs_set_busy(True, "正在连接 OBS…")
        self._obs.test_connection(host, port, password)

    def _obs_launch(self) -> None:
        if not allowed(self, "create"):
            return
        if self._obs_launch_timer.isActive():
            self.toast.show_message("正在启动 OBS，请稍候…", "warn", 3000)
            return

        self._obs_settings()
        self._obs_set_busy(True, "正在检查 OBS…")
        if is_obs_running():
            self._obs_set_busy(True, "OBS 已在运行，正在测试连接…")
            self.toast.show_message(
                "OBS 已在运行，正在测试连接…", "info", 4000
            )
            self._obs_launch_timer.start(200)
            return

        executable = find_obs_executable(
            str(self.settings.get("obs_exe_path") or "")
        )
        if executable is None:
            self._obs_set_busy(False, "未找到 OBS，请选择 obs64.exe。")
            executable = self._choose_obs_executable()
            if executable is None:
                message = (
                    f"未找到 OBS。已自动查找：{OBS_SEARCH_LOCATIONS}。"
                    "如果确实装了 OBS，可以在「设置 → OBS → 高级设置」里点"
                    "「OBS 程序」旁的「选择」，手动指定 obs64.exe。"
                )
                self.settings_page.set_obs_status(message, "bad")
                self.toast.show_message(
                    "未找到 OBS，可以在「设置 → OBS」里手动选择 obs64.exe。",
                    "bad",
                    8000,
                )
                return
            self.settings.set("obs_exe_path", str(executable))
            self.settings.save()
            self.settings_page.obs_exe_path_input.setText(str(executable))
            self.settings_page.set_obs_advanced_visible(True)

        try:
            launch_obs(executable)
        except (OSError, ValueError) as exc:
            message = f"启动 OBS 失败：{exc}"
            self._obs_set_busy(False, message)
            self.settings_page.set_obs_status(message, "bad")
            self.toast.show_message(message, "bad", 8000)
            return

        self._obs_set_busy(
            True, f"已找到 OBS：{executable}，正在启动，约 5 秒后自动测试连接…"
        )
        self.toast.show_message(
            "正在启动 OBS，稍后自动测试连接…", "info", 5000
        )
        self._obs_launch_timer.start()

    def _choose_obs_executable(self) -> Path | None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择 OBS 程序",
            "",
            "OBS Studio (obs64.exe);;可执行文件 (*.exe);;所有文件 (*.*)",
        )
        return Path(path) if path else None

    def _on_obs_test_ok(self) -> None:
        self._obs_set_busy(False)
        self.settings_page.set_obs_status(
            "已连接 OBS，可以开始录制。", "ok"
        )
        self.toast.show_message("OBS 连接成功", "ok")

    def _obs_start_recording(self) -> None:
        if not allowed(self, "create"):
            return
        host, port, password = self._obs_settings()
        self._obs_set_busy(True, "正在请求 OBS 开始录制…")
        self._obs.start_recording(host, port, password)

    def _on_obs_record_started(self) -> None:
        self._obs_set_busy(False)
        self._obs_active = self._recording = True
        self.settings_page.set_obs_recording(True)
        self.settings_page.set_obs_status("OBS 正在录制。", "ok")
        self.toast.show_message("OBS 已开始录制", "ok")

    def _obs_stop_recording(self) -> None:
        if not allowed(self, "create"):
            return
        host, port, password = self._obs_settings()
        self._obs_set_busy(True, "正在请求 OBS 停止录制…")
        self._obs.stop_recording(host, port, password)

    def _on_obs_record_stopped(self, path: str) -> None:
        self._obs_set_busy(False)
        self._obs_active = self._recording = False
        self.settings_page.set_obs_recording(False)
        path = str(path or "").strip()
        if not path:
            self.settings_page.set_obs_status(
                "录制已停止，但 OBS 没有返回保存路径。请检查 OBS 的录制输出设置。",
                "warn",
            )
            self.toast.show_message(
                "录制已停止，但 OBS 没有返回保存路径", "warn", 6000
            )
            return
        self.settings_page.set_obs_output_path(path)
        self.settings_page.set_obs_status(f"录制已保存：{path}", "ok")
        self.toast.show_message(
            f"录制已保存：\n{path}",
            "ok",
            12000,
            action_text="打开文件夹",
            action=lambda: self._open_folder(path),
        )

    def _on_obs_failed(self, message: str) -> None:
        self._obs_set_busy(False)
        self._obs_active = self._recording = False
        self.settings_page.set_obs_recording(False)
        self.settings_page.set_obs_status(message, "bad")
        self.toast.show_message(message, "bad", 8000)

    def _check_sav(self, path: str) -> None:
        if not allowed(self, "online"):
            return
        result = check_strict(path or None)
        self.settings_page.set_sav_result(result.message, result.strict)
        if result.strict:
            self.toast.show_message("判定模式为严格 ✓", "ok")
        elif result.strict is False:
            self.toast.show_message(result.message, "warn", 5000)
        else:
            self.toast.show_message(result.message, "warn", 5000)

    def moveEvent(self, event) -> None:  # type: ignore[override]
        super().moveEvent(event)
        self._schedule_window_visibility_check()

    def changeEvent(self, event) -> None:  # type: ignore[override]
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            self._schedule_window_visibility_check()

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        if hasattr(self, "sidebar"):
            self.sidebar.set_compact(self.width() < 1180)
        self._adapt_top_bar()
        self._schedule_window_visibility_check()
        if hasattr(self, "toast") and self.toast.isVisible():
            self.toast.hide()
        if hasattr(self, "status_line"):
            self.status_line.position_panel()

    def _adapt_top_bar(self) -> None:
        if not hasattr(self, "page_subtitle"):
            return
        compact = self.width() < 1180
        self.help_button.setText("帮助" if compact else "帮助与反馈")
        self.page_subtitle.setVisible(not compact)
        compact_accounts = compact and text_scale() >= 150
        self.bili_chip.setVisible(not compact_accounts)
        self.tuf_chip.setVisible(not compact_accounts)
        self.account_menu_button.setToolTip(
            f"{self.bili_chip.text()} · {self.tuf_chip.text()}\n检查登录、账号与浏览器设置"
        )
        if hasattr(self, "status_line"):
            self.status_line.meta_label.setVisible(not compact_accounts)
            self.status_line.text_label.setMinimumWidth(0)
            self.status_line.text_label.setWordWrap(compact_accounts)

    def _resume_after_declined_close(self) -> None:
        outcomes, self._deferred_download_outcomes = self._deferred_download_outcomes, {}
        for task_id, (kind, message) in outcomes.items():
            task = self._download_queue.get(task_id)
            if task is None or task.status not in ACTIVE_STATUSES:
                continue
            if kind == "failed":
                self._download_queue.mark_failed(task_id, message)
            else:
                self._download_queue.mark_cancelled(task_id, message)
        self._sync_download_ui()
        self._save_download_queue()
        update_outcome, self._deferred_update_outcome = self._deferred_update_outcome, None
        if update_outcome and not self._pending_update:
            kind, message = update_outcome
            if kind == "failed":
                self._on_update_download_failed(message)
            else:
                self._on_update_download_cancelled(message)
        self._resume_deferred_update_check()
        # 仅恢复本轮被暂停的派发，不启动重启后等待用户点继续的任务。
        if outcomes or self._download_dispatch_deferred:
            self._download_dispatch_deferred = False
            QTimer.singleShot(0, self, self._pump_download_queue)

    def _prepare_close(self) -> bool:
        self._install_update_on_close = False
        self._collect_completed_upload()
        self._collect_completed_update()
        self._prune_jobs()
        for dialog in list(self._variant_switches):
            self._cancel_variant_switch(dialog)
        running = [thread for thread in self._jobs if thread.isRunning()]
        # 线程停止不等于 UI 已收到终态；保留 worker 的整个交接窗口。
        update_in_flight = self._update_download_worker is not None and not self._pending_update
        if running or self._busy or update_in_flight:
            answer = QMessageBox.question(
                self, "任务进行中",
                "仍有任务在执行或收尾。退出将取消未完成任务，不会直接安装更新。确定退出吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return False
            # 模态询问期间可能已经完成；取消不能抹掉成功结果。
            # 此时只抑制任务取消回声，不停止主题/热键/OBS；拒绝关闭会复位。
            self._closing = True
            # 模态询问运行了嵌套事件循环，必须重新取实际线程集合。
            running = [thread for thread in self._jobs if thread.isRunning()]
            worker = self._update_download_worker
            if worker is not None:
                worker.cancel()
            for thread in running:
                active_worker = self._jobs.get(thread)
                if active_worker is not None and active_worker is not worker and hasattr(active_worker, "cancel"):
                    active_worker.cancel()
                thread.quit()
            wait_deadline = time.monotonic() + 6.0
            for thread in running:
                remaining_ms = max(0, int((wait_deadline - time.monotonic()) * 1000))
                if remaining_ms <= 0:
                    break
                if thread.isRunning():
                    thread.wait(remaining_ms)
            self._collect_completed_upload()
            self._collect_completed_update()
            if any(thread.isRunning() for thread in running):
                QMessageBox.warning(self, "任务仍在收尾", "尚有后台任务未安全停止，应用暂不退出，请稍后重试。")
                return False
            # 没有线程但 UI 终态仍未交付，也不能凭空假定更新已取消。
            if update_in_flight and not running and self._update_download_worker is not None and not self._pending_update:
                self.toast.show_message("更新任务正在收尾，请稍后再关闭", "warn")
                return False
            self._prune_jobs()
        if self._pending_update:
            choice = self._confirm_pending_update_close()
            if choice == "cancel":
                return False
            if choice == "install":
                self._install_update_on_close = True
                return True
            if not self._persist_pending_update():
                QMessageBox.warning(self, "未能保留更新", "无法保存待安装更新，应用未退出，请检查数据目录权限后重试。")
                return False
        return True

    def closeEvent(self, event) -> None:  # type: ignore[override]
        if self._close_decision_active:
            event.ignore()
            return
        interrupted = [
            task.task_id
            for task in self._download_queue.active_tasks()
            if task.status != STATUS_CANCELLING
        ]
        self._close_decision_active = True
        may_close = False
        try:
            if self._may_leave_settings("home") and self._prepare_close():
                # 先完成可能失败的保存，再交接 helper，避免保存失败后仍暗中安装。
                try:
                    self._sync_workspace()
                    if self.settings.get("restore_last_draft"):
                        if self._persist_draft() is False:
                            raise OSError("草稿未能安全保存，请保留当前窗口后重试。")
                    self._save_window_state()
                except (OSError, ValueError) as exc:
                    QMessageBox.warning(self, "暂未退出", f"保存设置失败，应用未退出，也未启动更新安装。\n{exc}")
                else:
                    self._collect_completed_upload()
                    # 后续模态框也可能运行回调；最终接受关闭前再看实际线程。
                    if any(thread.isRunning() for thread in self._jobs):
                        QMessageBox.warning(self, "任务仍在收尾", "后台任务尚未停止，应用暂不退出，请稍后重试。")
                    else:
                        may_close = (not self._install_update_on_close
                                     or self._launch_pending_update_install())
        finally:
            self._close_decision_active = False
            if not may_close:
                self._closing = False
                self._resume_after_declined_close()
        if not may_close:
            event.ignore()
            return
        # 所有可取消的询问完成后才停止服务，取消退出不会断开主题/热键/OBS。
        self._closing = True
        try:
            theme_bus().changed.disconnect(self._on_theme_changed)
        except (RuntimeError, TypeError):
            pass
        self.modules.shutdown()
        self._hotkey.stop()
        self._obs_launch_timer.stop()
        self._obs.close()
        # 用户在关闭前已要求取消的任务不能被序列化成 active 后重置为 pending。
        for task in self._download_queue.active_tasks():
            if task.task_id not in interrupted and task.status == STATUS_CANCELLING:
                self._download_queue.mark_cancelled(task.task_id, "下载已取消")
        # 退出时被中断的任务回到等待中：重开工具后由用户点「继续下载」再开始。
        for task_id in interrupted:
            task = self._download_queue.get(task_id)
            if task is not None and task.status in ACTIVE_STATUSES:
                task.status = STATUS_PENDING
        save_timer = getattr(self, "_download_save_timer", None)
        if save_timer is not None:
            save_timer.stop()
        self._save_download_queue()
        self._startup_update_timer.stop()
        super().closeEvent(event)
