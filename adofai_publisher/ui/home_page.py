from __future__ import annotations

from datetime import datetime
from typing import Any

from PySide6.QtCore import Qt, Signal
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
from .theme import metrics
from .widgets import Card


class _HomeHeroBackground(BackgroundWidget):
    """首页欢迎区只显示可选背景图，避免未配置图片时形成额外色块。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, scope="home")
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, False)

    def paintEvent(self, event: Any) -> None:
        if self._image.isNull() or not self._strength:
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
    resumeDraftRequested = Signal()
    newDraftRequested = Signal()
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
    obsLaunchRequested = Signal()
    obsSettingsRequested = Signal()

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
        hero_backdrop.setContentsMargins(20, 20, 20, 20)
        self.hero_surface = QFrame()
        self.hero_surface.setObjectName("Card")
        hero_backdrop.addWidget(self.hero_surface)
        hero = QVBoxLayout(self.hero_surface)
        hero.setContentsMargins(18, 16, 18, 16)
        hero_text = QVBoxLayout()
        hero_text.setSpacing(3)
        greeting = QLabel(_greeting())
        greeting.setObjectName("HomeGreeting")
        subtitle = QLabel("ADOFAI GO · 找谱、整理、投稿，一个地方搞定。")
        subtitle.setObjectName("HomeSubtitle")
        subtitle.setWordWrap(True)
        greeting.setWordWrap(True)
        hero_text.addWidget(greeting)
        hero_text.addWidget(subtitle)
        hero.addLayout(hero_text)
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
        self.pending_chip = QLabel("待投稿 0 张")
        self.pending_chip.setObjectName("ChipWarn")
        hero_actions.addWidget(self.pending_chip)
        layout.addWidget(self.hero)
        self.set_has_draft(False)

        self.guide_card = Card(
            "快速上手ADOFAI GO基础功能",
            "先走最短流程：录制 → 工作台 → 文案与发布。其他功能以后再用也不迟。",
        )
        guide_steps = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._guide_steps = guide_steps
        guide_steps.setSpacing(8)
        guide_steps.addWidget(
            self._guide_step(
                "01",
                "录制",
                "直接用 OBS 手动录；也可以让工具启动 OBS，并在设置里配置联动。",
            ),
            1,
        )
        guide_steps.addWidget(
            self._guide_step(
                "02",
                "工作台",
                "先在「01 工作台」顶部选择双投或仅 B 站，再拖视频、绑定谱面、填判定。",
            ),
            1,
        )
        guide_steps.addWidget(
            self._guide_step(
                "03",
                "文案与发布",
                "在「01 工作台」第三阶段填写文案并直接发布，也可先去「02 文案预览」核对。",
            ),
            1,
        )
        self.guide_card.body.addLayout(guide_steps)

        guide_note = QLabel(
            "第一次发布前，先在「06 设置」登录 B 站和 TUF。"
            "只想手动录制？不配置 OBS 也能正常用工作台。"
        )
        guide_note.setObjectName("CardHint")
        guide_note.setWordWrap(True)
        self.guide_card.body.addWidget(guide_note)

        guide_actions = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._guide_actions = guide_actions
        guide_actions.setSpacing(8)
        self.guide_workspace_button = QPushButton("去工作台")
        self.guide_workspace_button.setObjectName("PrimaryButton")
        self.guide_workspace_button.clicked.connect(
            lambda: self.guideWorkspaceRequested.emit()
        )
        self.guide_launch_button = QPushButton("打开 ADOFAI")
        self.guide_launch_button.setToolTip(
            "使用模组页保存的游戏目录启动游戏"
        )
        self.guide_launch_button.clicked.connect(
            lambda: self.launchGameRequested.emit()
        )
        self.guide_obs_launch_button = QPushButton("启动 OBS")
        self.guide_obs_launch_button.setToolTip(
            "OBS 未运行时会启动它，随后在设置页自动测试连接"
        )
        self.guide_obs_launch_button.clicked.connect(
            lambda: self.obsLaunchRequested.emit()
        )
        self.guide_obs_settings_button = QPushButton("OBS 设置")
        self.guide_obs_settings_button.setObjectName("GhostButton")
        self.guide_obs_settings_button.clicked.connect(
            lambda: self.obsSettingsRequested.emit()
        )
        guide_actions.addWidget(self.guide_workspace_button)
        guide_actions.addWidget(self.guide_launch_button)
        guide_actions.addWidget(self.guide_obs_launch_button)
        guide_actions.addWidget(self.guide_obs_settings_button)
        guide_actions.addStretch(1)
        self.guide_card.body.addLayout(guide_actions)
        self.guide_toggle = QPushButton("展开完整上手指南")
        self.guide_toggle.setObjectName("GhostButton")
        self.guide_toggle.setCheckable(True)
        self.guide_toggle.toggled.connect(self._toggle_guide)
        self.guide_card.hide()

        stats = QGridLayout()
        self._stats_layout = stats
        self._stat_frames: list[QFrame] = []
        stats.setSpacing(10)
        self.stat_values: dict[str, QLabel] = {}
        self.stat_hints: dict[str, QLabel] = {}
        for key, title, hint in (
            ("local", "本地谱面", "导入与下载"),
            ("pending", "待投稿", "已匹配 TUF、未投稿"),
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
        layout.addLayout(stats)

        tools = Card("快捷工具", "投稿、谱面与游戏的常用入口。")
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
            "使用模组页保存的游戏目录启动游戏",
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
        for index, (title, indexes) in enumerate((
            ("投稿", (0,)), ("谱面", (2, 3)), ("游戏", (7, 6)),
        )):
            group = QWidget()
            group_layout = QVBoxLayout(group)
            group_layout.setContentsMargins(0, 0, 0, 0)
            label = QLabel(title)
            label.setObjectName("Muted")
            group_layout.addWidget(label)
            for button_index in indexes:
                group_layout.addWidget(buttons[button_index])
            group_layout.addStretch(1)
            self._tool_groups.append(group)
            tool_grid.addWidget(group, 0, index)
        for col in range(3):
            tool_grid.setColumnStretch(col, 1)
        tools.body.addLayout(tool_grid)
        self.more_tools_button = QPushButton("更多工具")
        self.more_tools_button.setObjectName("GhostButton")
        more_tools = QMenu(self.more_tools_button)
        for index in (1, 4, 5, 8):
            button = buttons[index]
            button.hide()
            button.setParent(self)
            more_tools.addAction(button.text(), button.click)
        self.more_tools_button.setMenu(more_tools)
        tools.body.addWidget(self.more_tools_button, 0, Qt.AlignmentFlag.AlignLeft)

        recent = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._recent_layout = recent
        recent.setSpacing(12)

        records_card = Card("最近投稿", "按 Enter 或双击载入到工作台。")
        self.recent_records = QListWidget()
        self.recent_records.setObjectName("HomeList")
        self.recent_records.setMinimumHeight(210)
        self.recent_records.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.recent_records.setWordWrap(True)
        self.recent_records.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.recent_records.itemActivated.connect(self._open_record)
        records_card.body.addWidget(self.recent_records, 1)
        recent.addWidget(records_card, 1)

        charts_card = Card("最近谱面", "按 Enter 或双击查看详情。")
        self.recent_charts = QListWidget()
        self.recent_charts.setObjectName("HomeList")
        self.recent_charts.setMinimumHeight(210)
        self.recent_charts.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.recent_charts.setWordWrap(True)
        self.recent_charts.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.recent_charts.itemActivated.connect(self._open_chart)
        charts_card.body.addWidget(self.recent_charts, 1)
        recent.addWidget(charts_card, 1)

        layout.addLayout(recent)
        layout.addWidget(tools)
        layout.addWidget(self.guide_toggle, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.guide_card)
        layout.addStretch(1)

    def set_has_draft(self, has_draft: bool) -> None:
        self.resume_draft_button.setEnabled(bool(has_draft))
        self.resume_draft_button.setToolTip(
            "回到工作台继续当前草稿" if has_draft else "当前没有未完成的投稿，点击新建投稿开始"
        )
        self.new_draft_button.setObjectName("" if has_draft else "PrimaryButton")
        self.new_draft_button.style().unpolish(self.new_draft_button)
        self.new_draft_button.style().polish(self.new_draft_button)

    def set_appearance(self, settings: Any) -> None:
        self.hero.set_appearance(settings)

    def _toggle_guide(self, expanded: bool) -> None:
        self.guide_card.setVisible(expanded)
        self.guide_toggle.setText("收起完整上手指南" if expanded else "展开完整上手指南")

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        direction = (QBoxLayout.Direction.TopToBottom if self.width() < 900
                     else QBoxLayout.Direction.LeftToRight)
        self._recent_layout.setDirection(direction)
        self._guide_steps.setDirection(direction)
        self._guide_actions.setDirection(direction)
        self._hero_actions.setDirection(direction)
        columns = 2 if self.width() < 900 else 4
        for frame in self._stat_frames:
            self._stats_layout.removeWidget(frame)
        for index, frame in enumerate(self._stat_frames):
            self._stats_layout.addWidget(frame, index // columns, index % columns)
        for column in range(4):
            self._stats_layout.setColumnStretch(column, 1 if column < columns else 0)
        tool_columns = 1 if self.width() < 900 else 3
        for group in self._tool_groups:
            self._tool_grid.removeWidget(group)
        for index, group in enumerate(self._tool_groups):
            self._tool_grid.addWidget(group, index // tool_columns, index % tool_columns)
        for column in range(3):
            self._tool_grid.setColumnStretch(column, 1 if column < tool_columns else 0)

    def _tool_button(self, text: str, tip: str) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName("ToolTile")
        button.setToolTip(tip)
        button.setMinimumHeight(46)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        return button

    @staticmethod
    def _guide_step(number: str, title: str, text: str) -> QFrame:
        frame = QFrame()
        frame.setObjectName("GuideStep")
        box = QVBoxLayout(frame)
        box.setContentsMargins(14, 12, 14, 12)
        box.setSpacing(3)
        number_label = QLabel(number)
        number_label.setObjectName("GuideStepNumber")
        title_label = QLabel(title)
        title_label.setObjectName("GuideStepTitle")
        text_label = QLabel(text)
        text_label.setObjectName("GuideStepText")
        text_label.setWordWrap(True)
        box.addWidget(number_label)
        box.addWidget(title_label)
        box.addWidget(text_label)
        return frame

    def set_obs_busy(self, busy: bool) -> None:
        self.guide_obs_launch_button.setEnabled(not busy)

    def set_data(
        self,
        *,
        local_count: int,
        matched_count: int,
        pending_count: int,
        submitted_count: int,
        collection_count: int,
        recent_records: list[dict[str, Any]],
        recent_charts: list[ChartItem],
    ) -> None:
        self.stat_values["local"].setText(str(local_count))
        self.stat_hints["local"].setText(f"已匹配 {matched_count}")
        self.stat_values["pending"].setText(str(pending_count))
        self.stat_values["submitted"].setText(str(submitted_count))
        self.stat_values["collections"].setText(str(collection_count))
        self.pending_chip.setText(f"待投稿 {pending_count} 张")
        self.queue_tool.setText(
            f"待投稿队列 · {pending_count}" if pending_count else "待投稿队列"
        )

        self.recent_records.clear()
        if recent_records:
            for record in recent_records[:5]:
                title = str(record.get("title") or record.get("song") or "未命名投稿")
                created = str(record.get("created_at") or "")[:16].replace("T", " ")
                bvid = str(record.get("bvid") or "")
                text = f"{created}  ·  {title}" + (f"  ·  {bvid}" if bvid else "")
                item = QListWidgetItem(text)
                item.setData(Qt.ItemDataRole.UserRole, record)
                item.setToolTip(title)
                self.recent_records.addItem(item)
        else:
            self._empty_item(self.recent_records, "还没有投稿记录")

        self.recent_charts.clear()
        if recent_charts:
            for chart in recent_charts[:5]:
                level = chart.level
                badge = level.difficulty or "未评级"
                tuf = f"#{level.tuf_id}" if level.tuf_id else "未匹配"
                collection = str((chart.entry or {}).get("collection") or "")
                text = f"{level.song or '(未命名谱面)'}  ·  {badge}  ·  {tuf}"
                if collection:
                    text += f"  ·  {collection}"
                item = QListWidgetItem(text)
                item.setData(Qt.ItemDataRole.UserRole, chart)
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
