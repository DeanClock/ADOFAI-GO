from __future__ import annotations

from collections.abc import Iterable, Set
from datetime import datetime
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QFrame,
    QBoxLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .chart_library import ChartItem
from .appearance import BackgroundWidget
from ..continuation import ContinuationItem
from ..download_tasks import ACTIVE_STATUSES, STATUS_CANCELLING, STATUS_PENDING
from ..modules import ACTIONS, DEFAULT_ACTIONS, HOME_SECTIONS, MAX_ACTIONS, MODULES
from .theme import metrics, text_scale, theme_bus, tokens
from .orbit_art import install_feedback
from .widgets import Card
from .wrapped_label import WrappedLabel
from .home_guide import HomeGuide
from .home_observatory import ObservatoryArt, LibraryOrbit, HomeEntryDelegate


class _HomeHeroBackground(BackgroundWidget):
    """首页欢迎区只显示可选背景图，避免未配置图片时形成额外色块。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, scope="home")
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, False)

    def paintEvent(self, event: Any) -> None:
        if (self._image.isNull() or not self._strength) and self._appearance["background_motion"] == "off":
            return
        super().paintEvent(event)


def _greeting() -> str:
    hour = datetime.now().hour
    if 5 <= hour < 12:
        return "早上好，欢迎回来"
    if 12 <= hour < 18:
        return "下午好，欢迎回来"
    return "晚上好，欢迎回来"


class HomePage(QWidget):
    actionRequested = Signal(str)
    resumeDraftRequested = Signal()
    newDraftRequested = Signal()
    continuationRequested = Signal(object)
    continuationCancelRequested = Signal(object)
    continuationRemoveRequested = Signal(object)
    continuationRestoreRequested = Signal()
    queueRequested = Signal()
    analyzeRequested = Signal()
    browseTufRequested = Signal()
    importRequested = Signal()
    batchBindRequested = Signal()
    organizeRequested = Signal()
    ummRequested = Signal()
    launchGameRequested = Signal()
    openDirRequested = Signal()
    chartRequested = Signal(object)
    recordRequested = Signal(object)
    guideWorkspaceRequested = Signal()
    guidePageRequested = Signal(str)
    obsLaunchRequested = Signal()
    obsSettingsRequested = Signal()
    personalRequested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        m = metrics()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(m.page_pad_x, 8, m.page_pad_x, 18)
        outer.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        scroll.setWidget(inner)
        outer.addWidget(scroll, 1)

        layout = QVBoxLayout(inner)
        # 左右必须对称：旧实现的右侧多留 10px，滚动时内容整体偏左。
        layout.setContentsMargins(2, 4, 2, 12)
        layout.setSpacing(14)

        self.hero = _HomeHeroBackground()
        hero_backdrop = QVBoxLayout(self.hero)
        hero_backdrop.setContentsMargins(0, 20, 0, 20)
        self.hero_surface = QFrame()
        self.hero_surface.setObjectName("Card")
        hero_backdrop.addWidget(self.hero_surface)
        hero_grid = QGridLayout(self.hero_surface)
        self._hero_grid = hero_grid
        hero_grid.setContentsMargins(22, 20, 22, 20)
        hero_grid.setHorizontalSpacing(26)
        hero_grid.setVerticalSpacing(18)
        hero_content = QWidget()
        self._hero_content = hero_content
        hero = QVBoxLayout(hero_content)
        hero.setContentsMargins(0, 0, 0, 0)
        hero.setSpacing(14)
        hero_grid.addWidget(hero_content, 0, 0)
        self.observatory = ObservatoryArt()
        hero_grid.addWidget(self.observatory, 0, 1)
        hero_grid.setColumnStretch(0, 3)
        hero_grid.setColumnStretch(1, 2)
        hero_text = QVBoxLayout()
        hero_text.setSpacing(6)
        eyebrow = QLabel("S T E L L A R   /   星轨观测台")
        eyebrow.setWordWrap(True)
        eyebrow.setObjectName("CardHint")
        hero_text.addWidget(eyebrow)
        header = QHBoxLayout()
        self._shortcut_title = QLabel("常用操作")
        self._shortcut_title.setObjectName("CardTitle")
        header.addWidget(self._shortcut_title, 1)
        self.guide_toggle = QPushButton("上手指引")
        self.guide_toggle.setObjectName("GhostButton")
        self.guide_toggle.setCheckable(True)
        self.guide_toggle.toggled.connect(self._toggle_guide)
        header.addWidget(self.guide_toggle)
        self.controls_button = QPushButton("控制中心")
        self.controls_button.setObjectName("GhostButton")
        header.addWidget(self.controls_button)
        self.modules_button = QPushButton("功能与个性化")
        self.modules_button.setObjectName("GhostButton")
        self.modules_button.clicked.connect(lambda: self.actionRequested.emit("modules"))
        header.addWidget(self.modules_button)
        layout.addLayout(header)
        self.guide_card = HomeGuide()
        self.guide_card.actionRequested.connect(self.guidePageRequested.emit)
        self.guide_workspace_button = self.guide_card.guide_workspace_button
        self.guide_launch_button = self.guide_card.guide_launch_button
        self.guide_obs_launch_button = self.guide_card.guide_obs_launch_button
        self.guide_obs_settings_button = self.guide_card.guide_obs_settings_button
        self.guide_workspace_button.clicked.connect(self.guideWorkspaceRequested.emit)
        self.guide_launch_button.clicked.connect(self.launchGameRequested.emit)
        self.guide_obs_launch_button.clicked.connect(self.obsLaunchRequested.emit)
        self.guide_obs_settings_button.clicked.connect(self.obsSettingsRequested.emit)
        self.guide_card.hide()
        layout.addWidget(self.guide_card)
        greeting = QLabel(_greeting())
        greeting.setObjectName("HomeGreeting")
        subtitle = self.subtitle = QLabel()
        subtitle.setObjectName("HomeSubtitle")
        subtitle.setWordWrap(True)
        greeting.setWordWrap(True)
        hero_text.addWidget(greeting)
        hero_text.addWidget(subtitle)
        hero.addLayout(hero_text)
        self._action_grid = QGridLayout()
        self._action_grid.setSpacing(8)
        layout.addLayout(self._action_grid)
        self._action_buttons = {}
        for key, title in ACTIONS.items():
            button = self._tool_button(title, title)
            button.setParent(inner)
            button.hide()
            button.clicked.connect(lambda checked=False, action=key: self.actionRequested.emit(action))
            self._action_buttons[key] = button
        library = QHBoxLayout()
        library.setSpacing(16)
        self.library_orbit = LibraryOrbit()
        self.library_orbit.hourChanged.connect(lambda: greeting.setText(_greeting()))
        library.addWidget(self.library_orbit)
        library_details = QVBoxLayout()
        library_details.setSpacing(5)
        self.library_heading = WrappedLabel("本地谱面")
        self.library_heading.setObjectName("CardTitle")
        self.library_summary = WrappedLabel("还没有本地谱面，先导入喜欢的作品。")
        self.library_summary.setObjectName("CardHint")
        self.submission_summary = WrappedLabel("")
        self.submission_summary.setObjectName("Muted")
        library_details.addWidget(self.library_heading)
        library_details.addWidget(self.library_summary)
        self.starred_button = QPushButton("我的星标")
        self.starred_button.setToolTip("查看我的星标谱面")
        self.recent_opened_button = QPushButton("最近打开")
        self.recent_opened_button.setToolTip("查看最近打开过的谱面")
        personal_actions = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._personal_actions = personal_actions
        personal_actions.setSpacing(8)
        for key, button in (
            ("starred", self.starred_button), ("recent", self.recent_opened_button),
        ):
            button.setObjectName("GhostButton")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(
                lambda checked=False, value=key: self.personalRequested.emit(value)
            )
            personal_actions.addWidget(button)
        personal_actions.addStretch(1)
        library_details.addLayout(personal_actions)
        library_details.addWidget(self.submission_summary)
        library.addLayout(library_details, 1)
        hero.addLayout(library)
        hero_actions = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._hero_actions = hero_actions
        self.resume_draft_button = QPushButton("继续当前投稿")
        self.resume_draft_button.setObjectName("PrimaryButton")
        self.resume_draft_button.clicked.connect(self.resumeDraftRequested.emit)
        self.new_draft_button = QPushButton("新建投稿")
        self.new_draft_button.clicked.connect(self.newDraftRequested.emit)
        hero_actions.addWidget(self.resume_draft_button)
        hero_actions.addWidget(self.new_draft_button)
        hero_actions.addStretch(1)
        hero.addLayout(hero_actions)
        self._dashboard = QVBoxLayout()
        self._dashboard.setSpacing(14)
        layout.addLayout(self._dashboard)
        self.set_has_draft(False)

        stats = QGridLayout()
        self._stats_layout = stats
        self._stat_frames: list[QFrame] = []
        stats.setSpacing(10)
        self.stat_values: dict[str, QLabel] = {}
        self.stat_hints: dict[str, QLabel] = {}
        for key, title, hint in (
            ("local", "本地谱面", "导入与下载"),
            ("matched", "已匹配", "已匹配的独立 TUF 编号"),
            ("submitted", "已投稿", "有投稿记录"),
            ("collections", "合集", "本地分类"),
        ):
            frame = QFrame()
            frame.setObjectName("StatCard")
            frame.setMinimumHeight(54)
            frame.setSizePolicy(
                QSizePolicy.Policy.Expanding,
                QSizePolicy.Policy.Fixed,
            )
            box = QHBoxLayout(frame)
            box.setContentsMargins(14, 10, 14, 10)
            box.setSpacing(6)
            value = QLabel("0")
            value.setObjectName("StatValue")
            label = QLabel(title)
            label.setObjectName("StatLabel")
            hint_label = QLabel(hint)
            hint_label.setObjectName("StatHint")
            box.addWidget(label)
            box.addStretch(1)
            box.addWidget(value)
            hint_label.hide()
            frame.setToolTip(hint)
            self.stat_values[key] = value
            self.stat_hints[key] = hint_label
            self._stat_frames.append(frame)
            stats.addWidget(frame, 0, len(self._stat_frames) - 1)

        self.continuation_card = Card(
            "待续办",
            "选中后打开或移除；Enter / 双击打开。移除保留草稿、历史和谱面文件。",
        )
        self.continuation_list = QListWidget()
        self.continuation_list.setObjectName("HomeList")
        self.continuation_list.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.continuation_list.setVerticalScrollMode(
            QListWidget.ScrollMode.ScrollPerPixel
        )
        self.continuation_list.setWordWrap(True)
        self.continuation_list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.continuation_list.setItemDelegate(
            HomeEntryDelegate(self.continuation_list)
        )
        self.continuation_list.itemActivated.connect(self._continue_selected_item)
        self.continuation_list.currentItemChanged.connect(self._update_continuation_actions)
        self.continuation_empty = QLabel("当前没有待续办任务。")
        self.continuation_empty.setObjectName("Muted")
        self.continuation_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.continuation_card.body.addWidget(self.continuation_list)
        self.continuation_card.body.addWidget(self.continuation_empty)
        self._continuation_actions = QGridLayout()
        self.continuation_open_button = QPushButton("打开")
        self.continuation_cancel_button = QPushButton("取消下载")
        self.continuation_remove_button = QPushButton("从待续办移除")
        self.continuation_restore_button = QPushButton("恢复已移除项")
        self._continuation_buttons = [
            self.continuation_open_button, self.continuation_cancel_button,
            self.continuation_remove_button, self.continuation_restore_button,
        ]
        self.continuation_open_button.clicked.connect(self._open_selected_continuation)
        self.continuation_cancel_button.clicked.connect(
            lambda: self._emit_continuation_action(self.continuationCancelRequested))
        self.continuation_remove_button.clicked.connect(self._remove_selected_continuation)
        self.continuation_restore_button.clicked.connect(self.continuationRestoreRequested.emit)
        self.continuation_restore_button.setEnabled(False)
        self.continuation_card.body.addLayout(self._continuation_actions)
        self.continuation_action_hint = WrappedLabel("先选择一项待续办任务。")
        self.continuation_action_hint.setObjectName("Muted")
        self.continuation_card.body.addWidget(self.continuation_action_hint)
        self._continuation_delete_shortcut = QShortcut(QKeySequence("Delete"), self.continuation_list)
        self._continuation_delete_shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
        self._continuation_delete_shortcut.activated.connect(self._remove_selected_continuation)
        self.set_continuation_items([])

        tools = self.tools_card = Card("快捷工具")
        self._group_rows = []
        tool_grid = QGridLayout()
        self._tool_grid = tool_grid
        self._tool_groups: list[QWidget] = []
        tool_grid.setHorizontalSpacing(8)
        tool_grid.setVerticalSpacing(8)
        self.queue_tool = self._tool_button("待投稿队列", "查看已匹配但还没投稿的谱面")
        self.queue_tool.clicked.connect(lambda: self.queueRequested.emit())
        self.analyze_tool = self._tool_button(
            "谱面分析",
            "读取 .adofai / .ard / .zip / .adozip 的 BPM、物量和变速",
        )
        self.analyze_tool.clicked.connect(lambda: self.analyzeRequested.emit())
        self.launch_tool = self._tool_button(
            "启动 ADOFAI",
            "使用已保存的游戏目录启动游戏",
        )
        self.launch_tool.clicked.connect(lambda: self.launchGameRequested.emit())
        buttons = [
            self.queue_tool,
            self.analyze_tool,
            self._tool_button("在线找谱", "打开 TUF 在线浏览"),
            self._tool_button("导入本地目录", "扫描谱面文件与压缩包"),
            self._tool_button("批量绑定", "自动匹配 TUF 编号"),
            self._tool_button("磁盘整理", "按分类 / 难度 / 合集整理"),
            self._tool_button("模组管理", "安装 UMM 与 ADOFAI 相关 mod"),
            self.launch_tool,
            self._tool_button("打开谱面目录", "在资源管理器中打开"),
        ]
        buttons[2].clicked.connect(lambda: self.browseTufRequested.emit())
        buttons[3].clicked.connect(lambda: self.importRequested.emit())
        buttons[4].clicked.connect(lambda: self.batchBindRequested.emit())
        buttons[5].clicked.connect(lambda: self.organizeRequested.emit())
        buttons[6].clicked.connect(lambda: self.ummRequested.emit())
        buttons[8].clicked.connect(lambda: self.openDirRequested.emit())
        self._online_tool = buttons[2]
        self._import_tool = buttons[3]
        self._mods_tool = buttons[6]
        for index, (title, indexes) in enumerate((
            ("投稿", (0,)), ("谱面", (2, 3)), ("游戏", (7, 6)),
        )):
            group = QWidget()
            group_layout = QVBoxLayout(group)
            group_layout.setContentsMargins(0, 0, 0, 0)
            label = QLabel(title)
            label.setObjectName("Muted")
            group_layout.addWidget(label)
            row = QBoxLayout(QBoxLayout.Direction.LeftToRight)
            row.setSpacing(8)
            for button_index in indexes:
                row.addWidget(buttons[button_index], 1)
            group_layout.addLayout(row)
            self._group_rows.append(row)
            self._tool_groups.append(group)
            tool_grid.addWidget(group, 0, index)
        tools.body.addLayout(tool_grid)
        self.more_tools_button = QPushButton("更多工具")
        self.more_tools_button.setObjectName("GhostButton")
        more_tools = QMenu(self.more_tools_button)
        self._more_actions = []
        for index, required in (
            (1, {"online"}), (4, {"local", "online"}), (5, {"local"}), (8, {"local"}),
        ):
            button = buttons[index]
            button.hide()
            button.setParent(self)
            action = more_tools.addAction(button.text(), button.click)
            self._more_actions.append((action, required))
        self.more_tools_button.setMenu(more_tools)
        tools.body.addWidget(self.more_tools_button, 0, Qt.AlignmentFlag.AlignLeft)
        tools.body.addStretch(1)

        records_card = Card("投稿足迹", "最近投稿 · 按 Enter 或双击载入到工作台。")
        self.records_card = records_card
        self.recent_records = QListWidget()
        self.recent_records.setObjectName("HomeList")
        self.recent_records.setMinimumHeight(210)
        self.recent_records.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.recent_records.setWordWrap(True)
        self.recent_records.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.recent_records.setItemDelegate(HomeEntryDelegate(self.recent_records))
        self.recent_records.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.recent_records.itemActivated.connect(self._open_record)
        records_card.body.addWidget(self.recent_records, 1)

        charts_card = Card("最近入库", "最近谱面 · 按 Enter 或双击查看详情。")
        self.charts_card = charts_card
        self.recent_charts = QListWidget()
        self.recent_charts.setObjectName("HomeList")
        self.recent_charts.setMinimumHeight(210)
        self.recent_charts.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.recent_charts.setWordWrap(True)
        self.recent_charts.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.recent_charts.setItemDelegate(HomeEntryDelegate(self.recent_charts))
        self.recent_charts.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.recent_charts.itemActivated.connect(self._open_chart)
        charts_card.body.addWidget(self.recent_charts, 1)
        self._cards = {
            "tasks": self.continuation_card, "tools": tools,
            "records": records_card, "charts": charts_card,
        }
        self._card_rows = [QBoxLayout(QBoxLayout.Direction.LeftToRight) for _ in self._cards]
        for row in self._card_rows:
            row.setSpacing(12)
        layout.addStretch(1)
        theme_bus().changed.connect(self._reflow_layouts)
        theme_bus().changed.connect(self._refresh_feedback)
        self._refresh_feedback()
        self.set_modules(MODULES.keys(), DEFAULT_ACTIONS)

    def _refresh_feedback(self, *_args) -> None:
        color = tokens().selection
        for button in self.findChildren(QPushButton, "ToolTile"):
            install_feedback(button, color)
        for button in (self.starred_button, self.recent_opened_button):
            install_feedback(button, color)

    def set_modules(self, enabled: Set[str], actions: Iterable[str], *,
                    home_order=tuple(HOME_SECTIONS), hidden_sections=()) -> None:
        """快捷操作和待续办数据均由主窗口按当前配置筛选。"""
        local = "local" in enabled
        online = "online" in enabled
        mods = "mods" in enabled
        create = "create" in enabled
        publish = create and "publish" in enabled
        queue = local and publish
        names = [name for key, name in MODULES.items() if key in enabled]
        self.subtitle.setText("ADOFAI GO · " + "、".join(names) if names else
                              "可在「功能与个性化」中选择要使用的功能。")
        keys = list(dict.fromkeys(key for key in actions if key in ACTIONS))[:MAX_ACTIONS]
        if not names and "tasks" not in keys:
            keys.append("tasks")
        self._shortcuts = [self._action_buttons[key] for key in keys]
        previous = self.modules_button
        for button in self._shortcuts:
            QWidget.setTabOrder(previous, button)
            previous = button
        for widget in (self.library_heading, self.library_summary):
            widget.setVisible(local)
        for button in (self.starred_button, self.recent_opened_button):
            button.setVisible(local)
            button.setEnabled(local)
        self.submission_summary.setVisible(queue)
        self.resume_draft_button.setVisible(create)
        self.new_draft_button.setVisible(create)
        self.resume_draft_button.setText("继续当前投稿" if publish else "继续当前草稿")
        self.new_draft_button.setText("新建投稿" if publish else "新建草稿")
        self.guide_card.set_modules(enabled)
        has_guide = local or online or create or mods
        self.guide_toggle.setVisible(has_guide)
        if not has_guide:
            self.guide_toggle.setChecked(False)
        self._shortcut_title.setText("常用操作" if keys else "我的首页")
        self._visible_stats = [
            self.stat_values[key].parentWidget()
            for key, visible in (("local", local), ("matched", local),
                                 ("submitted", publish), ("collections", local))
            if visible
        ]
        self.queue_tool.setVisible(queue)
        self._online_tool.setVisible(online)
        self._import_tool.setVisible(local)
        self.launch_tool.setVisible(local)
        self._mods_tool.setVisible(mods)
        self._visible_groups = [group for group, visible in
                                zip(self._tool_groups, (queue, local or online, local or mods))
                                if visible]
        for action, required in self._more_actions:
            action.setVisible(required <= enabled)
        self.more_tools_button.setVisible(local or online)
        available = {
            "hero": True, "stats": bool(self._visible_stats),
            "tasks": create or online or not enabled, "tools": bool(self._visible_groups),
            "records": publish, "charts": local,
        }
        self._arrange_sections([key for key in home_order
                                if available[key] and key not in hidden_sections])
        self._reflow_layouts()

    def _arrange_sections(self, keys: list[str]) -> None:
        # 只重排原控件，保留选中项、连接和滚动位置。
        while self._dashboard.count():
            self._dashboard.takeAt(0)
        for row in self._card_rows:
            while row.count():
                row.takeAt(0)
        self.hero.setVisible("hero" in keys)
        if "stats" not in keys:
            self._visible_stats = []
        for key, card in self._cards.items():
            card.setVisible(key in keys)

        rows = iter(self._card_rows)
        row = None
        for key in keys:
            if key == "hero":
                self._dashboard.addWidget(self.hero)
                row = None
            elif key == "stats":
                self._dashboard.addLayout(self._stats_layout)
                row = None
            else:
                if row is None or row.count() == 2:
                    row = next(rows)
                    self._dashboard.addLayout(row)
                row.addWidget(self._cards[key], 1)

    def set_has_draft(self, has_draft: bool) -> None:
        self.resume_draft_button.setEnabled(bool(has_draft))
        self.resume_draft_button.setToolTip(
            "回到工作台继续当前草稿" if has_draft else "当前没有未完成的草稿"
        )
        self.new_draft_button.setObjectName("" if has_draft else "PrimaryButton")
        self.new_draft_button.style().unpolish(self.new_draft_button)
        self.new_draft_button.style().polish(self.new_draft_button)

    def set_appearance(self, settings: Any) -> None:
        self.hero.set_appearance(settings)
        self.observatory.set_appearance(settings)

    def _toggle_guide(self, expanded: bool) -> None:
        self.guide_card.setVisible(expanded)
        self.guide_toggle.setText("收起指引" if expanded else "上手指引")

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        self._reflow_layouts()

    @staticmethod
    def _pack_grid(grid: QGridLayout, items: list[QWidget], limit: int, *,
                   fill_last: bool = False) -> None:
        while grid.count():
            widget = grid.takeAt(0).widget()
            if widget not in items:
                widget.hide()
        columns = min(limit, len(items))
        for column in range(max(grid.columnCount(), columns)):
            grid.setColumnStretch(column, int(column < columns))
        for index, widget in enumerate(items):
            column = index % columns
            span = columns - column if fill_last and index == len(items) - 1 else 1
            grid.addWidget(widget, index // columns, column, 1, span)
            widget.show()

    def _reflow_layouts(self) -> None:
        compact = self.width() < 900 * text_scale() / 100
        direction = (QBoxLayout.Direction.TopToBottom if compact
                     else QBoxLayout.Direction.LeftToRight)
        for row in self._card_rows:
            row.setDirection(direction)
        narrow = self.width() < 530 * text_scale() / 100
        self._hero_actions.setDirection(direction)
        for row in self._group_rows:
            row.setDirection(QBoxLayout.Direction.TopToBottom if narrow
                             else QBoxLayout.Direction.LeftToRight)
        self._personal_actions.setDirection(
            QBoxLayout.Direction.TopToBottom if narrow
            else QBoxLayout.Direction.LeftToRight
        )
        self._pack_grid(self._continuation_actions, self._continuation_buttons, 1 if narrow else 2)
        self._hero_grid.removeWidget(self.observatory)
        if compact:
            self._hero_grid.addWidget(self.observatory, 1, 0)
        else:
            self._hero_grid.addWidget(self.observatory, 0, 1)
        self._hero_grid.setColumnStretch(0, 1 if compact else 3)
        self._hero_grid.setColumnStretch(1, 0 if compact else 2)
        columns = 1 if narrow else (2 if compact else 4)
        shortcuts = 3 if columns == 4 and len(self._shortcuts) > 4 else columns
        self._pack_grid(self._action_grid, self._shortcuts, shortcuts)
        self._pack_grid(self._stats_layout, self._visible_stats, columns, fill_last=True)
        self._pack_grid(self._tool_grid, self._visible_groups, 1)
        for view in (self.recent_records, self.recent_charts):
            view.setFixedHeight(round(210 * text_scale() / 100))
            view.doItemsLayout()
        self.continuation_list.setFixedHeight(round(176 * text_scale() / 100))
        self.continuation_empty.setFixedHeight(round(176 * text_scale() / 100))

    def set_continuation_items(
        self, items: list[ContinuationItem] | tuple[ContinuationItem, ...]
    ) -> None:
        selected = self._selected_continuation()
        self.continuation_list.clear()
        for index, entry in enumerate(items, start=1):
            title = str(entry.title or "待续办任务")
            detail = "  ·  ".join(
                part for part in (str(entry.status or ""), str(entry.detail or ""))
                if part
            )
            item = QListWidgetItem(f"{title}\n{detail}")
            item.setData(Qt.ItemDataRole.UserRole, entry)
            item.setData(
                Qt.ItemDataRole.UserRole + 1,
                (title, detail, f"{index:02}"),
            )
            item.setToolTip(f"{title}\n{detail}")
            self.continuation_list.addItem(item)
            if selected is not None and selected.key == entry.key:
                self.continuation_list.setCurrentItem(item)
        has_items = bool(items)
        self.continuation_list.setVisible(has_items)
        self.continuation_empty.setVisible(not has_items)
        self._update_continuation_actions()

    def set_continuation_removed_count(self, count: int) -> None:
        self.continuation_restore_button.setEnabled(count > 0)
        self.continuation_restore_button.setText(f"恢复已移除项（{count}）" if count else "恢复已移除项")

    def _selected_continuation(self) -> ContinuationItem | None:
        item = self.continuation_list.currentItem()
        entry = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        return entry if isinstance(entry, ContinuationItem) else None

    def _update_continuation_actions(self, *_args: Any) -> None:
        entry = self._selected_continuation()
        unfinished = bool(entry and entry.kind == "download" and
                          entry.download_status in {*ACTIVE_STATUSES, STATUS_PENDING})
        self.continuation_open_button.setEnabled(entry is not None)
        self.continuation_cancel_button.setEnabled(unfinished and entry.download_status != STATUS_CANCELLING)
        self.continuation_remove_button.setEnabled(entry is not None and not unfinished)
        self.continuation_action_hint.setText(
            "请先取消下载，等任务停止后再移除。" if unfinished else
            "移除仅隐藏待续办项，可随时恢复；不会删除草稿、投稿历史或谱面。" if entry else
            "先选择一项待续办任务。")

    def _emit_continuation_action(self, signal: Any) -> None:
        entry = self._selected_continuation()
        if entry is not None:
            signal.emit(entry)

    def _open_selected_continuation(self) -> None:
        self._emit_continuation_action(self.continuationRequested)

    def _remove_selected_continuation(self) -> None:
        if self.continuation_remove_button.isEnabled():
            self._emit_continuation_action(self.continuationRemoveRequested)

    def _continue_selected_item(self, item: QListWidgetItem) -> None:
        entry = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(entry, ContinuationItem):
            self.continuationRequested.emit(entry)

    def _tool_button(self, text: str, tip: str) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName("ToolTile")
        button.setToolTip(tip)
        button.setMinimumHeight(46)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        return button

    def set_obs_busy(self, busy: bool) -> None:
        self.guide_obs_launch_button.setEnabled(not busy)

    def set_data(
        self,
        *,
        local_count: int,
        matched_count: int,
        submitted_count: int,
        collection_count: int,
        recent_records: list[dict[str, Any]],
        recent_charts: list[ChartItem],
        continuation_items: list[ContinuationItem] | tuple[ContinuationItem, ...] = (),
    ) -> None:
        self.set_continuation_items(continuation_items)
        self.stat_values["local"].setText(str(local_count))
        self.stat_hints["local"].setText(f"已匹配 {matched_count}")
        self.stat_values["matched"].setText(str(matched_count))
        self.stat_values["submitted"].setText(str(submitted_count))
        self.stat_values["collections"].setText(str(collection_count))
        self.library_summary.setText(
            f"{local_count} 张本地谱面 · {matched_count} 个独立编号" if local_count
            else "还没有本地谱面，先导入喜欢的作品。"
        )
        self.submission_summary.setText(
            f"已投稿 {submitted_count} 张 · 合集 {collection_count} 个"
        )

        self.recent_records.clear()
        if recent_records:
            for index, record in enumerate(recent_records):
                title = str(record.get("title") or record.get("song") or "未命名投稿")
                created = str(record.get("created_at") or "")[:16].replace("T", " ")
                bvid = str(record.get("bvid") or "")
                meta = "  ·  ".join(part for part in (created, bvid) if part)
                text = title + (f"\n{meta}" if meta else "")
                item = QListWidgetItem(text)
                item.setData(Qt.ItemDataRole.UserRole, record)
                item.setData(Qt.ItemDataRole.UserRole + 1, (title, meta, f"{index + 1:02}"))
                item.setToolTip(title)
                self.recent_records.addItem(item)
        else:
            self._empty_item(self.recent_records, "还没有投稿记录")

        self.recent_charts.clear()
        if recent_charts:
            for index, chart in enumerate(recent_charts):
                level = chart.level
                badge = level.difficulty or "未评级"
                tuf = f"#{level.tuf_id}" if level.tuf_id else "未匹配"
                collection = str((chart.entry or {}).get("collection") or "")
                title = level.song or "(未命名谱面)"
                meta = f"{badge}  ·  {tuf}"
                if collection:
                    meta += f"  ·  {collection}"
                text = f"{title}\n{meta}"
                item = QListWidgetItem(text)
                item.setData(Qt.ItemDataRole.UserRole, chart)
                item.setData(Qt.ItemDataRole.UserRole + 1, (title, meta, f"{index + 1:02}"))
                item.setToolTip(chart.local_path)
                self.recent_charts.addItem(item)
        else:
            self._empty_item(self.recent_charts, "本地谱面库还是空的")

    @staticmethod
    def _empty_item(view: QListWidget, text: str) -> None:
        item = QListWidgetItem(text)
        item.setFlags(Qt.ItemFlag.NoItemFlags)
        view.addItem(item)

    def _open_record(self, item: QListWidgetItem) -> None:
        record = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(record, dict):
            self.recordRequested.emit(record)

    def _open_chart(self, item: QListWidgetItem) -> None:
        chart = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(chart, ChartItem):
            self.chartRequested.emit(chart)
