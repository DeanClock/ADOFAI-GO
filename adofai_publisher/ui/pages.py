from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import QEvent, QPoint, QRect, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFontMetrics, QGuiApplication, QImage, QPixmap
from PySide6.QtWidgets import (
    QBoxLayout,
    QButtonGroup,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..accuracy import calc_accuracy, format_accuracy
from ..ard_parser import ARDProfile
from ..compliance import TITLE_HARD_LIMIT, TITLE_WARN_LIMIT, check_draft
from ..config import Settings
from ..copy_snippets import (
    SNIPPET_GROUPS,
    default_copy_snippets,
    insert_snippet,
    normalize_copy_snippets,
)
from ..disclaimer import DISCLAIMER_TEXT, DISCLAIMER_TITLE
from ..download_tasks import format_bytes
from ..models import (
    JUDGEMENT_FIELDS,
    Draft,
    LevelInfo,
    judgement_hit_count,
    judgement_sum,
)
from ..preflight import build_preflight, preflight_counts
from ..publish_progress import publish_progress
from ..self_update import pick_exe_asset
from ..tuf_review import (
    REVIEW_CHIP_OBJECTS,
    normalize_review_status,
    review_text,
)
from ..wizard_state import generate_copy, make_tags, validate_copy_template
from .interactions import set_tone
from .theme import active_theme, palette
from .widgets import (
    AccuracyBadge,
    Card,
    ChoiceCombo,
    CoverPicker,
    DropZone,
    FlowLayout,
    IssueList,
    JudgementGrid,
    LevelPickerDialog,
    PreflightList,
    SearchSyntaxDialog,
    StepBar,
    chip,
    hline,
)

WORKSPACE_STAGES = ("video", "performance", "publish")
WORKSPACE_STEPS = len(WORKSPACE_STAGES)

CREATIVE_DECLARATIONS = [
    "内容无需标注",
    "含AI生成内容",
    "含虚构演绎内容",
    "内容含营销信息",
    "个人观点，仅供参考",
    "内容为转载",
]


class _CenteredFlowLayout(FlowLayout):
    """自动换行时让每一行控件围绕可用区域中心线排列。"""

    def __init__(
        self,
        parent: QWidget | None = None,
        h_spacing: int = 10,
        v_spacing: int = 8,
        *,
        center_widget: QWidget | None = None,
    ) -> None:
        super().__init__(parent, h_spacing=h_spacing, v_spacing=v_spacing)
        self._center_widget = center_widget
        if center_widget is not None:
            center_widget.installEventFilter(self)

    def set_center_widget(self, widget: QWidget | None) -> None:
        """让每行相对指定内容区的中心线对齐，而非只看布局自身宽度。"""
        if self._center_widget is widget:
            return
        if self._center_widget is not None:
            self._center_widget.removeEventFilter(self)
        self._center_widget = widget
        if widget is not None:
            widget.installEventFilter(self)
        self.invalidate()
        self.activate()

    def eventFilter(self, watched, event) -> bool:
        if (
            watched is self._center_widget
            and event.type() in (QEvent.Type.Move, QEvent.Type.Resize)
        ):
            self.invalidate()
            self.activate()
        return super().eventFilter(watched, event)

    def _center_x(self, area: QRect, line_width: int) -> int:
        center = area.x() + area.width() / 2
        if self._center_widget is not None:
            parent = self.parentWidget()
            if parent is not None:
                global_center = self._center_widget.mapToGlobal(
                    QPoint(self._center_widget.width() // 2, 0)
                )
                center = parent.mapFromGlobal(global_center).x()
        left = area.x()
        right = area.right() - line_width + 1
        return max(left, min(int(round(center - line_width / 2)), right))

    def _do_layout(self, rect, test_only: bool) -> int:
        margins = self.contentsMargins()
        area = rect.adjusted(
            margins.left(),
            margins.top(),
            -margins.right(),
            -margins.bottom(),
        )
        lines = []
        current = []
        current_width = 0
        current_height = 0
        for item in self._items:
            hint = item.sizeHint()
            candidate_width = (
                hint.width()
                if not current
                else current_width + self._h_spacing + hint.width()
            )
            if current and candidate_width > area.width() + 1:
                lines.append((current, current_width, current_height))
                current = []
                current_width = 0
                current_height = 0
            if current:
                current_width += self._h_spacing
            current.append(item)
            current_width += hint.width()
            current_height = max(current_height, hint.height())
        if current:
            lines.append((current, current_width, current_height))

        content_height = sum(line[2] for line in lines)
        if lines:
            content_height += self._v_spacing * (len(lines) - 1)
        extra_height = max(0, area.height() - content_height)
        y = area.y() + extra_height // 2
        for line_index, (items, line_width, line_height) in enumerate(lines):
            if line_index:
                y += self._v_spacing
            x = self._center_x(area, line_width)
            for item in items:
                hint = item.sizeHint()
                item_y = y + (line_height - hint.height()) // 2
                if not test_only:
                    item.setGeometry(QRect(QPoint(x, item_y), hint))
                x += hint.width() + self._h_spacing
            y += line_height
        return content_height + margins.top() + margins.bottom()


def _scroll_container(inner: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setWidget(inner)
    return area


def _label(text: str, object_name: str = "") -> QLabel:
    label = QLabel(text)
    if object_name:
        label.setObjectName(object_name)
    return label


def _clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.hide()
            widget.deleteLater()
            continue
        child = item.layout()
        if child is not None:
            _clear_layout(child)


def _format_size(size: int) -> str:
    value = float(size or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


class WorkspacePage(QWidget):
    changed = Signal()
    lookupRequested = Signal(str)
    previewRequested = Signal()
    recentRequested = Signal(dict)
    uploadRequested = Signal()
    tufRequested = Signal()
    bvidCommitted = Signal(str)
    openBiliRequested = Signal()
    historyRequested = Signal()
    draftRestoreRequested = Signal()
    loginCheckRequested = Signal()

    def __init__(self, settings: Settings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.draft = Draft()
        self.current_step = 0
        self._level: LevelInfo | None = None
        self._search_button: QPushButton | None = None
        self._search_status: QLabel | None = None
        self._auto_copy = False
        self._filling_copy = False
        self._snippet_buttons: list[QPushButton] = []
        self._last_copy_editor = None
        self._copy_selections = {}
        self._responsive_rows: list[QBoxLayout] = []
        self._publish_view = "edit"
        saved_mode = str(settings.get("publish_mode") or "dual")
        self._publish_mode_value = "bili_only" if saved_mode == "bili_only" else "dual"
        self._account_state: tuple[bool | None, bool | None, str] = (None, None, "")

        root = QVBoxLayout(self)
        self._root_layout = root
        self._scrolling_stage_header = False
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        # 步骤条独占一条「眉页」：带自己的表面色与底部 1px 分割线，
        # 与下方滚动区（纸色底）分开，卡片才能在滚动区里浮出来。
        self.step_header = QFrame()
        self.step_header.setObjectName("StepHeader")
        header_layout = QVBoxLayout(self.step_header)
        header_layout.setContentsMargins(28, 4, 28, 4)
        header_layout.setSpacing(0)
        self.step_bar = StepBar(
            ["视频与封面", "谱面与成绩", "文案与发布"]
        )
        self.step_bar.stepClicked.connect(self.go_step)
        header_layout.addWidget(self.step_bar)
        root.addWidget(self.step_header)

        self.stack_inner = QWidget()
        self.stack_inner.setObjectName("WorkspaceBody")
        self.stack_layout = QVBoxLayout(self.stack_inner)
        self.stack_layout.setContentsMargins(28, 8, 28, 4)
        self.stack_layout.setSpacing(12)
        self.stack_scroll = QScrollArea()
        self.stack_scroll.setObjectName("WorkspaceScroll")
        # 滚动容器不加入键盘焦点链；输入框与词条按钮沿正常焦点顺序操作。
        self.stack_scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.stack_scroll.setWidgetResizable(True)
        self.stack_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.stack_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.stack_scroll.setWidget(self.stack_inner)
        root.addWidget(self.stack_scroll, 1)

        self._build_step_one()
        self._build_step_two()
        self._build_step_three()
        self._build_step_four()
        self._build_step_five()
        self._assemble_stages(root)
        self.set_publish_mode(self._publish_mode(), persist=False)

        bottom = QWidget()
        bottom_layout = QVBoxLayout(bottom)
        bottom_layout.setContentsMargins(28, 4, 28, 0)
        bottom_layout.setSpacing(2)
        self.publish_check_summary = _label("", "StatusText")
        self.publish_check_summary.setWordWrap(True)
        bottom_layout.addWidget(self.publish_check_summary)
        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(8)
        self.back_button = QPushButton("上一步")
        self.back_button.clicked.connect(self.previous_step)
        self.next_button = QPushButton("下一步")
        self.next_button.clicked.connect(self.next_step)
        self.publish_jump_button = QPushButton("前往执行发布")
        self.publish_jump_button.setObjectName("PrimaryButton")
        self.publish_jump_button.clicked.connect(lambda _checked=False: self.open_publish_step())
        nav_alignment = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom
        actions.addWidget(self.back_button, 0, nav_alignment)
        actions.addWidget(self.next_button, 0, nav_alignment)
        actions.addWidget(self.publish_jump_button, 0, Qt.AlignmentFlag.AlignLeft)
        actions.addStretch(1)
        bottom_layout.addLayout(actions)
        root.addWidget(bottom)
        self._show_step(0)
        self.set_navigation_button_geometry()

    def set_navigation_button_geometry(self) -> None:
        """以相同内边距和边框统一导航按钮；字号增大时等比例扩容以免裁切。"""
        colors = palette(active_theme())
        self.back_button.setObjectName("WorkspaceNavButton")
        self.next_button.setObjectName("WorkspaceNavButton")
        next_is_primary = self.current_step < WORKSPACE_STEPS - 1

        def apply_style(button: QPushButton, *, primary: bool) -> None:
            if primary:
                background = colors["accent"]
                foreground = colors["selection_text"]
                border = colors["accent"]
                hover = colors["accent_strong"]
                pressed = colors["accent"]
                pressed_foreground = colors["selection_text"]
                weight = "700"
            else:
                background = colors["surface"]
                foreground = colors["text"]
                border = colors["border"]
                hover = colors["surface"]
                pressed = colors["accent_soft"]
                pressed_foreground = colors["text"]
                weight = "400"
            button.setStyleSheet(
                "QPushButton#WorkspaceNavButton {"
                f"background: {background}; color: {foreground}; border: 1px solid {border}; "
                f"border-radius: 8px; padding: 0px 8px; font-weight: {weight};"
                "}"
                "QPushButton#WorkspaceNavButton:hover {"
                f"background: {hover}; border-color: {colors['accent']};"
                "}"
                "QPushButton#WorkspaceNavButton:pressed {"
                f"background: {pressed}; color: {pressed_foreground}; border-color: {colors['accent']};"
                "}"
                "QPushButton#WorkspaceNavButton:disabled {"
                f"background: {colors['surface']}; color: {colors['faint']}; border-color: {colors['border_soft']};"
                "}"
                "QPushButton#WorkspaceNavButton:focus {"
                f"border: 1px solid {colors['accent']};"
                "}"
            )
            button.style().unpolish(button)
            button.style().polish(button)

        apply_style(self.back_button, primary=False)
        apply_style(self.next_button, primary=next_is_primary)

        widths = []
        heights = []
        for button, primary in (
            (self.back_button, False),
            (self.next_button, next_is_primary),
        ):
            font = button.font()
            font.setBold(primary)
            metrics = QFontMetrics(font)
            widths.append(metrics.horizontalAdvance(button.text()))
            heights.append(metrics.height())

        # 96×36 是 100% 字号时的紧凑基准。字号放大时只按实际标签需要
        # 扩展共同外框，确保“独立预览”完整可读且两颗按钮始终等大。
        width = max(96, max(widths, default=0) + 22)
        height = max(36, max(heights, default=0) + 12)
        for button in (self.back_button, self.next_button):
            button.setFixedSize(width, height)
            button.setSizePolicy(
                QSizePolicy.Policy.Fixed,
                QSizePolicy.Policy.Fixed,
            )

    def _build_step_one(self) -> None:
        # 发布方式属于整份草稿，始终留在阶段导航上方。
        self.step_one = QWidget()
        layout = _CenteredFlowLayout(self.step_one, h_spacing=10, v_spacing=6)
        self._publish_mode_layout = layout
        layout.setContentsMargins(28, 6, 28, 6)
        layout.addWidget(_label("发布方式", "Muted"))
        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)
        self.mode_dual_button = QPushButton("双投（B 站 + TUF）")
        self.mode_bili_button = QPushButton("仅 B 站")
        for button, mode in ((self.mode_dual_button, "dual"), (self.mode_bili_button, "bili_only")):
            button.setObjectName("SegmentButton")
            button.setCheckable(True)
            button.clicked.connect(lambda _=False, selected=mode: self._set_publish_mode(selected))
            self.mode_group.addButton(button)
            layout.addWidget(button)
        self.resume_draft_button = QPushButton("继续上次草稿")
        self.resume_draft_button.clicked.connect(self.draftRestoreRequested)
        layout.addWidget(self.resume_draft_button)
        self.recent_entries_button = QPushButton("最近投稿")
        self.recent_entries_button.clicked.connect(self.historyRequested)
        layout.addWidget(self.recent_entries_button)

    def _build_step_two(self) -> None:
        self.step_two = QWidget()
        self._publish_mode_layout.set_center_widget(self.step_two)
        layout = QVBoxLayout(self.step_two)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(14)
        media_row = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._responsive_rows.append(media_row)
        media_row.setSpacing(14)

        card = Card("选择通关视频", "视频只在本机读取，工具不会上传到任何第三方服务器。")
        self.drop_zone = DropZone()
        self.drop_zone.title.setWordWrap(True)
        self.drop_zone.hint.setWordWrap(True)
        # 右侧封面卡片放大预览后会更高：让投递区吸收多出来的高度，
        # 卡片标题与副标题仍贴顶，不会被拉开。
        self.drop_zone.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding
        )
        self.drop_zone.fileSelected.connect(self._on_video_selected)
        card.body.addWidget(self.drop_zone)
        # 提示 chip 用 FlowLayout：窄窗口下换行，不把卡片最小宽度顶宽。
        tips = FlowLayout(h_spacing=10, v_spacing=8)
        for text, level in [
            ("MP4 / FLV / MOV 推荐", "ok"),
            ("建议 1080P 60fps", "info"),
            ("文件名可乱，标题由你定", "info"),
        ]:
            tips.addWidget(chip(text, level))
        card.body.addLayout(tips)
        media_row.addWidget(card, 3)

        cover_card = Card(
            "封面（可选）",
            "16:9 主图进「个人空间封面」，4:3 副图进「首页推荐封面」；"
            "可分别上传，也可用主图一键裁剪；只传主图时投稿会用裁剪版补 4:3；"
            "都不选则由 B 站从视频帧自动生成。",
        )
        self.cover_picker = CoverPicker()
        self.cover_picker.set_slot_bar_visible(True)
        self.cover_picker.fileSelected.connect(self._on_cover_selected)
        self.cover_picker.slotChanged.connect(self._on_cover_slot_changed)
        cover_card.body.addWidget(self.cover_picker)
        # 两个操作按钮用 FlowLayout：窄窗口下换行，不把封面卡片的最小宽度顶宽。
        cover_actions = FlowLayout(h_spacing=8, v_spacing=6)
        self.cover_sync = QPushButton("用这张同步 4:3")
        self.cover_sync.setObjectName("GhostButton")
        self.cover_sync.setToolTip("用当前 16:9 主图居中裁剪，生成一张 4:3 副图")
        self.cover_sync.setEnabled(False)
        self.cover_sync.clicked.connect(self._sync_cover_ratio)
        cover_actions.addWidget(self.cover_sync)
        self.cover_clear = QPushButton("清除封面")
        self.cover_clear.setObjectName("GhostButton")
        self.cover_clear.setEnabled(False)
        self.cover_clear.setToolTip("清除当前选中的槽位")
        self.cover_clear.clicked.connect(self._clear_cover_slot)
        cover_actions.addWidget(self.cover_clear)
        cover_card.body.addLayout(cover_actions)
        self.cover_status = _label("", "Faint")
        self.cover_status.setWordWrap(True)
        cover_card.body.addWidget(self.cover_status)
        media_row.addWidget(cover_card, 2)
        layout.addLayout(media_row)

        self.recent_card = Card("最近投稿", "点击任意一条即可载入谱面、判定与文案。")
        self.recent_box = QVBoxLayout()
        self.recent_box.setSpacing(2)
        self.recent_card.body.addLayout(self.recent_box)
        self.recent_card.hide()
        layout.addWidget(self.recent_card)
        layout.addStretch(1)
        self.stack_layout.addWidget(self.step_two)

    def _build_step_three(self) -> None:
        self.step_three = QWidget()
        layout = QVBoxLayout(self.step_three)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(14)

        self.workspace_mode_hint = _label("", "Faint")
        self.workspace_mode_hint.setWordWrap(True)
        layout.addWidget(self.workspace_mode_hint)

        search_card = Card("TUF 谱面", "输入关卡名、TUF 编号或搜索语法，工具会自动带出曲师、谱师、难度、BPM 与物量。")
        row = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText(
            "例如：Beneath the Vortex、17776 或 song:carnation"
        )
        self.search_input.setToolTip(
            "支持 TUF 搜索语法：song:carnation、bpm:>150、id=1234，点「搜索语法」查看全部字段"
        )
        self.search_input.returnPressed.connect(self._emit_lookup)
        self.search_syntax_button = QPushButton("搜索语法")
        self.search_syntax_button.setObjectName("GhostButton")
        self.search_syntax_button.setToolTip("查看 TUF 支持的字段、运算符与示例")
        self.search_syntax_button.clicked.connect(self._show_search_syntax)
        self._search_button = QPushButton("查询")
        self._search_button.setObjectName("PrimaryButton")
        self._search_button.clicked.connect(self._emit_lookup)
        row.addWidget(self.search_input, 1)
        row.addWidget(self.search_syntax_button)
        row.addWidget(self._search_button)
        search_card.body.addLayout(row)
        self._search_status = _label("尚未绑定谱面", "Muted")
        search_card.body.addWidget(self._search_status)

        self.level_info = QFrame()
        self.level_info.setObjectName("PreviewShell")
        info_layout = QGridLayout(self.level_info)
        self.level_info_layout = info_layout
        self.level_labels = {}
        info_layout.setContentsMargins(14, 12, 14, 12)
        info_layout.setHorizontalSpacing(18)
        info_layout.setVerticalSpacing(8)
        self.level_values: dict[str, QLabel] = {}
        fields = [
            ("song", "曲名"),
            ("artist", "曲师"),
            ("charter", "谱师"),
            ("difficulty", "难度"),
            ("bpm", "BPM"),
            ("duration", "时长"),
            ("hits", "可击中物量"),
            ("tuf", "TUF 编号"),
        ]
        for index, (key, label_text) in enumerate(fields):
            row_index = index // 4
            col_index = (index % 4) * 2
            label = _label(label_text, "Faint")
            self.level_labels[key] = label
            info_layout.addWidget(label, row_index, col_index)
            value = _label("-", "Value")
            value.setWordWrap(True)
            self.level_values[key] = value
            info_layout.addWidget(value, row_index, col_index + 1)
        self.level_info.hide()
        search_card.body.addWidget(self.level_info)

        layout.addWidget(search_card)

        judge_card = Card("判定数据", "照游戏结算页原样填写，精准度会按 TUF 权重实时计算。")
        self.x_perfect_check = QCheckBox("X 完美")
        self.x_perfect_check.toggled.connect(self._on_x_perfect_toggled)
        judge_card.body.addWidget(self.x_perfect_check)
        x_perfect_hint = _label("结算页有 -完美 / 完美+ 时勾上。", "Faint")
        x_perfect_hint.setWordWrap(True)
        judge_card.body.addWidget(x_perfect_hint)
        judge_row = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._responsive_rows.append(judge_row)
        judge_row.setSpacing(24)
        self.judgement_grid = JudgementGrid()
        self.judgement_grid.changed.connect(self._on_judgements_changed)
        judge_row.addWidget(self.judgement_grid, 3)
        side = QVBoxLayout()
        side.setSpacing(12)
        self.accuracy_badge = AccuracyBadge()
        self.expected_label = _label("绑定谱面后会校合物量", "Faint")
        self.expected_label.setWordWrap(True)
        side.addWidget(self.accuracy_badge)
        side.addWidget(self.expected_label)
        speed_row = QHBoxLayout()
        speed_label = _label("速度", "Muted")
        self.speed_spin = QDoubleSpinBox()
        self.speed_spin.setRange(0.5, 2.0)
        self.speed_spin.setSingleStep(0.05)
        self.speed_spin.setValue(1.0)
        self.speed_spin.valueChanged.connect(self.changed)
        speed_row.addWidget(speed_label)
        speed_row.addWidget(self.speed_spin)
        speed_row.addStretch(1)
        side.addLayout(speed_row)
        feel_row = QHBoxLayout()
        feel_label = _label("体感难度", "Muted")
        self.feeling_input = QLineEdit()
        self.feeling_input.setPlaceholderText("例如 G12")
        self.feeling_input.textChanged.connect(self.changed)
        feel_row.addWidget(feel_label)
        feel_row.addWidget(self.feeling_input, 1)
        side.addLayout(feel_row)
        flag_row = QHBoxLayout()
        self.no_hold_check = QCheckBox("非默认长按")
        self.k12_check = QCheckBox("12K")
        self.k16_check = QCheckBox("16K")
        for widget in (self.no_hold_check, self.k12_check, self.k16_check):
            widget.toggled.connect(self.changed)
            flag_row.addWidget(widget)
        flag_row.addStretch(1)
        side.addLayout(flag_row)
        side.addStretch(1)
        judge_row.addLayout(side, 2)
        judge_card.body.addLayout(judge_row)
        layout.addWidget(judge_card)
        layout.addStretch(1)
        self.stack_layout.addWidget(self.step_three)

    def _build_step_four(self) -> None:
        self.step_four = QWidget()
        layout = QVBoxLayout(self.step_four)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(14)

        snippet_card = Card(
            "常用词条",
            "先点一下标题、简介或标签，再点词条，就会插入到该框的光标处；"
            "有选区时替换选区。点「新增词条」可直接添加，编辑与删除在「设置 → 投稿与文案」。",
        )
        self.snippet_box = QVBoxLayout()
        self.snippet_box.setSpacing(8)
        snippet_card.body.addLayout(self.snippet_box)
        hint_row = QHBoxLayout()
        hint_row.setSpacing(8)
        self.snippet_hint = _label("", "Faint")
        hint_row.addWidget(self.snippet_hint, 1)
        self.snippet_add_button = QPushButton("新增词条")
        self.snippet_add_button.setObjectName("GhostButton")
        self.snippet_add_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.snippet_add_button.setToolTip("添加常用词条并立即保存")
        self.snippet_add_button.clicked.connect(self._add_copy_snippet)
        hint_row.addWidget(self.snippet_add_button)
        snippet_card.body.addLayout(hint_row)
        layout.addWidget(snippet_card)
        self.snippet_card = snippet_card
        self.refresh_snippets()

        copy_card = Card("B 站文案", "只填一次，预览页会同时展示 B 站与 TUF 的最终字段。")
        header = QHBoxLayout()
        header.addWidget(_label("标题", "Muted"))
        header.addStretch(1)
        self.title_counter = _label("0 / 80", "Faint")
        auto_button = QPushButton("自动生成文案")
        auto_button.clicked.connect(lambda: self._auto_fill_copy())
        header.addWidget(self.title_counter)
        header.addWidget(auto_button)
        copy_card.body.addLayout(header)
        self.title_input = QLineEdit()
        self.title_input.setMaxLength(TITLE_HARD_LIMIT)
        self.title_input.setPlaceholderText("例如：【冰与火之舞】Beneath the Vortex G12 通关 99.87%")
        self.title_input.textChanged.connect(self._on_title_changed)
        copy_card.body.addWidget(self.title_input)

        copy_card.body.addWidget(_label("简介", "Muted"))
        self.desc_input = QPlainTextEdit()
        self.desc_input.setPlaceholderText("谱面、曲师、谱师、判定、TUF 链接…")
        self.desc_input.setMinimumHeight(150)
        self.desc_input.textChanged.connect(self._on_desc_changed)
        copy_card.body.addWidget(self.desc_input)

        tag_row = QHBoxLayout()
        tag_row.addWidget(_label("标签", "Muted"))
        self.tags_input = QLineEdit()
        self.tags_input.setPlaceholderText("用逗号分隔，例如：冰与火之舞, ADOFAI, 音游")
        self.tags_input.textChanged.connect(self._on_tags_changed)
        tag_row.addWidget(self.tags_input, 1)
        copy_card.body.addLayout(tag_row)

        part_row = QHBoxLayout()
        part_row.addWidget(_label("分区", "Muted"))
        self.partition_combo = ChoiceCombo()
        self.partition_combo.addItems(
            ["单机游戏", "游戏", "音乐", "生活", "知识", "影视", "动画", "鬼畜", "科技", "时尚"]
        )
        self.partition_combo.currentTextChanged.connect(self.changed)
        part_row.addWidget(self.partition_combo)
        part_row.addStretch(1)
        copy_card.body.addLayout(part_row)

        decl_row = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._responsive_rows.append(decl_row)
        decl_row.addWidget(_label("创作声明", "Muted"))
        self.declaration_combo = ChoiceCombo()
        self.declaration_combo.addItems(CREATIVE_DECLARATIONS)
        self.declaration_combo.currentTextChanged.connect(self.changed)
        decl_row.addWidget(self.declaration_combo)
        decl_hint = _label("B 站必填，默认「内容无需标注」", "Faint")
        decl_hint.setWordWrap(True)
        decl_row.addWidget(decl_hint)
        decl_row.addStretch(1)
        copy_card.body.addLayout(decl_row)
        # 第一屏优先给标题与简介；词条留在表单之后，减少开始编辑前的滚动。
        layout.insertWidget(0, copy_card)

        preview_card = Card("文案预览", "改上面的标题、简介或标签，这里会跟着更新。")
        self.copy_preview = CopyPreview()
        self.partition_combo.currentTextChanged.connect(
            lambda _text: self._refresh_preview()
        )
        preview_card.body.addWidget(self.copy_preview)
        self.preview_card = preview_card
        layout.addStretch(1)
        self.stack_layout.addWidget(self.step_four)

    def _build_step_five(self) -> None:
        self.step_five = QWidget()
        layout = QVBoxLayout(self.step_five)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(14)

        check_card = Card(
            "提交前检查",
            "先处理必须项，再核对建议项；每项可直接跳到对应位置。",
        )
        self.preflight_list = PreflightList()
        self.preflight_list.fixRequested.connect(self._handle_preflight_fix)
        check_card.body.addWidget(self.preflight_list)
        check_card.body.addWidget(hline())
        detail_label = _label("详细校验", "Muted")
        check_card.body.addWidget(detail_label)
        self.issue_list = IssueList()
        check_card.body.addWidget(self.issue_list)
        layout.addWidget(check_card)

        self.publish_panel = PublishPanel(self.settings)
        self.publish_panel.uploadRequested.connect(self.uploadRequested)
        self.publish_panel.tufRequested.connect(self.tufRequested)
        self.publish_panel.bvidCommitted.connect(self.bvidCommitted)
        self.publish_panel.openBiliRequested.connect(self.openBiliRequested)
        layout.addWidget(self.publish_panel)
        layout.addStretch(1)
        self.stack_layout.addWidget(self.step_five)

    def refresh_snippets(self) -> None:
        if not hasattr(self, "snippet_box"):
            return
        _clear_layout(self.snippet_box)
        self._snippet_buttons = []
        snippets = normalize_copy_snippets(self.settings.get("copy_snippets"))
        if not snippets:
            self.snippet_box.addWidget(
                _label("暂无词条，点「新增词条」即可添加。", "Faint")
            )
            return
        for group in SNIPPET_GROUPS:
            group_items = [item for item in snippets if item["group"] == group]
            if not group_items:
                continue
            row = QHBoxLayout()
            row.setSpacing(8)
            group_label = _label(group, "SnippetGroup")
            group_label.setFixedWidth(42)
            group_label.setAlignment(
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
            )
            row.addWidget(group_label)
            grid = FlowLayout(h_spacing=6, v_spacing=6)
            for index, item in enumerate(group_items):
                button = QPushButton(item["text"])
                button.setObjectName("SnippetCard")
                button.setMinimumWidth(96)
                button.setSizePolicy(
                    QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed
                )
                button.setCursor(Qt.CursorShape.PointingHandCursor)
                button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                button.setCheckable(True)
                button.setToolTip(f"插入「{item['text']}」到光标处")
                button.clicked.connect(
                    lambda _checked=False, text=item["text"], source=button: (
                        self._insert_copy_snippet(text, source)
                    )
                )
                grid.addWidget(button)
                self._snippet_buttons.append(button)
            row.addLayout(grid, 1)
            self.snippet_box.addLayout(row)

    def _add_copy_snippet(self, _checked: bool = False) -> None:
        """在工作台直接新增词条并立即保存，成功后重建词条卡片。"""
        dialog = CopySnippetDialog(parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        text, group = dialog.value()
        text = (text or "").strip()
        group = group if group in SNIPPET_GROUPS else "自定义"
        snippets = normalize_copy_snippets(self.settings.get("copy_snippets"))
        if not text or any(
            item["text"] == text and item["group"] == group for item in snippets
        ):
            QMessageBox.information(self, "无法添加", "词条为空或已存在。")
            return
        snippets.append({"text": text, "group": group})
        self.settings.set("copy_snippets", snippets)
        self.settings.save()
        self.refresh_snippets()
        self.snippet_hint.setText(f"已新增词条「{text}」（{group}）")

    def _insert_copy_snippet(
        self, snippet: str, source: QPushButton | None = None
    ) -> bool:
        editor = next((widget for widget in (self.title_input, self.tags_input, self.desc_input)
                       if widget.hasFocus()), self._last_copy_editor)
        if editor is not None and not editor.hasFocus():
            self._restore_copy_selection(editor)
        if editor in (self.title_input, self.tags_input):
            self._insert_into_line_edit(editor, snippet)
            target_name = "标题" if editor is self.title_input else "标签"
        elif editor is self.desc_input:
            self._insert_into_plain_text(editor, snippet)
            target_name = "简介"
        else:
            for button in self._snippet_buttons:
                button.setChecked(False)
            self.snippet_hint.setText("先选择标题、简介或标签，再插入词条。")
            self.title_input.setFocus(Qt.FocusReason.OtherFocusReason)
            self.stack_scroll.ensureWidgetVisible(self.title_input)
            return False
        for button in self._snippet_buttons:
            button.setChecked(button is source)
        self.snippet_hint.setText(f"已插入「{snippet}」到{target_name}")
        return True

    @staticmethod
    def _insert_into_line_edit(widget: QLineEdit, snippet: str) -> None:
        text = widget.text()
        if widget.hasSelectedText():
            start = widget.selectionStart()
            selection_end = start + len(widget.selectedText())
        else:
            start = widget.cursorPosition()
            selection_end = None
        updated, position = insert_snippet(text, start, snippet, selection_end)
        widget.setText(updated)
        widget.setCursorPosition(max(0, min(position, len(widget.text()))))
        widget.setFocus()

    @staticmethod
    def _insert_into_plain_text(widget: QPlainTextEdit, snippet: str) -> None:
        cursor = widget.textCursor()
        if cursor.hasSelection():
            start = cursor.selectionStart()
            selection_end = cursor.selectionEnd()
        else:
            start = cursor.position()
            selection_end = None
        updated, position = insert_snippet(
            widget.toPlainText(), start, snippet, selection_end
        )
        widget.setPlainText(updated)
        new_cursor = widget.textCursor()
        new_cursor.setPosition(max(0, min(position, len(updated))))
        widget.setTextCursor(new_cursor)
        widget.setFocus()

    def _assemble_stages(self, root: QVBoxLayout) -> None:
        root.insertWidget(0, self.step_one)
        self.navigation_hint = _label("", "StatusText")
        self.navigation_hint.setWordWrap(True)
        self.navigation_hint.hide()
        self.stack_layout.insertWidget(0, self.navigation_hint)
        self.publish_stage = QWidget()
        stage_layout = QVBoxLayout(self.publish_stage)
        stage_layout.setContentsMargins(0, 0, 0, 0)
        self.publish_view_buttons = QWidget()
        switches = QHBoxLayout(self.publish_view_buttons)
        switches.setContentsMargins(0, 0, 0, 0)
        self.edit_view_button = QPushButton("编辑文案")
        self.preview_view_button = QPushButton("查看预览")
        self.publish_view_group = QButtonGroup(self)
        for button, view in ((self.edit_view_button, "edit"), (self.preview_view_button, "preview")):
            button.setCheckable(True)
            button.setObjectName("SegmentButton")
            self.publish_view_group.addButton(button)
            button.clicked.connect(lambda _=False, value=view: self.set_publish_view(value))
            switches.addWidget(button)
        switches.addStretch(1)
        stage_layout.addWidget(self.publish_view_buttons)
        self.publish_columns = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.publish_columns.setSpacing(14)
        stage_layout.addLayout(self.publish_columns)
        self.publish_review = QWidget()
        review = QVBoxLayout(self.publish_review)
        review.setContentsMargins(0, 0, 0, 0)
        review.addWidget(self.preview_card)
        review.addStretch(1)
        self.publish_columns.addWidget(self.step_four, 3)
        self.publish_columns.addWidget(self.publish_review, 2)
        # 检查、执行与日志始终使用全宽，避免滚到执行区域时左栏留出大片空白。
        stage_layout.addWidget(self.step_five)
        self.stack_layout.addWidget(self.publish_stage)
        for widget in (self.title_input, self.desc_input, self.tags_input):
            widget.installEventFilter(self)
        self._adapt_layout()

    def _remember_copy_selection(self, editor) -> None:
        if isinstance(editor, QLineEdit):
            self._copy_selections[editor] = (editor.cursorPosition(), editor.selectionStart(), len(editor.selectedText()))
        elif isinstance(editor, QPlainTextEdit):
            cursor = editor.textCursor()
            self._copy_selections[editor] = (cursor.position(), cursor.anchor())

    def _restore_copy_selection(self, editor) -> None:
        state = self._copy_selections.get(editor)
        if state is None:
            return
        if isinstance(editor, QLineEdit):
            position, start, length = state
            if start >= 0 and length:
                editor.setSelection(start, length)
            else:
                editor.setCursorPosition(position)
        else:
            position, anchor = state
            cursor = editor.textCursor()
            cursor.setPosition(anchor)
            cursor.setPosition(position, cursor.MoveMode.KeepAnchor)
            editor.setTextCursor(cursor)

    def eventFilter(self, watched, event) -> bool:
        if watched in (self.title_input, self.desc_input, self.tags_input):
            if event.type() == QEvent.Type.FocusIn:
                self._last_copy_editor = watched
            elif event.type() == QEvent.Type.FocusOut:
                self._remember_copy_selection(watched)
        return super().eventFilter(watched, event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "publish_columns"):
            self._adapt_layout()

    def _adapt_layout(self) -> None:
        compact = self.stack_scroll.viewport().width() < 900
        # 窄屏和矮窗口把导航并入正文，给大字号表单留下可滚动的工作区域。
        scrolling_header = compact or self.height() < 600
        if scrolling_header != self._scrolling_stage_header:
            self._scrolling_stage_header = scrolling_header
            for widget in (self.step_one, self.step_header):
                self._root_layout.removeWidget(widget)
                self.stack_layout.removeWidget(widget)
            if scrolling_header:
                self.stack_layout.insertWidget(0, self.step_one)
                self.stack_layout.insertWidget(1, self.step_header)
                self.step_one.layout().setContentsMargins(0, 6, 0, 6)
                self.step_header.layout().setContentsMargins(0, 4, 0, 4)
            else:
                self._root_layout.insertWidget(0, self.step_one)
                self._root_layout.insertWidget(1, self.step_header)
                self.step_one.layout().setContentsMargins(28, 6, 28, 6)
                self.step_header.layout().setContentsMargins(28, 4, 28, 4)
            self.step_one.show()
            self.step_header.show()
        if hasattr(self, "level_info_layout"):
            pairs = 1 if compact else 4
            for index, key in enumerate(self.level_values):
                self.level_info_layout.addWidget(self.level_labels[key], index // pairs, (index % pairs) * 2)
                self.level_info_layout.addWidget(self.level_values[key], index // pairs, (index % pairs) * 2 + 1)
        for row in self._responsive_rows:
            row.setDirection(QBoxLayout.Direction.TopToBottom if compact else QBoxLayout.Direction.LeftToRight)
        self.publish_columns.setDirection(QBoxLayout.Direction.TopToBottom if compact else QBoxLayout.Direction.LeftToRight)
        copy_layout = self.step_four.layout()
        review_layout = self.publish_review.layout()
        edit_card = self.snippet_card if compact else self.preview_card
        review_card = self.preview_card if compact else self.snippet_card
        if copy_layout.indexOf(edit_card) < 0:
            review_layout.removeWidget(edit_card)
            copy_layout.removeWidget(review_card)
            copy_layout.insertWidget(1, edit_card)
            review_layout.insertWidget(0, review_card)
            edit_card.show()
            review_card.show()
        self.publish_view_buttons.setVisible(compact)
        self.step_four.setVisible(not compact or self._publish_view == "edit")
        self.publish_review.setVisible(not compact or self._publish_view == "preview")
        self.edit_view_button.setChecked(self._publish_view == "edit")
        self.preview_view_button.setChecked(self._publish_view == "preview")

    def set_publish_view(self, view: str) -> None:
        if self._publish_view == "edit" and view == "preview" and self._last_copy_editor is not None:
            self._remember_copy_selection(self._last_copy_editor)
        self._publish_view = "preview" if view == "preview" else "edit"
        self._refresh_check()
        self._adapt_layout()
        if self._publish_view == "edit" and self._last_copy_editor is not None:
            self._restore_copy_selection(self._last_copy_editor)

    @property
    def current_stage(self) -> str:
        return WORKSPACE_STAGES[self.current_step]

    def _show_step(self, index: int) -> None:
        self.current_step = max(0, min(index, WORKSPACE_STEPS - 1))
        for position, widget in enumerate((self.step_two, self.step_three, self.publish_stage)):
            widget.setVisible(position == self.current_step)
        self.step_bar.set_current(self.current_step)
        is_publish = self.current_step == 2
        self.next_button.setText("独立预览" if is_publish else "下一步")
        self.set_navigation_button_geometry()
        self.publish_check_summary.setVisible(is_publish)
        self.publish_jump_button.setVisible(is_publish)
        self.back_button.setEnabled(self.current_step > 0)
        self.navigation_hint.hide()
        if self.current_step == 2:
            self.publish_panel.set_publish_mode(self._publish_mode())
            self.publish_panel.set_draft(self._snapshot())
        self._refresh_check()
        self._adapt_layout()
        self.stack_scroll.verticalScrollBar().setValue(0)
        if self._scrolling_stage_header:
            QTimer.singleShot(0, self, self._scroll_stage_start)

    def _scroll_stage_start(self) -> None:
        if self._scrolling_stage_header:
            widget = (self.step_two, self.step_three, self.publish_stage)[self.current_step]
            self.stack_scroll.verticalScrollBar().setValue(widget.y())

    def _show_missing(self, message: str, widget: QWidget, stage: int) -> None:
        self._show_step(stage)
        self.navigation_hint.setText(message)
        set_tone(self.navigation_hint, "warn")
        self.navigation_hint.show()
        widget.setFocus(Qt.FocusReason.OtherFocusReason)
        self.stack_scroll.ensureWidgetVisible(widget, 0, 12)

    def go_step(self, index: int) -> None:
        index = max(0, min(index, WORKSPACE_STEPS - 1))
        if index > 0 and not self.draft.video_path:
            self._show_missing("先选择通关视频，再继续填写谱面与成绩。", self.drop_zone, 0)
            return
        if index == 2 and not self._level and self._publish_mode() != "bili_only":
            self._show_missing("双投需要先绑定 TUF 谱面；也可以在顶部选择仅 B 站。", self.search_input, 1)
            return
        self._show_step(index)

    def next_step(self) -> None:
        if self.current_step < WORKSPACE_STEPS - 1:
            self.go_step(self.current_step + 1)
            return
        self.sync_to_draft()
        self.previewRequested.emit()

    def previous_step(self) -> None:
        if self.current_step:
            self._show_step(self.current_step - 1)

    def open_stage(self, stage: str, focus: bool = True) -> bool:
        if stage not in WORKSPACE_STAGES:
            return False
        self._show_step(WORKSPACE_STAGES.index(stage))
        if stage == "publish":
            self.set_publish_view("edit")
            if focus:
                self.title_input.setFocus(Qt.FocusReason.OtherFocusReason)
            self.stack_scroll.verticalScrollBar().setValue(0)
        return True

    def open_publish_step(self, focus: bool = True) -> None:
        self.open_stage("publish", focus=False)
        if focus:
            QTimer.singleShot(0, self, self._focus_publish_panel)

    def open_step_argument(self, value: str) -> bool:
        """旧的 1..5 入口仍定位发布方式、视频、谱面、文案和发布区域。"""
        text = "".join(str(value or "").split()).lower()
        aliases = {
            "1": "mode", "发布方式": "mode", "mode": "mode", "publishmode": "mode",
            "2": "video", "选片": "video", "视频": "video", "video": "video", "pick": "video",
            "3": "performance", "谱面": "performance", "谱面&数据": "performance", "level": "performance", "chart": "performance", "data": "performance", "performance": "performance",
            "4": "copy", "文案": "copy", "copy": "copy", "copywriting": "copy",
            "5": "review", "检查": "review", "检查与发布": "review", "发布检查": "review", "check": "review", "review": "review", "publish": "review", "发布": "review",
        }
        target = aliases.get(text)
        if target is None:
            return False
        stage = "video" if target in ("mode", "video") else "performance" if target == "performance" else "publish"
        self.open_stage(stage, focus=False)
        if target == "mode":
            self.mode_dual_button.setFocus()
        elif target == "video":
            self.stack_scroll.ensureWidgetVisible(self.drop_zone)
        elif target == "copy":
            self.set_publish_view("edit")
            self.title_input.setFocus()
            self.stack_scroll.ensureWidgetVisible(self.title_input)
        elif target == "review":
            self.set_publish_view("preview")
            QTimer.singleShot(0, self, self._focus_publish_panel)
        return True

    def _focus_publish_panel(self) -> None:
        self.stack_scroll.ensureWidgetVisible(self.publish_panel.action_card, 0, 12)
        self.publish_panel.upload_button.setFocus(Qt.FocusReason.OtherFocusReason)

    def _on_video_selected(self, path: str) -> None:
        self.draft.video_path = path
        self._refresh_check()
        self.changed.emit()

    def _on_cover_selected(self, path: str) -> None:
        """按当前槽位写回草稿：主槽 → cover_path，副槽 → cover_path_43。"""
        if self.cover_picker.active_slot == CoverPicker.SLOT_ALTERNATE:
            self.draft.cover_path_43 = path
        else:
            self.draft.cover_path = path
        # 「已生成 4:3 副图」是一次同步的结果；换图或清空后不再挂着。
        self.cover_status.clear()
        self._refresh_cover_actions()
        self._refresh_check()
        self.changed.emit()

    def _on_cover_slot_changed(self, _slot: str) -> None:
        self._refresh_cover_actions()

    def _clear_cover_slot(self) -> None:
        self.cover_picker.clear()

    def _refresh_cover_actions(self) -> None:
        """按钮随槽位变：清除按钮指名当前槽，同步按钮只在主图存在时可用。"""
        alternate = self.cover_picker.active_slot == CoverPicker.SLOT_ALTERNATE
        current = (
            self.draft.cover_path_43 if alternate else self.draft.cover_path
        )
        self.cover_clear.setText("清除 4:3 副图" if alternate else "清除 16:9 主图")
        self.cover_clear.setEnabled(bool(current))
        self.cover_sync.setEnabled(bool(self.draft.cover_path))

    def _sync_cover_ratio(self) -> None:
        """用 16:9 主图居中裁剪出 4:3 副图，写进缓存目录并选中副槽。"""
        path = self.cover_picker.save_sync()
        if not path:
            QMessageBox.information(
                self,
                "还没法同步",
                "请先在「16:9 主图」槽里选一张能读到的图片，再点「用这张同步 4:3」。",
            )
            return
        self.cover_picker.set_active_slot(CoverPicker.SLOT_ALTERNATE)
        self.cover_picker.set_file(path)
        self.cover_status.setText(f"已生成 4:3 副图：{Path(path).name}")

    def _show_search_syntax(self) -> None:
        SearchSyntaxDialog(self).exec()

    def _emit_lookup(self) -> None:
        query = self.search_input.text().strip()
        if not query:
            return
        if self._search_button:
            self._search_button.setEnabled(False)
        if self._search_status:
            self._search_status.setText("正在查询 TUF…")
        self.lookupRequested.emit(query)

    def set_lookup_error(self, message: str) -> None:
        if self._search_button:
            self._search_button.setEnabled(True)
        if self._search_status:
            self._search_status.setText(message)

    def show_lookup_results(self, levels: list[LevelInfo]) -> None:
        if self._search_button:
            self._search_button.setEnabled(True)
        if not levels:
            self.set_lookup_error("没有找到匹配的谱面，换个关键词或直接填 TUF 编号")
            return
        level = levels[0]
        if len(levels) > 1:
            dialog = LevelPickerDialog(levels, self)
            if dialog.exec() != QDialog.DialogCode.Accepted or dialog.selected is None:
                self.set_lookup_error("已取消选择")
                return
            level = dialog.selected
        self.bind_level(level)

    def bind_level(self, level: LevelInfo) -> None:
        self._level = level
        self.draft.level = level
        self.level_info.show()
        self.level_values["song"].setText(level.song or "-")
        self.level_values["artist"].setText(level.artist or "-")
        self.level_values["charter"].setText(level.charter or "-")
        self.level_values["difficulty"].setText(level.difficulty or "-")
        self.level_values["bpm"].setText(str(int(level.bpm)) if level.bpm else "-")
        self.level_values["duration"].setText(level.duration_text)
        self.level_values["hits"].setText(str(level.expected_hits) if level.expected_hits else "-")
        self.level_values["tuf"].setText(str(level.tuf_id or "-"))
        if self._search_status:
            self._search_status.setText(f"已绑定：{level.song}（TUF {level.tuf_id}）")
        self._on_judgements_changed()
        if not self.title_input.text().strip():
            self._auto_fill_copy()
        self.changed.emit()

    def _on_x_perfect_toggled(self, checked: bool) -> None:
        self.judgement_grid.set_x_perfect(checked)
        self._on_judgements_changed()
        self.changed.emit()

    def _on_judgements_changed(self) -> None:
        values = self.judgement_grid.values()
        total = judgement_sum(values)
        # 物量校验用 TUF 的 tilecount 口径：提前 / 太慢！！不算打击数。
        hits = judgement_hit_count(values)
        accuracy = calc_accuracy(values)
        self.accuracy_badge.set_accuracy(accuracy, total)
        if self._publish_mode() == "bili_only":
            self.expected_label.setText("仅 B 站模式：不校验判定与物量")
            set_tone(self.expected_label, None)
            if self._auto_copy:
                self._auto_fill_copy(notify=False)
            self._refresh_check()
            self.changed.emit()
            return
        expected = self._level.expected_hits if self._level else None
        if expected:
            ok = hits == expected
            self.expected_label.setText(
                f"物量校验（打击数，排除提前 / 太慢！！）：{hits} / {expected} "
                + ("√ 一致" if ok else f"× 不一致（判定总数 {total}）")
            )
            set_tone(self.expected_label, "ok" if ok else "bad")
        else:
            self.expected_label.setText("绑定谱面后会自动校合物量")
            set_tone(self.expected_label, None)
        if self._auto_copy and self._level:
            self._auto_fill_copy(notify=False)
        self._refresh_check()
        self.changed.emit()

    def _on_title_changed(self, text: str) -> None:
        if not self._filling_copy:
            self._auto_copy = False
        length = len(text)
        tone = (
            "bad"
            if length > TITLE_HARD_LIMIT
            else ("warn" if length > TITLE_WARN_LIMIT else None)
        )
        self.title_counter.setText(f"{length} / {TITLE_HARD_LIMIT}")
        set_tone(self.title_counter, tone)
        self._refresh_check()
        self.changed.emit()

    def _on_desc_changed(self) -> None:
        if not self._filling_copy:
            self._auto_copy = False
        self._refresh_check()
        self.changed.emit()

    def _on_tags_changed(self) -> None:
        if not self._filling_copy:
            self._auto_copy = False
        self._refresh_check()
        self.changed.emit()

    def _auto_fill_copy(self, notify: bool = True) -> None:
        if not self._level:
            if notify:
                if self._publish_mode() == "bili_only":
                    self._show_missing("没有绑定 TUF 谱面，请手动填写标题、简介和标签。", self.title_input, 2)
                else:
                    self._show_missing("需要先绑定 TUF 谱面，才能生成文案。", self.search_input, 1)
            return
        snapshot = self._snapshot()
        accuracy_text = format_accuracy(snapshot.judgements)
        title, description, tags = generate_copy(snapshot, self.settings, accuracy_text)
        self._filling_copy = True
        try:
            self.title_input.setText(title)
            self.desc_input.setPlainText(description)
            self.tags_input.setText(", ".join(tags))
        finally:
            self._filling_copy = False
        self._auto_copy = True
        self._refresh_check()
        self.changed.emit()

    def _snapshot(self) -> Draft:
        draft = Draft.from_dict(self.draft.to_dict())
        draft.level = self._level
        draft.judgements = self.judgement_grid.values()
        draft.speed = self.speed_spin.value()
        draft.feeling_rating = self.feeling_input.text().strip()
        draft.is_no_hold_tap = self.no_hold_check.isChecked()
        draft.is_12k = self.k12_check.isChecked()
        draft.is_16k = self.k16_check.isChecked()
        draft.x_perfect = self.x_perfect_check.isChecked()
        draft.title = self.title_input.text().strip()
        draft.description = self.desc_input.toPlainText().strip()
        draft.tags = _parse_tags(self.tags_input.text())
        draft.partition = self.partition_combo.currentText()
        draft.creative_declaration = self.declaration_combo.currentText()
        draft.video_path = self.draft.video_path
        draft.cover_path = self.draft.cover_path
        draft.cover_path_43 = self.draft.cover_path_43
        return draft

    def sync_to_draft(self) -> None:
        self.draft = self._snapshot()

    def collect(self) -> Draft:
        self.sync_to_draft()
        return self.draft

    def _refresh_preview(self) -> None:
        if not hasattr(self, "copy_preview"):
            return
        snapshot = self._snapshot()
        self.copy_preview.refresh(snapshot, self._publish_mode())
        if hasattr(self, "publish_panel"):
            self.publish_panel.refresh_summary(snapshot)

    def _refresh_check(self) -> None:
        self._refresh_preview()
        if not hasattr(self, "issue_list"):
            return
        snapshot = self._snapshot()
        issues = check_draft(
            snapshot,
            banned_words=self.settings.get("banned_words"),
            check_video_file=True,
            publish_mode=self._publish_mode(),
        )
        self.issue_list.set_issues(issues)
        bili_login, tuf_login, tuf_error = self._account_state
        preflight = build_preflight(
            snapshot,
            issues,
            publish_mode=self._publish_mode(),
            bili_login=bili_login,
            tuf_login=tuf_login,
            tuf_error=tuf_error,
        )
        if hasattr(self, "preflight_list"):
            self.preflight_list.set_items(preflight)
        if hasattr(self, "publish_check_summary"):
            errors, warnings, ready = preflight_counts(preflight)
            self.publish_check_summary.setText(
                f"发布前检查：{errors} 项必须处理 · {warnings} 项建议 · {ready} 项已就绪"
                if errors or warnings
                else f"发布前检查：{ready} 项已就绪，执行发布前请核对预览。"
            )
            set_tone(self.publish_check_summary, "warn" if errors or warnings else "ok")

    def set_account_state(
        self,
        bili: bool | None,
        tuf: bool | None,
        tuf_error: str = "",
    ) -> None:
        """同步最近一次登录检查结果，未知状态用 ``None``。"""
        self._account_state = (
            None if bili is None else bool(bili),
            None if tuf is None else bool(tuf),
            str(tuf_error or ""),
        )
        self._refresh_check()

    def _handle_preflight_fix(self, target: str) -> bool:
        """定位检查项对应的编辑区域；登录项只触发现有检查动作。"""
        if target == "video":
            self.open_stage("video")
            self.stack_scroll.ensureWidgetVisible(self.drop_zone, 0, 12)
            self.drop_zone.setFocus(Qt.FocusReason.OtherFocusReason)
        elif target == "cover":
            self.open_stage("video")
            self.stack_scroll.ensureWidgetVisible(self.cover_picker, 0, 12)
            self.cover_picker.setFocus(Qt.FocusReason.OtherFocusReason)
        elif target == "level":
            self.open_stage("performance")
            self.stack_scroll.ensureWidgetVisible(self.search_input, 0, 12)
            self.search_input.setFocus(Qt.FocusReason.OtherFocusReason)
        elif target == "performance" or target.startswith("performance:"):
            self.open_stage("performance")
            field = target.partition(":")[2]
            widget = self.feeling_input if field == "feeling" else self.judgement_grid
            self.stack_scroll.ensureWidgetVisible(widget, 0, 12)
            widget.setFocus(Qt.FocusReason.OtherFocusReason)
        elif target == "copy" or target.startswith("copy:"):
            self.open_stage("publish")
            self.set_publish_view("edit")
            field = target.partition(":")[2]
            widget = {
                "title": self.title_input,
                "description": self.desc_input,
                "tags": self.tags_input,
            }.get(field, self.title_input)
            self.stack_scroll.ensureWidgetVisible(widget, 0, 12)
            widget.setFocus(Qt.FocusReason.OtherFocusReason)
        elif target == "login":
            self.loginCheckRequested.emit()
        else:
            return False
        return True

    def _publish_mode(self) -> str:
        return self._publish_mode_value

    def _set_publish_mode(self, mode: str) -> None:
        self.set_publish_mode(mode, persist=True)

    def set_publish_mode(self, mode: str, persist: bool = False) -> None:
        mode = "bili_only" if mode == "bili_only" else "dual"
        self._publish_mode_value = mode
        bili_only = mode == "bili_only"
        if persist:
            self.settings.set("publish_mode", mode)
            self.settings.save()
        self.mode_dual_button.setChecked(not bili_only)
        self.mode_bili_button.setChecked(bili_only)
        if hasattr(self, "workspace_mode_hint"):
            self.workspace_mode_hint.setText(
                "仅 B 站模式：可不绑定 TUF 谱面，判定与物量不参与校验。"
                if bili_only
                else "双投模式：需要绑定 TUF 谱面，判定与物量会参与校验。"
            )
        if hasattr(self, "publish_panel"):
            self.publish_panel.set_publish_mode(mode)
        self._refresh_check()
        if self._level is None:
            self.expected_label.setText(
                "仅 B 站模式：不需要绑定 TUF 谱面"
                if bili_only
                else "绑定谱面后会自动校合物量"
            )
        elif bili_only:
            self.expected_label.setText("仅 B 站模式：不校验判定与物量")
            set_tone(self.expected_label, None)
        else:
            self._on_judgements_changed()

    def load_draft(self, draft: Draft) -> None:
        self._last_copy_editor = None
        self._copy_selections.clear()
        self._publish_view = "edit"
        self.draft = Draft.from_dict(draft.to_dict())
        self.drop_zone.set_file(draft.video_path)
        # 两个槽各自回填；旧草稿没有 cover_path_43，按空串处理，不报错。
        self.cover_picker.set_active_slot(CoverPicker.SLOT_PRIMARY)
        self.cover_picker.set_file(draft.cover_path)
        self.cover_picker.set_active_slot(CoverPicker.SLOT_ALTERNATE)
        self.cover_picker.set_file(draft.cover_path_43)
        self.cover_picker.set_active_slot(CoverPicker.SLOT_PRIMARY)
        self.cover_status.clear()
        self._refresh_cover_actions()
        self._level = draft.level
        if draft.level:
            self.bind_level(draft.level)
            self.search_input.setText(str(draft.level.tuf_id or draft.level.song))
        else:
            self.level_info.hide()
            self.search_input.clear()
            if self._search_status:
                self._search_status.setText("尚未绑定谱面")
        # 先恢复 X 完美模式，再灌数值，否则 -完美/完美+ 会被当成隐藏格清零。
        self.x_perfect_check.blockSignals(True)
        self.x_perfect_check.setChecked(bool(draft.x_perfect))
        self.x_perfect_check.blockSignals(False)
        self.judgement_grid.set_x_perfect(bool(draft.x_perfect))
        self.judgement_grid.set_values(draft.judgements)
        self.speed_spin.setValue(draft.speed or 1.0)
        self.feeling_input.setText(draft.feeling_rating)
        self.no_hold_check.setChecked(draft.is_no_hold_tap)
        self.k12_check.setChecked(draft.is_12k)
        self.k16_check.setChecked(draft.is_16k)
        self.title_input.setText(draft.title)
        self.desc_input.setPlainText(draft.description)
        self.tags_input.setText(", ".join(draft.tags))
        index = self.partition_combo.findText(draft.partition)
        if index >= 0:
            self.partition_combo.setCurrentIndex(index)
        index = self.declaration_combo.findText(draft.creative_declaration)
        if index < 0:
            index = 0
        self.declaration_combo.setCurrentIndex(index)
        self._auto_copy = not (draft.title.strip() or draft.description.strip())
        self._show_step(0)
        self._on_judgements_changed()
        self.publish_panel.set_draft(self.draft)

    def update_bvid(self, bvid: str) -> None:
        self.draft.bvid = bvid

    def set_recent(self, records: list[dict[str, Any]]) -> None:
        while self.recent_box.count():
            item = self.recent_box.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        if not records:
            self.recent_card.hide()
            return
        for record in records[:4]:
            parts = [
                str(record.get("song") or record.get("title") or "未命名谱面"),
                str(record.get("difficulty") or "-"),
                str(record.get("accuracy") or "-"),
            ]
            if record.get("bvid"):
                parts.append(str(record["bvid"]))
            row = QPushButton("   ·   ".join(parts))
            row.setObjectName("RecentRow")
            row.setCursor(Qt.CursorShape.PointingHandCursor)
            row.clicked.connect(lambda _=False, item=dict(record): self.recentRequested.emit(item))
            self.recent_box.addWidget(row)
        self.recent_card.show()


class CopyPreview(QWidget):
    """B 站最终效果 + TUF 提交字段；预览页与工作台发布阶段共用同一份渲染。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._last_draft: Draft | None = None
        self._rendering_cover = False
        self._cover_cache_path = ""
        self._cover_cache_pixmap: QPixmap | None = None
        columns = QBoxLayout(QBoxLayout.Direction.TopToBottom, self)
        self.columns = columns
        columns.setContentsMargins(0, 0, 0, 0)
        columns.setSpacing(18)

        left = QVBoxLayout()
        left.addWidget(_label("B 站最终效果", "CardTitle"))
        shell = QFrame()
        shell.setObjectName("PreviewShell")
        shell_layout = QVBoxLayout(shell)
        shell_layout.setContentsMargins(14, 14, 14, 16)
        shell_layout.setSpacing(10)
        cover = QFrame()
        cover.setObjectName("CoverPlaceholder")
        cover.setFixedHeight(190)
        cover_layout = QVBoxLayout(cover)
        cover_layout.setContentsMargins(0, 0, 0, 0)
        self.cover_image = QLabel("ADOFAI\nA Dance of Fire and Ice")
        self.cover_image.setObjectName("CoverPreview")
        self.cover_image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cover_image.setMinimumHeight(190)
        self.cover_image.setWordWrap(True)
        # 与 CoverPicker 同理：忽略 pixmap 的 sizeHint，避免 resize → 重新
        # setPixmap → 撑大布局 → 再 resize 的正反馈。
        self.cover_image.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored
        )
        self._apply_cover_style()
        cover_layout.addWidget(self.cover_image)
        shell_layout.addWidget(cover)
        self.preview_title = _label("标题会显示在这里", "CardTitle")
        self.preview_title.setWordWrap(True)
        shell_layout.addWidget(self.preview_title)
        self.preview_meta = _label("你的账号 · 刚刚 · 单机游戏", "Faint")
        shell_layout.addWidget(self.preview_meta)
        self.preview_desc = _label("", "Muted")
        self.preview_desc.setWordWrap(True)
        shell_layout.addWidget(self.preview_desc)
        self.preview_tags = FlowLayout(h_spacing=6, v_spacing=6)
        self.preview_tags.setSpacing(6)
        shell_layout.addLayout(self.preview_tags)
        left.addWidget(shell)
        left.addStretch(1)
        columns.addLayout(left, 3)

        right = QVBoxLayout()
        right.addWidget(_label("TUF 提交字段", "CardTitle"))
        tuf_card = QFrame()
        tuf_card.setObjectName("PreviewShell")
        self.tuf_form = QFormLayout(tuf_card)
        self.tuf_form.setContentsMargins(16, 14, 16, 14)
        self.tuf_form.setHorizontalSpacing(16)
        self.tuf_form.setVerticalSpacing(9)
        self.tuf_values: dict[str, QLabel] = {}
        for key, label_text in [
            ("level", "关卡"),
            ("accuracy", "精准度"),
            ("judgements", "判定"),
            ("speed", "速度"),
            ("feeling", "体感难度"),
            ("video", "视频链接"),
            ("bvid", "BV 号"),
        ]:
            value = _label("-", "Value")
            value.setWordWrap(True)
            self.tuf_values[key] = value
            self.tuf_form.addRow(_label(label_text, "Muted"), value)
        right.addWidget(tuf_card)
        self.tuf_hint = _label("取得 B 站 BV 号后，点击「提交 TUF 记录」提交。", "Faint")
        self.tuf_hint.setWordWrap(True)
        right.addWidget(self.tuf_hint)
        right.addStretch(1)
        columns.addLayout(right, 2)

    def _apply_cover_style(self) -> None:
        # 颜色交给 QSS 的 QLabel#CoverPreview（ink_muted），深浅主题都可读；
        # 这里只固定封面占位文字的字号。
        self.cover_image.setStyleSheet("font-size: 26px;")

    def refresh_theme(self) -> None:
        self._apply_cover_style()
        self.cover_image.update()

    def refresh(self, draft: Draft, publish_mode: str = "dual") -> None:
        self._last_draft = draft
        accuracy = format_accuracy(draft.judgements)
        level = draft.level
        bili_only = publish_mode == "bili_only"
        self.tuf_hint.setText(
            "当前为仅 B 站模式：本次不会提交 TUF 记录。"
            if bili_only
            else "取得 B 站 BV 号后，点击「提交 TUF 记录」提交。"
        )
        self._render_cover(draft)
        self.preview_title.setText(draft.title or "（还没有标题）")
        self.preview_meta.setText(f"你的账号 · 刚刚 · {draft.partition}")
        self.preview_desc.setText(draft.description or "（还没有简介）")
        while self.preview_tags.count():
            item = self.preview_tags.takeAt(0)
            if item.widget():
                # deleteLater 要等事件循环释放；先隐藏，避免旧标签以默认的
                # 640×480 几何叠在整块预览上，连续切页截图时尤其明显。
                item.widget().hide()
                item.widget().deleteLater()
        for tag in draft.tags[:8]:
            self.preview_tags.addWidget(chip(tag))
        self.preview_tags.invalidate()
        self.preview_tags.parentWidget().layout().invalidate()

        self.tuf_values["level"].setText(
            f"{level.song} / {level.difficulty} / {level.charter}" if level else "-"
        )
        self.tuf_values["accuracy"].setText(accuracy)
        self.tuf_values["judgements"].setText(
            " · ".join(
                f"{label} {draft.judgements.get(key, 0)}"
                for key, label, _weight in JUDGEMENT_FIELDS
                if draft.judgements.get(key, 0)
            )
            or "全 0"
        )
        self.tuf_values["speed"].setText(f"{draft.speed:g}")
        self.tuf_values["feeling"].setText(draft.feeling_rating or "-")
        self.tuf_values["video"].setText(
            f"https://www.bilibili.com/video/{draft.bvid}" if draft.bvid else "发布 B 站后自动填入"
        )
        self.tuf_values["bvid"].setText(draft.bvid or "待获取")

    def _render_cover(self, draft: Draft) -> None:
        # 与 CoverPicker 同理：resizeEvent 里 setPixmap 会再触发布局，重入直接返回。
        if self._rendering_cover:
            return
        self._rendering_cover = True
        try:
            cover_path = str(draft.cover_path or "")
            # 同一路径只解码一次；窗口拖动时 resizeEvent 很密集，读盘解码很贵。
            if cover_path != self._cover_cache_path or self._cover_cache_pixmap is None:
                self._cover_cache_path = cover_path
                self._cover_cache_pixmap = (
                    QPixmap(cover_path)
                    if cover_path and Path(cover_path).is_file()
                    else QPixmap()
                )
            cover_pixmap = self._cover_cache_pixmap
            if not cover_pixmap.isNull():
                target_w = max(1, self.cover_image.width())
                target_h = max(1, self.cover_image.height())
                scaled = cover_pixmap.scaled(
                    target_w,
                    target_h,
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                )
                x = max(0, (scaled.width() - target_w) // 2)
                y = max(0, (scaled.height() - target_h) // 2)
                self.cover_image.setPixmap(scaled.copy(x, y, target_w, target_h))
                self.cover_image.setText("")
            else:
                self.cover_image.setPixmap(QPixmap())
                self.cover_image.setText("ADOFAI\nA Dance of Fire and Ice")
        finally:
            self._rendering_cover = False

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        self.columns.setDirection(QBoxLayout.Direction.TopToBottom if self.width() < 900 else QBoxLayout.Direction.LeftToRight)
        if self._last_draft is not None:
            self._render_cover(self._last_draft)


class PreviewPage(QWidget):
    editRequested = Signal()
    publishRequested = Signal()

    def __init__(self, settings: Settings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        content = QWidget()
        outer = QVBoxLayout(content)
        outer.setContentsMargins(28, 8, 28, 18)
        outer.setSpacing(14)
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setWidget(content)
        root.addWidget(area, 1)

        self.copy_preview = CopyPreview()
        outer.addWidget(self.copy_preview, 1)
        self.issue_list = IssueList()
        outer.addWidget(self.issue_list)

        button_row = QHBoxLayout()
        edit = QPushButton("返回修改")
        edit.clicked.connect(self.editRequested)
        self.publish_button = QPushButton("去发布")
        self.publish_button.setObjectName("PrimaryButton")
        self.publish_button.clicked.connect(self.publishRequested)
        button_row.addStretch(1)
        button_row.addWidget(edit)
        button_row.addWidget(self.publish_button)
        outer.addLayout(button_row)

    def refresh_theme(self) -> None:
        self.copy_preview.refresh_theme()

    def refresh(self, draft: Draft) -> None:
        mode = str(self.settings.get("publish_mode") or "dual")
        snapshot = Draft.from_dict(draft.to_dict())
        self.copy_preview.refresh(snapshot, mode)
        self.issue_list.set_issues(check_draft(snapshot, banned_words=self.settings.get("banned_words"), check_video_file=True, publish_mode=mode))


class PublishPanel(QWidget):
    uploadRequested = Signal()
    tufRequested = Signal()
    openBiliRequested = Signal()
    bvidCommitted = Signal(str)
    manualDoneRequested = Signal()
    manualCancelRequested = Signal()
    reviewSyncRequested = Signal()

    def __init__(self, settings: Settings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(14)

        summary = Card("本次投稿", "")
        self.summary_grid = QGridLayout()
        self.summary_grid.setHorizontalSpacing(20)
        self.summary_grid.setVerticalSpacing(7)
        self.summary_values: dict[str, QLabel] = {}
        for index, (key, label_text) in enumerate(
            [
                ("song", "谱面"),
                ("difficulty", "难度"),
                ("accuracy", "精准度"),
                ("cover", "封面"),
                ("title", "标题"),
                ("tags", "标签"),
                ("partition", "分区"),
                ("declaration", "创作声明"),
            ]
        ):
            row = index // 2
            col = (index % 2) * 2
            self.summary_grid.addWidget(_label(label_text, "Muted"), row, col)
            value = _label("-", "Value")
            value.setWordWrap(True)
            self.summary_values[key] = value
            self.summary_grid.addWidget(value, row, col + 1)
        summary.body.addLayout(self.summary_grid)
        outer.addWidget(summary)

        self.action_card = Card(
            "执行发布",
            "确认内容后上传 B 站；双投模式拿到 BV 号后提交 TUF。",
        )
        self.mode_hint = _label("", "Faint")
        self.mode_hint.setWordWrap(True)
        self.action_card.body.addWidget(self.mode_hint)

        self.manual_box = QWidget()
        manual_layout = QVBoxLayout(self.manual_box)
        manual_layout.setContentsMargins(0, 0, 0, 0)
        manual_layout.setSpacing(8)
        self.manual_label = _label("", "Value")
        self.manual_label.setWordWrap(True)
        manual_layout.addWidget(self.manual_label)
        manual_buttons = FlowLayout(h_spacing=8, v_spacing=6)
        self.manual_done_button = QPushButton("我已完成")
        self.manual_done_button.setObjectName("PrimaryButton")
        self.manual_done_button.setToolTip("已经在浏览器里完成这一步，让工具继续")
        self.manual_done_button.clicked.connect(
            lambda: self.manualDoneRequested.emit()
        )
        self.manual_cancel_button = QPushButton("取消并关闭浏览器")
        self.manual_cancel_button.setObjectName("GhostButton")
        self.manual_cancel_button.setToolTip("取消这次上传并关闭工具打开的浏览器")
        self.manual_cancel_button.clicked.connect(
            lambda: self.manualCancelRequested.emit()
        )
        manual_buttons.addWidget(self.manual_done_button)
        manual_buttons.addWidget(self.manual_cancel_button)
        manual_layout.addLayout(manual_buttons)
        self.manual_box.setVisible(False)
        self.action_card.body.addWidget(self.manual_box)

        status_row = FlowLayout(h_spacing=8, v_spacing=6)
        self.bili_status = chip("B 站：等待上传", "warn")
        self.tuf_status = chip("TUF：等待 BV", "warn")
        self.review_chip = chip("审核：未同步")
        self.account_status = chip("登录态：未检查")
        status_row.addWidget(self.bili_status)
        status_row.addWidget(self.tuf_status)
        status_row.addWidget(self.review_chip)
        status_row.addWidget(self.account_status)
        self.action_card.body.addLayout(status_row)
        self.next_step_label = _label("", "CardHint")
        self.next_step_label.setWordWrap(True)
        self.action_card.body.addWidget(self.next_step_label)

        button_row = FlowLayout(h_spacing=8, v_spacing=6)
        self.upload_button = QPushButton("上传到 B 站")
        self.upload_button.setObjectName("PrimaryButton")
        self.upload_button.clicked.connect(self.uploadRequested)
        self.tuf_button = QPushButton("提交 TUF 记录")
        self.tuf_button.setObjectName("PrimaryButton")
        self.tuf_button.setEnabled(False)
        self.tuf_button.clicked.connect(self.tufRequested)
        open_button = QPushButton("打开 B 站投稿页")
        open_button.setObjectName("GhostButton")
        open_button.clicked.connect(self.openBiliRequested)
        self.review_refresh_button = QPushButton("刷新审核状态")
        self.review_refresh_button.setObjectName("GhostButton")
        self.review_refresh_button.setToolTip(
            "从 TUF 读取这条投稿的审核进度（待处理 / 已通过 / 未通过）"
        )
        self.review_refresh_button.setVisible(False)
        self.review_refresh_button.clicked.connect(self.reviewSyncRequested)
        button_row.addWidget(self.upload_button)
        button_row.addWidget(self.tuf_button)
        button_row.addWidget(self.review_refresh_button)
        button_row.addWidget(open_button)
        self.action_card.body.addLayout(button_row)

        bv_row = QHBoxLayout()
        bv_row.addWidget(_label("BV 号", "Muted"))
        self.bv_input = QLineEdit()
        self.bv_input.setPlaceholderText("如自动获取失败，可手动粘贴 BV 号后回车")
        self.bv_input.returnPressed.connect(self._commit_bv)
        self.bv_save = QPushButton("保存 BV")
        self.bv_save.clicked.connect(self._commit_bv)
        bv_row.addWidget(self.bv_input, 1)
        bv_row.addWidget(self.bv_save)
        self.action_card.body.addLayout(bv_row)
        self.bv_status = _label("", "StatusText")
        self.bv_status.setWordWrap(True)
        self.bv_status.hide()
        self.action_card.body.addWidget(self.bv_status)
        outer.addWidget(self.action_card)

        progress_card = Card("执行日志", "")
        self.stage_label = _label("等待开始", "CardHint")
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("Log")
        self.log_view.setReadOnly(True)
        self.log_view.setMinimumHeight(150)
        progress_card.body.addWidget(self.stage_label)
        progress_card.body.addWidget(self.progress)
        progress_card.body.addWidget(self.log_view, 1)
        outer.addWidget(progress_card)

        self._bvid = ""
        self._draft: Draft | None = None
        self._tuf_record_id = ""
        self._busy = False
        self._mode = "dual"
        self._apply_mode(str(settings.get("publish_mode") or "dual"))

    def _update_progress(self) -> None:
        if not hasattr(self, "next_step_label"):
            return
        draft = self._draft
        if draft is None:
            draft = Draft(
                bvid=self._bvid,
                tuf_record_id=self._tuf_record_id,
            )
        progress = publish_progress(draft, self._mode)
        prefix = "已完成：" if progress.done else "下一步："
        self.next_step_label.setText(f"{prefix}{progress.next_action}。{progress.detail}")
        set_tone(self.next_step_label, "ok" if progress.done else "warn")

    def publish_mode(self) -> str:
        return self._mode

    def set_publish_mode(self, mode: str) -> None:
        self._apply_mode(mode)

    def _apply_mode(self, mode: str) -> None:
        self._mode = "bili_only" if mode == "bili_only" else "dual"
        bili_only = self._mode == "bili_only"
        self.mode_hint.setText(
            "仅 B 站模式：本次不写 TUF 记录，也不校验判定与物量。"
            if bili_only
            else "双投模式：先上传 B 站，拿到 BV 号后再提交 TUF。"
        )
        self.upload_button.setText("仅上传到 B 站" if bili_only else "上传到 B 站")
        self.tuf_button.setVisible(not bili_only)
        if bili_only:
            self.tuf_status.setText("TUF：本次跳过")
            self.tuf_status.setObjectName("Chip")
        elif self._draft is not None and self._draft.tuf_record_id:
            self.tuf_status.setText(f"TUF：已提交 {self._draft.tuf_record_id}".strip())
            self.tuf_status.setObjectName("ChipOk")
        else:
            self.tuf_status.setText("TUF：等待 BV")
            self.tuf_status.setObjectName("ChipWarn")
        self._repolish(self.tuf_status)
        self.set_bvid(self._bvid)

    def set_draft(self, draft: Draft) -> None:
        self._draft = draft
        self.refresh_summary(draft)
        self._tuf_record_id = str(draft.tuf_record_id or "")
        self.set_review(draft.review_status, draft.review_checked_at, draft.review_message)
        self.set_bvid(draft.bvid)

    def refresh_summary(self, draft: Draft) -> None:
        level = draft.level
        self.summary_values["song"].setText(level.song if level else "-")
        self.summary_values["difficulty"].setText(level.difficulty if level else "-")
        self.summary_values["accuracy"].setText(format_accuracy(draft.judgements))
        cover_name = (
            Path(draft.cover_path).name
            if draft.cover_path and Path(draft.cover_path).is_file()
            else "未选择（B 站自动）"
        )
        if draft.cover_path_43 and Path(draft.cover_path_43).is_file():
            cover_name += " + 4:3 副图"
        self.summary_values["cover"].setText(cover_name)
        self.summary_values["title"].setText(draft.title or "-")
        self.summary_values["tags"].setText(" / ".join(draft.tags) or "-")
        self.summary_values["partition"].setText(draft.partition)
        self.summary_values["declaration"].setText(draft.creative_declaration or "内容无需标注")

    def set_bvid(self, bvid: str) -> None:
        self._bvid = bvid or ""
        if self._draft is not None:
            self._draft.bvid = self._bvid
        self.bv_input.setText(self._bvid)
        if self._bvid:
            self.bili_status.setText(f"B 站：{self._bvid}")
            self.bili_status.setObjectName("ChipOk")
        else:
            self.bili_status.setText("B 站：等待上传")
            self.bili_status.setObjectName("ChipWarn")
        self.tuf_button.setEnabled(
            not self._busy and bool(self._bvid) and self._mode == "dual"
        )
        self._repolish(self.bili_status)
        self._update_progress()

    def set_tuf_ok(self, record_id: str = "") -> None:
        self.tuf_status.setText(f"TUF：已提交 {record_id}".strip())
        self.tuf_status.setObjectName("ChipOk")
        self._repolish(self.tuf_status)
        if record_id:
            self._tuf_record_id = str(record_id)
            if self._draft is not None:
                self._draft.tuf_record_id = self._tuf_record_id
        self._update_review_visibility()
        self._update_progress()

    def set_review(
        self, status: str, checked_at: str = "", message: str = ""
    ) -> None:
        """刷新审核 chip：待处理黄、已通过绿、未通过红。"""

        text = review_text(status)
        self.review_chip.setText(f"审核：{text}" if text else "审核：未同步")
        normalized = normalize_review_status(status) if status else ""
        object_name = REVIEW_CHIP_OBJECTS.get(normalized, "Chip") if status else "Chip"
        self.review_chip.setObjectName(object_name)
        tips: list[str] = []
        if checked_at:
            tips.append(f"上次同步：{checked_at}")
        if message:
            tips.append(f"审核说明：{message}")
        self.review_chip.setToolTip("\n".join(tips) or "还没有同步过审核状态")
        self._repolish(self.review_chip)
        if self._draft is not None:
            self._draft.review_status = status or ""
        self._update_review_visibility()
        self._update_progress()

    def _update_review_visibility(self) -> None:
        self.review_refresh_button.setVisible(bool(self._tuf_record_id))

    def set_accounts(self, bili: bool, tuf: bool, tuf_error: str = "") -> None:
        if bili and tuf:
            self.account_status.setText("登录态：双站已登录")
            self.account_status.setObjectName("ChipOk")
        elif tuf_error and not tuf:
            # TUF 暂时不可用：不显示「未登录」，避免误导用户重新登录。
            prefix = "B 站已登录 · " if bili else ""
            self.account_status.setText(f"登录态：{prefix}TUF 服务暂不可用")
            self.account_status.setObjectName("ChipWarn")
        elif bili or tuf:
            self.account_status.setText(f"登录态：{'B 站' if bili else ''}{' / ' if bili and tuf else ''}{'TUF' if tuf else ''}已登录")
            self.account_status.setObjectName("ChipWarn")
        else:
            self.account_status.setText("登录态：未登录")
            self.account_status.setObjectName("ChipBad")
        self._repolish(self.account_status)

    def set_busy(self, busy: bool, kind: str = "") -> None:
        self._busy = busy
        self.upload_button.setEnabled(not busy)
        self.tuf_button.setEnabled(
            not busy and bool(self._bvid) and self._mode == "dual"
        )
        if busy:
            self.stage_label.setText(f"正在{kind}…")
            self.next_step_label.setText(f"当前：正在{kind}…")
            set_tone(self.next_step_label, "warn")
        else:
            self.stage_label.setText("就绪")
            self.clear_manual_pending()
            self._update_progress()

    def set_manual_pending(self, message: str) -> None:
        """后台把某一步交给浏览器里的用户：显示提示与「我已完成 / 取消」。"""

        self.manual_label.setText(message)
        self.manual_done_button.setVisible(True)
        self.manual_done_button.setEnabled(True)
        self.manual_cancel_button.setEnabled(True)
        self.manual_box.setVisible(True)
        self.stage_label.setText("等待你在浏览器里完成（完成后点「我已完成」）")

    def set_login_pending(self, message: str) -> None:
        self.manual_label.setText(message)
        self.manual_done_button.setVisible(False)
        self.manual_cancel_button.setEnabled(True)
        self.manual_box.setVisible(True)
        self.stage_label.setText("等待 B 站登录")

    def set_manual_accepted(self) -> None:
        self.manual_done_button.setEnabled(False)
        self.manual_label.setText("已收到「我已完成」，工具继续执行…")
        self.stage_label.setText("正在继续…")

    def set_manual_cancelling(self) -> None:
        self.manual_done_button.setEnabled(False)
        self.manual_cancel_button.setEnabled(False)
        self.manual_label.setText("正在取消并关闭浏览器…")
        self.stage_label.setText("正在取消…")

    def clear_manual_pending(self) -> None:
        self.manual_box.setVisible(False)
        self.manual_label.setText("")

    def set_progress(self, value: int) -> None:
        self.progress.setValue(max(0, min(100, value)))

    def set_stage(self, text: str) -> None:
        self.stage_label.setText(text)

    def append_log(self, text: str) -> None:
        self.log_view.appendPlainText(text)
        scrollbar = self.log_view.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def clear_log(self) -> None:
        self.log_view.clear()
        self.progress.setValue(0)

    def _commit_bv(self) -> None:
        value = self.bv_input.text().strip()
        if not value:
            self.bv_status.setText("先填写 BV 号，或粘贴 B 站视频链接。")
            set_tone(self.bv_status, "warn")
            self.bv_status.show()
            self.bv_input.setFocus()
            return
        import re

        match = re.search(r"BV[0-9A-Za-z]{10}", value)
        if match is None:
            self.bv_status.setText("BV 号格式不正确：请填写形如 BV1xx411c7mD 的 BV 号，或粘贴 B 站视频链接。")
            set_tone(self.bv_status, "bad")
            self.bv_status.show()
            self.bv_input.setFocus()
            self.bv_input.selectAll()
            return
        bvid = match.group(0)
        self.bv_status.hide()
        self.set_bvid(bvid)
        if self._draft is not None:
            self._draft.bvid = bvid
        self.append_log(f"已填写 BV 号：{bvid}")
        self.bvidCommitted.emit(bvid)

    def _repolish(self, widget: QWidget) -> None:
        widget.style().unpolish(widget)
        widget.style().polish(widget)


class HistoryPage(QWidget):
    loadRequested = Signal(dict)
    deleteRequested = Signal(str)
    refreshRequested = Signal()
    clearRequested = Signal()
    reviewSyncRequested = Signal()
    tufListRequested = Signal()

    #: 状态下拉的 (值, 文案) —— 文案与 ``_status_text()`` 一致。
    STATUS_FILTERS: tuple[tuple[str, str], ...] = (
        ("draft", "草稿"),
        ("bili_only", "仅 B 站"),
        ("bili_uploaded", "已上 B 站"),
        ("submitted", "已双投"),
        ("failed", "失败"),
    )
    #: 审核下拉的取值 —— 文案走 ``review_text()``，与表格「审核」列一致。
    REVIEW_FILTERS: tuple[str, ...] = ("pending", "approved", "declined")

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._records: list[dict[str, Any]] = []
        self._filtered_records: list[dict[str, Any]] = []
        self._details_dialog: QDialog | None = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 8, 28, 18)
        outer.setSpacing(12)
        toolbar = FlowLayout(h_spacing=8, v_spacing=6)
        self.count_label = _label("0 条记录", "Muted")
        toolbar.addWidget(self.count_label)
        self.review_sync_button = QPushButton("同步审核状态")
        self.review_sync_button.setToolTip(
            "从 TUF 读取已投稿记录的审核进度（待处理 / 已通过 / 未通过）"
        )
        self.review_sync_button.clicked.connect(self.reviewSyncRequested)
        self.tuf_list_button = QPushButton("查看 TUF 投稿记录")
        self.tuf_list_button.setToolTip(
            "只读列出 TUF 服务器上当前账号的 pass 投稿，不依赖本地记录"
        )
        self.tuf_list_button.clicked.connect(self.tufListRequested)
        refresh = QPushButton("刷新")
        refresh.clicked.connect(self.refreshRequested)
        load = QPushButton("载入选中")
        load.setObjectName("PrimaryButton")
        load.clicked.connect(self._load_selected)
        delete = QPushButton("删除选中")
        delete.setObjectName("DangerButton")
        delete.clicked.connect(self._delete_selected)
        clear = QPushButton("清空")
        clear.setObjectName("DangerButton")
        clear.clicked.connect(self._clear)
        toolbar.addWidget(self.review_sync_button)
        toolbar.addWidget(self.tuf_list_button)
        toolbar.addWidget(refresh)
        self.show_details_button = QPushButton("查看详情")
        self.show_details_button.clicked.connect(self.show_selected_details)
        toolbar.addWidget(self.show_details_button)
        toolbar.addWidget(load)
        toolbar.addWidget(delete)
        toolbar.addWidget(clear)
        outer.addLayout(toolbar)

        filter_row = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.filter_row = filter_row
        filter_row.setSpacing(8)
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("搜索曲名 / 标题 / BV 号 / TUF 编号")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setToolTip("输入关键字即时过滤下面的记录")
        self.status_combo = ChoiceCombo()
        self.status_combo.setToolTip("按投稿状态筛选")
        self.status_combo.addItem("全部状态", "")
        for value, text in self.STATUS_FILTERS:
            self.status_combo.addItem(text, value)
        self.review_combo = ChoiceCombo()
        self.review_combo.setToolTip("按 TUF 审核状态筛选")
        self.review_combo.addItem("全部审核", "")
        for value in self.REVIEW_FILTERS:
            self.review_combo.addItem(review_text(value), value)
        filter_row.addWidget(self.search_input, 1)
        filter_row.addWidget(self.status_combo)
        filter_row.addWidget(self.review_combo)
        outer.addLayout(filter_row)

        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels(
            ["时间", "谱面", "难度", "精准度", "BV 号", "TUF", "状态", "审核"]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        # All columns stay interactive. Do not combine last-section stretching
        # with content resizing: the next drag would reapply stretch and make
        # the review column jump. Set sensible widths once, not on each render.
        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setMinimumSectionSize(56)
        header.setMaximumSectionSize(480)
        metrics = self.table.fontMetrics()
        widths = (
            metrics.horizontalAdvance("2026-11-30 11:16") + 24,
            260,
            64,
            88,
            metrics.horizontalAdvance("BV1xx411c7mD") + 24,
            56,
            metrics.horizontalAdvance("已上 B 站") + 24,
            metrics.horizontalAdvance("未通过") + 24,
        )
        for column, width in enumerate(widths):
            header.resizeSection(column, width)
        header.setToolTip("拖动列边界调整宽度（56–480）；放不下时可使用底部横向滚动条")
        self.table.setHorizontalScrollMode(QTableWidget.ScrollMode.ScrollPerPixel)
        self.table.setToolTip("右键：载入到工作台、复制 BV 号、打开 B 站视频或删除记录")
        self.table.doubleClicked.connect(lambda _: self.show_selected_details())
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        self.table.installEventFilter(self)
        self.table.itemSelectionChanged.connect(self._refresh_details)
        self.history_columns = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.history_columns.setSpacing(14)
        self.history_columns.addWidget(self.table, 3)
        self.detail_card = Card("投稿详情", "选中一条记录可查看详情并载入工作台。")
        self.detail_text = QPlainTextEdit()
        self.detail_text.setReadOnly(True)
        self.detail_text.setMinimumWidth(0)
        self.detail_text.setMinimumHeight(130)
        self.detail_card.body.addWidget(self.detail_text)
        self.detail_load_button = QPushButton("载入到工作台")
        self.detail_load_button.setObjectName("PrimaryButton")
        self.detail_load_button.clicked.connect(self._load_selected)
        self.detail_card.body.addWidget(self.detail_load_button)
        self.history_columns.addWidget(self.detail_card, 2)
        outer.addLayout(self.history_columns, 1)
        self.failure_label = _label("", "StatusText")
        self.failure_label.setWordWrap(True)
        self.failure_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.failure_label.hide()
        outer.addWidget(self.failure_label)
        self._refresh_details()

        self.empty_label = _label("还没有投稿记录。完成一次双投后会出现在这里。", "Muted")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        outer.addWidget(self.empty_label)

        self.search_input.textChanged.connect(lambda _text: self._apply_filters())
        self.status_combo.currentIndexChanged.connect(
            lambda _index: self._apply_filters()
        )
        self.review_combo.currentIndexChanged.connect(
            lambda _index: self._apply_filters()
        )
        self._adapt_history_layout()

    def set_records(self, records: list[dict[str, Any]]) -> None:
        self._records = list(records)
        self._apply_filters()

    def remember(self, records: list[dict[str, Any]]) -> None:
        self._records = list(records)

    # -- 过滤与渲染 ---------------------------------------------------------

    def _matches_query(self, record: dict[str, Any], query: str) -> bool:
        haystack = " ".join(
            str(record.get(key) or "")
            for key in ("song", "title", "bvid", "tuf_record_id", "tuf_id")
        ).lower()
        return query in haystack

    def _apply_filters(self) -> None:
        """按搜索框 / 状态 / 审核过滤，只重建表格，不动完整 ``_records``。"""

        query = self.search_input.text().strip().lower()
        status = self.status_combo.currentData() or ""
        review = self.review_combo.currentData() or ""
        filtered: list[dict[str, Any]] = []
        for record in self._records:
            if query and not self._matches_query(record, query):
                continue
            if status and (record.get("status") or "") != status:
                continue
            if review and normalize_review_status(record.get("review_status")) != review:
                continue
            filtered.append(record)
        self._filtered_records = filtered
        self._render_rows(filtered)
        total = len(self._records)
        self.count_label.setText(f"{len(filtered)} / {total} 条记录")
        if filtered:
            self.empty_label.setVisible(False)
            self.table.setVisible(True)
            self._adapt_history_layout()
            return
        self.table.setVisible(False)
        self.empty_label.setText(
            "没有符合筛选条件的记录。"
            if total
            else "还没有投稿记录。完成一次双投后会出现在这里。"
        )
        self.empty_label.setVisible(True)
        self._adapt_history_layout()

    def _render_rows(self, records: list[dict[str, Any]]) -> None:
        selected_id = self._selected_id()
        self.table.setRowCount(0)
        for record in records:
            row = self.table.rowCount()
            self.table.insertRow(row)
            values = [
                str(record.get("created_at", ""))[:16].replace("T", " "),
                record.get("song") or record.get("title") or "-",
                record.get("difficulty") or "-",
                record.get("accuracy") or "-",
                record.get("bvid") or "-",
                "是" if record.get("tuf_record_id") else "-",
                _status_text(record.get("status")),
                review_text(record.get("review_status")) or "-",
            ]
            for column, text in enumerate(values):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, record.get("id"))
                self.table.setItem(row, column, item)
            status_item = self.table.item(row, 6)
            if status_item is not None:
                status_item.setData(
                    Qt.ItemDataRole.UserRole, str(record.get("status") or "")
                )
            review_item = self.table.item(row, 7)
            if review_item is not None:
                review_item.setData(
                    Qt.ItemDataRole.UserRole,
                    normalize_review_status(record.get("review_status")),
                )
        self._apply_cell_colors()
        if records:
            selected_row = next((i for i, record in enumerate(records) if str(record.get("id") or "") == selected_id), 0)
            self.table.selectRow(selected_row)
        self._refresh_details()

    def eventFilter(self, watched, event) -> bool:
        if watched is self.table and event.type() == QEvent.Type.KeyPress and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.show_selected_details()
            return True
        return super().eventFilter(watched, event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "history_columns"):
            self._adapt_history_layout()

    def _adapt_history_layout(self) -> None:
        compact = self.width() < 900
        self.filter_row.setDirection(QBoxLayout.Direction.TopToBottom if compact else QBoxLayout.Direction.LeftToRight)
        self.detail_card.setVisible(not compact and bool(self._filtered_records))

    def show_selected_details(self, _checked: bool = False) -> QDialog | None:
        if self._record_at(self.table.currentRow()) is None:
            return None
        if self._details_dialog is not None:
            self._details_dialog.raise_()
            self._details_dialog.activateWindow()
            return self._details_dialog
        dialog = QDialog(self)
        dialog.setWindowTitle("投稿详情")
        dialog.resize(min(680, max(360, self.width() - 48)), min(620, max(360, self.height() - 48)))
        layout = QVBoxLayout(dialog)
        text = QPlainTextEdit(self.detail_text.toPlainText())
        text.setReadOnly(True)
        text.setObjectName("HistoryDetailText")
        layout.addWidget(text, 1)
        actions = FlowLayout(h_spacing=8, v_spacing=6)
        load_button = QPushButton("载入到工作台")
        load_button.setObjectName("PrimaryButton")
        load_button.setAutoDefault(False)
        load_button.clicked.connect(self._load_selected)
        load_button.clicked.connect(dialog.accept)
        actions.addWidget(load_button)
        close_button = QPushButton("关闭")
        close_button.setAutoDefault(False)
        close_button.clicked.connect(dialog.reject)
        actions.addWidget(close_button)
        layout.addLayout(actions)
        self._details_dialog = dialog
        dialog.finished.connect(lambda _result: setattr(self, "_details_dialog", None))
        dialog.finished.connect(dialog.deleteLater)
        dialog.open()
        return dialog

    def set_error(self, message: str) -> None:
        """持久保留失败原因；Toast 可另行提醒。空消息清除提示。"""
        self.failure_label.setText(str(message or ""))
        self.failure_label.setVisible(bool(message))
        set_tone(self.failure_label, "bad" if message else None)

    def _refresh_details(self) -> None:
        record = self._record_at(self.table.currentRow())
        if not hasattr(self, "detail_text"):
            return
        self.detail_load_button.setEnabled(record is not None)
        self.show_details_button.setEnabled(record is not None)
        if record is None:
            self.detail_text.setPlainText("选中记录后可查看谱面、投稿状态与失败原因。")
            return
        fields = (
            ("标题", record.get("title") or record.get("song")),
            ("谱面", record.get("song")),
            ("难度", record.get("difficulty")),
            ("精准度", record.get("accuracy")),
            ("BV 号", record.get("bvid")),
            ("TUF 编号", record.get("tuf_id")),
            ("投稿状态", _status_text(record.get("status"))),
            ("审核状态", review_text(record.get("review_status"))),
            ("审核说明", record.get("review_message")),
            ("失败原因", record.get("last_error") or record.get("error")),
            ("时间", str(record.get("created_at") or "").replace("T", " ")),
        )
        self.detail_text.setPlainText("\n\n".join(f"{label}：{value}" for label, value in fields if value not in (None, "")))

    @staticmethod
    def _set_item_color(item: QTableWidgetItem, color: QColor | None) -> None:
        if color is None:
            item.setData(Qt.ItemDataRole.ForegroundRole, None)
        else:
            item.setForeground(color)

    def _apply_cell_colors(self) -> None:
        """给「审核」「状态」列上主题语义色；未同步 / 正常状态保持默认色。"""

        colors = palette(active_theme())
        success = QColor(colors["success"])
        warning = QColor(colors["warning"])
        danger = QColor(colors["danger"])
        review_colors = {
            "pending": warning,
            "approved": success,
            "declined": danger,
        }
        for row in range(self.table.rowCount()):
            status_item = self.table.item(row, 6)
            if status_item is not None:
                failed = status_item.data(Qt.ItemDataRole.UserRole) == "failed"
                self._set_item_color(status_item, danger if failed else None)
            review_item = self.table.item(row, 7)
            if review_item is not None:
                state = review_item.data(Qt.ItemDataRole.UserRole)
                self._set_item_color(review_item, review_colors.get(state))

    def refresh_theme(self) -> None:
        """主题切换后重新取语义色。"""

        self._apply_cell_colors()

    # -- 选中 / 右键菜单 ----------------------------------------------------

    def _record_at(self, row: int) -> dict[str, Any] | None:
        if 0 <= row < len(self._filtered_records):
            return self._filtered_records[row]
        return None

    def _selected_id(self) -> str:
        row = self.table.currentRow()
        if row < 0:
            return ""
        item = self.table.item(row, 0)
        return str(item.data(Qt.ItemDataRole.UserRole) or "") if item else ""

    def _load_selected(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            return
        record_id = self._selected_id()
        for item in self._records:
            if item.get("id") == record_id:
                self.loadRequested.emit(item)
                return

    def _delete_selected(self) -> None:
        record_id = self._selected_id()
        if not record_id:
            return
        if QMessageBox.question(self, "删除记录", "确定删除这条历史记录？") == QMessageBox.StandardButton.Yes:
            self.deleteRequested.emit(record_id)

    def _clear(self) -> None:
        if QMessageBox.question(self, "清空历史", "确定清空全部历史记录？此操作不可撤销。") == QMessageBox.StandardButton.Yes:
            self.clearRequested.emit()

    def _copy_bvid(self, bvid: str) -> None:
        if bvid:
            QGuiApplication.clipboard().setText(bvid)

    def _open_bilibili(self, bvid: str) -> None:
        if bvid:
            QDesktopServices.openUrl(QUrl(f"https://www.bilibili.com/video/{bvid}"))

    def _build_row_menu(self, row: int) -> QMenu:
        """构造某一行记录的右键菜单（测试直接调用，不弹出）。"""

        record = self._record_at(row) or {}
        bvid = str(record.get("bvid") or "").strip()
        menu = QMenu(self)
        load_action = menu.addAction("载入到工作台")
        load_action.triggered.connect(lambda: self.loadRequested.emit(record))
        copy_action = menu.addAction("复制 BV 号")
        copy_action.setEnabled(bool(bvid))
        copy_action.triggered.connect(lambda: self._copy_bvid(bvid))
        open_action = menu.addAction("打开 B 站视频页")
        open_action.setEnabled(bool(bvid))
        open_action.triggered.connect(lambda: self._open_bilibili(bvid))
        menu.addSeparator()
        delete_action = menu.addAction("删除记录")
        delete_action.triggered.connect(self._delete_selected)
        return menu

    def _show_context_menu(self, pos: Any) -> None:
        row = self.table.indexAt(pos).row()
        if row < 0:
            return
        self.table.selectRow(row)
        menu = self._build_row_menu(row)
        try:
            menu.exec(self.table.viewport().mapToGlobal(pos))
        finally:
            menu.deleteLater()


def _review_time_text(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return "-"
    text = text.replace("T", " ").replace("Z", "")
    return text[:16]


def _status_counts(
    items: list[dict[str, Any]], raw_counts: Any = None
) -> dict[str, int]:
    counts = {"pending": 0, "approved": 0, "declined": 0}
    if isinstance(raw_counts, dict) and any(key in raw_counts for key in counts):
        for key in counts:
            try:
                counts[key] = int(raw_counts.get(key) or 0)
            except (TypeError, ValueError):
                counts[key] = 0
        return counts
    for item in items:
        status = normalize_review_status(item.get("status"))
        if status in counts:
            counts[status] += 1
    return counts


def _field_name_text(names: Any, limit: int = 12) -> str:
    if not isinstance(names, (list, tuple)) or not names:
        return "-"
    return ", ".join(str(name) for name in names[:limit])


def _diagnostics_text(diagnostics: Any) -> str:
    """只展示字段名，不展示任何字段值。"""

    if not isinstance(diagnostics, list):
        return ""
    for diag in diagnostics:
        if not isinstance(diag, dict):
            continue
        missing = "、".join(str(item) for item in (diag.get("missing") or [])) or "-"
        return (
            f"字段诊断：缺少 {missing}；"
            f"顶层字段：{_field_name_text(diag.get('top'))}；"
            f"pass 字段：{_field_name_text(diag.get('pass'))}；"
            f"level 字段：{_field_name_text(diag.get('level'))}；"
            f"extra 字段：{_field_name_text(diag.get('extra'))}"
        )
    return ""


class TufSubmissionListDialog(QDialog):
    """只读展示 TUF 服务器上当前账号的 pass 投稿，不写任何本地记录。"""

    refreshRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("TUF 投稿记录（只读）")
        self.resize(920, 540)
        self._items: list[dict[str, Any]] = []
        self._urls: list[str] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)
        self.status_label = _label("正在读取 TUF 投稿记录…", "Muted")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            [
                "记录编号",
                "谱面编号",
                "曲名 · 艺术家 · 难度",
                "审核状态",
                "提交时间",
                "视频链接",
            ]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setToolTip("双击行可打开视频；链接列可用「复制链接」")
        self.table.doubleClicked.connect(self._open_row)
        self.table.setVisible(False)
        layout.addWidget(self.table, 1)

        self.footer = _label("", "Muted")
        self.footer.setWordWrap(True)
        layout.addWidget(self.footer)

        buttons = QHBoxLayout()
        self.refresh_button = QPushButton("重新读取")
        self.refresh_button.setToolTip("再次从 TUF 读取投稿列表")
        self.refresh_button.clicked.connect(self.refreshRequested)
        self.copy_button = QPushButton("复制链接")
        self.copy_button.setToolTip("复制选中行的视频链接")
        self.copy_button.clicked.connect(self._copy_link)
        close_button = QPushButton("关闭")
        close_button.clicked.connect(self.reject)
        buttons.addWidget(self.refresh_button)
        buttons.addWidget(self.copy_button)
        buttons.addStretch(1)
        buttons.addWidget(close_button)
        layout.addLayout(buttons)

    def set_loading(self) -> None:
        self.status_label.setText("正在读取 TUF 投稿记录…")
        self.table.setRowCount(0)
        self.table.setVisible(False)
        self.footer.setText("")
        self._items = []
        self._urls = []

    def set_failed(self, message: str) -> None:
        self.status_label.setText(message or "读取 TUF 投稿记录失败")
        self.table.setRowCount(0)
        self.table.setVisible(False)
        self.footer.setText("")

    def set_result(
        self,
        data: dict[str, Any],
        local_ids: set[str] | None = None,
    ) -> None:
        """data 为 TufSubmissionListWorker.finished 的结构。"""

        items = [item for item in (data.get("items") or []) if isinstance(item, dict)]
        failed = int(data.get("failed") or 0)
        message = str(data.get("message") or "")
        if data.get("auth_error") or data.get("retryable"):
            self.set_failed(message or "TUF 未登录，请先登录后再查看投稿记录")
            return

        self._items = items
        self._urls = []
        local_ids = local_ids or set()
        counts = _status_counts(items, data.get("counts"))
        counts_text = (
            f"（待处理 {counts['pending']} / 已通过 {counts['approved']} / "
            f"未通过 {counts['declined']}）"
        )
        diagnostic_text = _diagnostics_text(data.get("diagnostics"))
        if not items:
            self.status_label.setText(message or "TUF 上还没有 pass 投稿记录。")
            self.table.setRowCount(0)
            self.table.setVisible(False)
            footer = f"共 0 条{counts_text}，读取失败 {failed} 条"
            if diagnostic_text:
                footer += f"\n{diagnostic_text}"
            self.footer.setText(footer)
            return

        note = "以下是 TUF 服务器上当前账号的 pass 投稿（只读，不修改本地记录）。"
        if failed:
            note += " 部分页读取失败，列表可能不完整。"
        if message:
            note += f"\n{message}"
        self.status_label.setText(note)

        self.table.setRowCount(0)
        for item in items:
            row = self.table.rowCount()
            self.table.insertRow(row)
            pass_id = str(item.get("pass_id") or "").strip()
            submission_id = str(
                item.get("submission_id") or item.get("id") or ""
            ).strip()
            record_id = pass_id or submission_id or "-"
            local = bool(
                (pass_id and pass_id in local_ids)
                or (submission_id and submission_id in local_ids)
            )
            if local and record_id != "-":
                record_id = f"{record_id}（本地已有）"
            song = str(item.get("song") or item.get("title") or "").strip()
            artist = str(item.get("artist") or "").strip()
            difficulty = str(item.get("difficulty") or "").strip()
            song_text = (
                " · ".join(part for part in (song, artist, difficulty) if part)
                or "-"
            )
            link = str(item.get("video_link") or "").strip()
            if not link:
                bvid = str(item.get("bvid") or "").strip()
                link = f"https://www.bilibili.com/video/{bvid}" if bvid else ""
            self._urls.append(link)
            values = [
                record_id,
                str(item.get("level_id") or "").strip() or "-",
                song_text,
                review_text(item.get("status")) or "未知",
                _review_time_text(item.get("created_at")),
                link or "-",
            ]
            for column, text in enumerate(values):
                cell = QTableWidgetItem(text)
                if column == 0 and submission_id and submission_id != pass_id:
                    cell.setToolTip(f"submission id：{submission_id}")
                if column == 5 and link:
                    cell.setToolTip(link)
                self.table.setItem(row, column, cell)
        self.table.resizeColumnsToContents()
        self.table.setVisible(True)
        total = int(data.get("total") or len(items))
        footer = f"共 {total} 条{counts_text}，读取失败 {failed} 条"
        if diagnostic_text:
            footer += f"\n{diagnostic_text}"
        self.footer.setText(footer)

    def _open_row(self, index: Any) -> None:
        row = index.row() if hasattr(index, "row") else int(index)
        if 0 <= row < len(self._urls) and self._urls[row]:
            QDesktopServices.openUrl(QUrl(self._urls[row]))

    def _copy_link(self) -> None:
        row = self.table.currentRow()
        if not (0 <= row < len(self._urls)) or not self._urls[row]:
            return
        QGuiApplication.clipboard().setText(self._urls[row])
        self.copy_button.setText("已复制")
        QTimer.singleShot(1500, lambda: self.copy_button.setText("复制链接"))


class CopySnippetDialog(QDialog):
    def __init__(
        self,
        text: str = "",
        group: str = "自定义",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("编辑词条" if text else "新增词条")
        self.setMinimumWidth(380)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(12)
        self.text_input = QLineEdit(text)
        self.text_input.setPlaceholderText("例如：严判击破")
        self.text_input.setMaxLength(30)
        form.addRow(_label("词条", "Muted"), self.text_input)
        self.group_combo = ChoiceCombo()
        self.group_combo.addItems(list(SNIPPET_GROUPS))
        index = self.group_combo.findText(group)
        self.group_combo.setCurrentIndex(max(0, index))
        form.addRow(_label("分组", "Muted"), self.group_combo)
        layout.addLayout(form)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("保存")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.text_input.setFocus()

    def _accept(self) -> None:
        if not self.text_input.text().strip():
            QMessageBox.information(self, "词条为空", "请输入要插入的词语。")
            return
        self.accept()

    def value(self) -> tuple[str, str]:
        return self.text_input.text().strip(), self.group_combo.currentText()


class SettingsPage(QWidget):
    saved = Signal(dict)
    theme_changed = Signal(str)
    appearance_changed = Signal(dict)
    appearancePreviewRequested = Signal(dict)
    appearancePreviewCancelled = Signal()
    loginRequested = Signal()
    clearLoginRequested = Signal()
    savRequested = Signal(str)
    obsTestRequested = Signal()
    obsLaunchRequested = Signal()
    obsStartRequested = Signal()
    obsStopRequested = Signal()
    obsOpenFolderRequested = Signal(str)
    updateCheckRequested = Signal(str)
    updateOpenRequested = Signal(str)
    updateInstallRequested = Signal()
    updateCancelRequested = Signal()
    diagnosticsRequested = Signal()

    def __init__(self, settings: Settings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        # 主窗口提供可回传结果的持久化入口；saved 信号仅在成功后通知。
        self.persist_settings_callback: Callable[[dict[str, Any]], bool] | None = None
        self._background_images: dict[str, QImage] = {}
        # 上次 load()/save() 时的表单快照，用来判断是否有未保存修改。
        self._baseline: dict[str, Any] = {}
        # 编辑表单后延迟刷新「有未保存的更改」提示（防抖，约 0.5 秒）。
        self._dirty_timer = QTimer(self)
        self._dirty_timer.setSingleShot(True)
        self._dirty_timer.setInterval(450)
        self._dirty_timer.timeout.connect(self._refresh_dirty_hint)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        content = QWidget()
        outer = QVBoxLayout(content)
        outer.setContentsMargins(28, 8, 28, 18)
        outer.setSpacing(14)
        self._scroll_area = QScrollArea()
        self._scroll_area.setWidgetResizable(True)
        self._scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll_area.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self._scroll_area.setWidget(content)
        root.addWidget(self._scroll_area, 1)

        form_card = Card("外观", "先预览，保存后生效；放弃会恢复已保存的外观。")
        account_form_card = Card("浏览器", "用于工具专用的登录与投稿浏览器。")
        game_form_card = Card("谱面下载", "下载目录、命名与解压方式。")
        publishing_form_card = Card("投稿默认值", "统一设置草稿恢复、分区与标签。")
        form = QFormLayout()
        form.setHorizontalSpacing(20)
        form.setVerticalSpacing(12)
        self.theme_combo = ChoiceCombo()
        self.theme_combo.addItem("深色", "dark")
        self.theme_combo.addItem("浅色", "light")
        self.theme_combo.addItem("跟随系统", "system")
        form.addRow(_label("主题", "Muted"), self.theme_combo)
        self.text_scale_combo = ChoiceCombo()
        for value in (100, 125, 150, 200):
            self.text_scale_combo.addItem(f"{value}%", value)
        form.addRow(_label("文字大小", "Muted"), self.text_scale_combo)
        self.reduce_motion_check = QCheckBox("减少动态效果")
        form.addRow("", self.reduce_motion_check)
        self.background_path_input = QLineEdit()
        self.background_path_input.setReadOnly(True)
        self.background_path_input.setPlaceholderText("未选择背景图片")
        background_row = QHBoxLayout()
        background_row.addWidget(self.background_path_input, 1)
        self.background_choose_button = QPushButton("选择图片")
        self.background_choose_button.clicked.connect(self._browse_background)
        background_row.addWidget(self.background_choose_button)
        self.background_clear_button = QPushButton("清除")
        self.background_clear_button.clicked.connect(lambda: self.background_path_input.clear())
        background_row.addWidget(self.background_clear_button)
        form.addRow(_label("静态背景", "Muted"), background_row)
        self.background_thumbnail = QLabel("未设置背景")
        self.background_thumbnail.setObjectName("CoverPreview")
        self.background_thumbnail.setFixedSize(240, 135)
        self.background_thumbnail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.background_thumbnail.setWordWrap(True)
        self.background_thumbnail.setToolTip("所选背景图片的缩略图；完整效果请点击预览外观。")
        form.addRow(_label("背景缩略", "Muted"), self.background_thumbnail)
        self.background_path_input.textChanged.connect(self._update_background_thumbnail)
        self.background_fit_combo = ChoiceCombo()
        self.background_fit_combo.addItem("铺满（保持比例裁剪）", "cover")
        self.background_fit_combo.addItem("完整显示（保持比例）", "contain")
        form.addRow(_label("显示方式", "Muted"), self.background_fit_combo)
        self.background_strength_spin = QSpinBox()
        self.background_strength_spin.setRange(0, 100)
        self.background_strength_spin.setSuffix("%")
        form.addRow(_label("背景强度", "Muted"), self.background_strength_spin)
        preview_button = QPushButton("预览外观")
        preview_button.clicked.connect(self.preview_appearance)
        form.addRow("", preview_button)
        self.appearance_status = _label("", "StatusText")
        self.appearance_status.setWordWrap(True)
        form.addRow("", self.appearance_status)
        form_card.body.addLayout(form)
        outer.addWidget(form_card)
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        account_form_card.body.addLayout(form)
        outer.addWidget(account_form_card)
        self.channel_combo = ChoiceCombo()
        self.channel_combo.addItem("Chrome（推荐）", "chrome")
        self.channel_combo.addItem("Edge", "msedge")
        self.channel_combo.addItem("内置 Chromium（无需安装）", "chromium")
        form.addRow(_label("浏览器", "Muted"), self.channel_combo)
        profile_row = QHBoxLayout()
        self.profile_input = QLineEdit()
        self.profile_input.setPlaceholderText("留空使用默认目录")
        browse = QPushButton("选择")
        browse.clicked.connect(self._browse_profile)
        profile_row.addWidget(self.profile_input, 1)
        profile_row.addWidget(browse)
        form.addRow(_label("浏览器配置目录", "Muted"), profile_row)
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        game_form_card.body.addLayout(form)
        outer.addWidget(game_form_card)
        level_dir_row = QHBoxLayout()
        self.level_dir_input = QLineEdit()
        self.level_dir_input.setPlaceholderText("留空使用默认目录")
        level_dir_browse = QPushButton("选择")
        level_dir_browse.clicked.connect(self._browse_level_dir)
        level_dir_row.addWidget(self.level_dir_input, 1)
        level_dir_row.addWidget(level_dir_browse)
        form.addRow(_label("谱面目录", "Muted"), level_dir_row)
        self.level_filename_input = QLineEdit()
        self.level_filename_input.setPlaceholderText("{song} - {charter} ({tuf_id}).ard")
        form.addRow(_label("谱面命名模板", "Muted"), self.level_filename_input)
        self.organize_levels = QCheckBox("下载时按难度分类存放\n（P / P14 / 曲名）")
        form.addRow("", self.organize_levels)
        self.auto_extract_levels = QCheckBox(
            "下载或导入的压缩包自动解压入库\n（保留原压缩包；同名冲突不覆盖）"
        )
        form.addRow("", self.auto_extract_levels)
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        publishing_form_card.body.addLayout(form)
        outer.addWidget(publishing_form_card)
        self.restore_draft = QCheckBox("启动时恢复上次未完成的草稿")
        form.addRow("", self.restore_draft)
        self.partition_combo = ChoiceCombo()
        self.partition_combo.addItems(
            ["单机游戏", "游戏", "音乐", "生活", "知识", "影视", "动画", "鬼畜", "科技", "时尚"]
        )
        form.addRow(_label("默认分区", "Muted"), self.partition_combo)
        self.tags_input = QLineEdit()
        self.tags_input.setPlaceholderText("用逗号分隔")
        form.addRow(_label("默认标签", "Muted"), self.tags_input)
        template_card = Card("文案模板", "可用变量：{song} {artist} {charter} {difficulty} {bpm} {duration} {accuracy} {tuf_url} {bvid}")
        self.title_template = QLineEdit()
        template_card.body.addWidget(_label("标题模板", "Muted"))
        template_card.body.addWidget(self.title_template)
        template_card.body.addWidget(_label("简介模板", "Muted"))
        self.desc_template = QPlainTextEdit()
        self.desc_template.setMinimumHeight(150)
        template_card.body.addWidget(self.desc_template)
        self.template_status = _label("")
        self.template_status.setWordWrap(True)
        set_tone(self.template_status, "bad")
        self.template_status.hide()
        template_card.body.addWidget(self.template_status)
        template_card.body.addWidget(hline())
        template_card.body.addWidget(_label("工作台快捷词条", "Muted"))
        snippet_hint = _label(
            "这些词会显示在「工作台 → 文案与发布」的卡片区；"
            "点击卡片插入标题或简介的光标处。修改后点击底部「保存设置」。",
            "Faint",
        )
        snippet_hint.setWordWrap(True)
        template_card.body.addWidget(snippet_hint)
        self.snippet_table = QTableWidget(0, 2)
        self.snippet_table.setObjectName("SnippetTable")
        self.snippet_table.setHorizontalHeaderLabels(["分组", "词条"])
        self.snippet_table.horizontalHeader().setStretchLastSection(True)
        self.snippet_table.verticalHeader().setVisible(False)
        self.snippet_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.snippet_table.setSelectionMode(
            QTableWidget.SelectionMode.SingleSelection
        )
        self.snippet_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.snippet_table.setMinimumHeight(170)
        self.snippet_table.setMaximumHeight(240)
        self.snippet_table.cellDoubleClicked.connect(lambda *_: self._edit_snippet())
        template_card.body.addWidget(self.snippet_table)
        snippet_actions = FlowLayout(h_spacing=8, v_spacing=6)
        self.snippet_add_button = QPushButton("新增词条")
        self.snippet_add_button.setObjectName("PrimaryButton")
        self.snippet_add_button.clicked.connect(self._add_snippet)
        self.snippet_edit_button = QPushButton("编辑")
        self.snippet_edit_button.clicked.connect(self._edit_snippet)
        self.snippet_delete_button = QPushButton("删除")
        self.snippet_delete_button.setObjectName("DangerButton")
        self.snippet_delete_button.clicked.connect(self._delete_snippet)
        self.snippet_restore_button = QPushButton("恢复内置")
        self.snippet_restore_button.setObjectName("GhostButton")
        self.snippet_restore_button.clicked.connect(self._restore_snippets)
        snippet_actions.addWidget(self.snippet_add_button)
        snippet_actions.addWidget(self.snippet_edit_button)
        snippet_actions.addWidget(self.snippet_delete_button)
        snippet_actions.addWidget(self.snippet_restore_button)
        template_card.body.addLayout(snippet_actions)
        self.snippet_count = _label("", "Faint")
        template_card.body.addWidget(self.snippet_count)
        self._snippets = normalize_copy_snippets(self.settings.get("copy_snippets"))
        self._refresh_snippet_table()
        outer.addWidget(template_card)

        sav_card = Card("游戏存档", "仅在你主动校验时读取指定存档。")
        tool_card = sav_card
        sav_row = QHBoxLayout()
        self.sav_input = QLineEdit()
        self.sav_input.setPlaceholderText("自动查找 data.sav，或手动指定")
        sav_browse = QPushButton("选择")
        sav_browse.clicked.connect(self._browse_sav)
        sav_check = QPushButton("校验严格判定")
        sav_check.clicked.connect(lambda: self.savRequested.emit(self.sav_input.text().strip()))
        sav_row.addWidget(self.sav_input, 1)
        sav_row.addWidget(sav_browse)
        sav_row.addWidget(sav_check)
        tool_card.body.addWidget(_label("ADOFAI 存档", "Muted"))
        tool_card.body.addLayout(sav_row)
        self.sav_status = _label("存档未校验", "Faint")
        tool_card.body.addWidget(self.sav_status)
        outer.addWidget(sav_card)
        tool_card = Card("账号", "登录与清除操作仅在主动点击时执行。")
        self.tool_card = tool_card
        login_row = QHBoxLayout()
        self.login_status = _label("登录态未检查", "Muted")
        login_button = QPushButton("打开浏览器登录双站")
        login_button.setObjectName("PrimaryButton")
        login_button.clicked.connect(self.loginRequested)
        self.login_button = login_button
        login_row.addWidget(self.login_status, 1)
        login_row.addWidget(login_button)
        tool_card.body.addLayout(login_row)
        clear_row = QHBoxLayout()
        clear_hint = _label("只删除工具专用浏览器配置，不影响日常 Edge / Chrome。", "Faint")
        clear_hint.setWordWrap(True)
        clear_button = QPushButton("清除登录数据")
        clear_button.setObjectName("DangerButton")
        clear_button.setToolTip("删除工具专用浏览器配置里的 Cookie，下次需要重新登录")
        clear_button.clicked.connect(lambda: self.clearLoginRequested.emit())
        clear_row.addWidget(clear_hint, 1)
        clear_row.addWidget(clear_button)
        tool_card.body.addLayout(clear_row)
        diag_row = QHBoxLayout()
        diag_hint = _label(
            "登录失败时把这行信息发给作者：版本、系统、浏览器顺序，不含 Cookie。",
            "Faint",
        )
        diag_hint.setWordWrap(True)
        self.diagnostics_button = QPushButton("复制诊断信息")
        self.diagnostics_button.setObjectName("GhostButton")
        self.diagnostics_button.setToolTip("复制版本、系统、浏览器候选顺序与最近一次登录错误")
        self.diagnostics_button.clicked.connect(self.diagnosticsRequested)
        diag_row.addWidget(diag_hint, 1)
        diag_row.addWidget(self.diagnostics_button)
        tool_card.body.addLayout(diag_row)
        self.diagnostics_status = _label("", "Faint")
        self.diagnostics_status.setWordWrap(True)
        tool_card.body.addWidget(self.diagnostics_status)
        from ..config import base_dir

        data_label = _label(f"数据目录：{base_dir()}", "Faint")
        data_label.setWordWrap(True)
        data_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        data_label.setToolTip(str(base_dir()))
        tool_card.body.addWidget(data_label)
        outer.addWidget(tool_card)

        self.obs_card = Card(
            "录制（OBS）",
            "可选功能。只手动录制不需要配置这里。",
        )
        obs_help = _label(
            "第一次配置？按这三步：\n"
            "1. 点「启动 OBS」。\n"
            "2. 在 OBS 打开「工具 → WebSocket 服务器设置」，启用服务器并复制密码。\n"
            "3. 回到这里粘贴密码，点「测试连接」，再开始录制。",
            "Muted",
        )
        obs_help.setWordWrap(True)
        self.obs_card.body.addWidget(obs_help)

        obs_form = QFormLayout()
        obs_form.setHorizontalSpacing(20)
        obs_form.setVerticalSpacing(12)
        self.obs_password_input = QLineEdit()
        self.obs_password_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.obs_password_input.setPlaceholderText("OBS WebSocket 密码，默认留空")
        obs_form.addRow(_label("密码", "Muted"), self.obs_password_input)
        self.obs_card.body.addLayout(obs_form)

        obs_buttons = FlowLayout(h_spacing=8, v_spacing=6)
        self.obs_launch_button = QPushButton("启动 OBS")
        self.obs_launch_button.setObjectName("PrimaryButton")
        self.obs_launch_button.clicked.connect(self._on_obs_launch)
        self.obs_test_button = QPushButton("测试连接")
        self.obs_test_button.clicked.connect(self._on_obs_test)
        self.obs_start_button = QPushButton("开始录制")
        self.obs_start_button.clicked.connect(self._on_obs_start)
        self.obs_stop_button = QPushButton("停止录制")
        self.obs_stop_button.clicked.connect(self._on_obs_stop)
        self.obs_stop_button.setProperty("recording", False)
        self.obs_stop_button.setEnabled(False)
        obs_buttons.addWidget(self.obs_launch_button)
        obs_buttons.addWidget(self.obs_test_button)
        obs_buttons.addWidget(self.obs_start_button)
        obs_buttons.addWidget(self.obs_stop_button)
        self.obs_card.body.addLayout(obs_buttons)

        self.obs_status = _label(
            "未连接。先点「启动 OBS」，会自动查找 PATH、Program Files、注册表、"
            "Steam 库、用户目录；也可以直接在 OBS 里开始手动录制。",
            "Faint",
        )
        self.obs_status.setWordWrap(True)
        self.obs_card.body.addWidget(self.obs_status)

        self.obs_advanced_button = QToolButton()
        self.obs_advanced_button.setObjectName("ObsAdvancedButton")
        self.obs_advanced_button.setText("高级设置")
        self.obs_advanced_button.setToolTip("地址 / 端口 / OBS 程序路径")
        self.obs_advanced_button.setCheckable(True)
        self.obs_advanced_button.setChecked(False)
        self.obs_advanced_button.setArrowType(Qt.ArrowType.RightArrow)
        self.obs_advanced_button.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        self.obs_advanced_button.clicked.connect(self._toggle_obs_advanced)
        self.obs_card.body.addWidget(self.obs_advanced_button)

        self.obs_advanced_panel = QWidget()
        obs_advanced_form = QFormLayout(self.obs_advanced_panel)
        obs_advanced_form.setContentsMargins(0, 0, 0, 0)
        obs_advanced_form.setHorizontalSpacing(20)
        obs_advanced_form.setVerticalSpacing(12)
        self.obs_host_input = QLineEdit()
        self.obs_host_input.setPlaceholderText("127.0.0.1")
        obs_advanced_form.addRow(_label("地址", "Muted"), self.obs_host_input)
        self.obs_port_input = QSpinBox()
        self.obs_port_input.setRange(1, 65535)
        self.obs_port_input.setValue(4455)
        obs_advanced_form.addRow(_label("端口", "Muted"), self.obs_port_input)
        obs_exe_row = QHBoxLayout()
        self.obs_exe_path_input = QLineEdit()
        self.obs_exe_path_input.setPlaceholderText(
            "留空自动查找 obs64.exe（含 Steam 库）"
        )
        obs_exe_browse = QPushButton("选择")
        obs_exe_browse.clicked.connect(self._browse_obs_exe)
        obs_exe_row.addWidget(self.obs_exe_path_input, 1)
        obs_exe_row.addWidget(obs_exe_browse)
        obs_advanced_form.addRow(_label("OBS 程序", "Muted"), obs_exe_row)
        self.obs_advanced_panel.setVisible(False)
        self.obs_card.body.addWidget(self.obs_advanced_panel)

        obs_open_row = QHBoxLayout()
        self.obs_path = _label("", "Faint")
        self.obs_path.setWordWrap(True)
        self.obs_open_button = QPushButton("打开文件夹")
        self.obs_open_button.setObjectName("GhostButton")
        self.obs_open_button.setEnabled(False)
        self.obs_open_button.clicked.connect(self._on_obs_open_folder)
        obs_open_row.addWidget(self.obs_path, 1)
        obs_open_row.addWidget(self.obs_open_button)
        self.obs_card.body.addLayout(obs_open_row)
        outer.addWidget(self.obs_card)

        self.update_card = Card(
            "软件更新",
            "检查 GitHub Release；可下载并校验更新包，关闭时由你选择安装或保留。"
            "登录状态与设置保存在程序文件外，更新不会影响它们。",
        )
        version_row = QHBoxLayout()
        version_row.addWidget(_label("当前版本", "Muted"))
        current_version = _label(f"v{__version__}", "Value")
        version_row.addWidget(current_version)
        version_row.addStretch(1)
        self.update_card.body.addLayout(version_row)
        self.auto_check_updates_checkbox = QCheckBox("启动时自动检查更新")
        self.update_card.body.addWidget(self.auto_check_updates_checkbox)
        repo_row = QHBoxLayout()
        self.update_repo_input = QLineEdit()
        self.update_repo_input.setPlaceholderText("owner/repo")
        self.update_check_button = QPushButton("检查更新")
        self.update_check_button.setObjectName("PrimaryButton")
        self.update_check_button.clicked.connect(self._on_update_check)
        repo_row.addWidget(self.update_repo_input, 1)
        repo_row.addWidget(self.update_check_button)
        self.update_card.body.addLayout(repo_row)
        self.update_status = _label("未配置更新仓库", "Faint")
        self.update_status.setWordWrap(True)
        self.update_card.body.addWidget(self.update_status)
        self.update_notes = QLabel("")
        self.update_notes.setObjectName("CardHint")
        self.update_notes.setWordWrap(True)
        self.update_notes.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.update_notes.hide()
        self.update_card.body.addWidget(self.update_notes)
        update_actions = FlowLayout(h_spacing=8, v_spacing=6)
        self.update_download_button = QPushButton("打开发布页")
        self.update_download_button.setObjectName("GhostButton")
        self.update_download_button.hide()
        self.update_download_button.clicked.connect(self._on_update_open)
        update_actions.addWidget(self.update_download_button)
        self.update_install_button = QPushButton("下载并安装更新")
        self.update_install_button.setObjectName("PrimaryButton")
        self.update_install_button.hide()
        self.update_install_button.clicked.connect(self._on_update_install)
        update_actions.addWidget(self.update_install_button)
        self.update_card.body.addLayout(update_actions)
        self.update_progress_panel = QWidget()
        progress_row = QHBoxLayout(self.update_progress_panel)
        progress_row.setContentsMargins(0, 0, 0, 0)
        progress_row.setSpacing(8)
        self.update_progress = QProgressBar()
        self.update_progress.setObjectName("DownloadBar")
        self.update_progress.setRange(0, 100)
        self.update_progress.setValue(0)
        self.update_progress.setTextVisible(True)
        self.update_cancel_button = QPushButton("取消下载")
        self.update_cancel_button.setObjectName("GhostButton")
        self.update_cancel_button.clicked.connect(self._on_update_cancel)
        progress_row.addWidget(self.update_progress, 1)
        progress_row.addWidget(self.update_cancel_button)
        self.update_progress_panel.hide()
        self.update_card.body.addWidget(self.update_progress_panel)
        outer.addWidget(self.update_card)

        self.data_safety_card = Card(
            "数据安全与备份",
            "先预览，再选择新文件导出；不会覆盖已有文件或自动恢复数据。",
        )
        self.data_safety_summary = _label(
            "备份包含设置（排除敏感字段）、草稿、投稿历史、谱面索引、下载任务与整理撤销记录。\n"
            "不包含浏览器登录资料、令牌、OBS 密码、日志、图片、音频或视频。",
            "CardHint",
        )
        self.data_safety_summary.setWordWrap(True)
        self.data_safety_card.body.addWidget(self.data_safety_summary)
        data_actions = FlowLayout(h_spacing=8, v_spacing=6)
        self.data_backup_preview_button = QPushButton("预览备份内容")
        self.data_backup_preview_button.clicked.connect(self._preview_data_backup)
        data_actions.addWidget(self.data_backup_preview_button)
        self.data_backup_export_button = QPushButton("导出数据备份…")
        self.data_backup_export_button.setObjectName("PrimaryButton")
        self.data_backup_export_button.clicked.connect(self._export_data_backup)
        data_actions.addWidget(self.data_backup_export_button)
        self.data_safety_card.body.addLayout(data_actions)
        restore_actions = FlowLayout(h_spacing=8, v_spacing=6)
        self.data_restore_button = QPushButton("预览并恢复备份…")
        self.data_restore_button.clicked.connect(self._restore_data_backup)
        restore_actions.addWidget(self.data_restore_button)
        self.data_diagnostics_button = QPushButton("导出脱敏诊断包…")
        self.data_diagnostics_button.clicked.connect(self._export_diagnostics)
        restore_actions.addWidget(self.data_diagnostics_button)
        self.data_safety_card.body.addLayout(restore_actions)
        self.data_safety_status = _label(
            "备份用于个人留存，可能含谱面名称与本地路径，不等同于可公开分享的诊断包。",
            "Faint",
        )
        self.data_safety_status.setWordWrap(True)
        self.data_safety_card.body.addWidget(self.data_safety_status)
        outer.addWidget(self.data_safety_card)

        about_card = Card("关于", "本地管理资料，按所用功能连接相应平台。")
        about_version_row = QHBoxLayout()
        about_version_row.addWidget(_label("版本", "Muted"))
        about_version_row.addWidget(_label(f"v{__version__}", "Value"))
        about_version_row.addStretch(1)
        about_card.body.addLayout(about_version_row)
        about_author_row = QHBoxLayout()
        about_author_row.addWidget(_label("原作者", "Muted"))
        self.about_author_links = _label(
            'DeanClock · '
            '<a href="https://space.bilibili.com/535082394?spm_id_from=333.1007.0.0">'
            'B站个人空间</a> · '
            '<a href="https://github.com/DeanClock/ADOFAI-GO">GitHub 项目</a>',
            "Value",
        )
        self.about_author_links.setTextFormat(Qt.TextFormat.RichText)
        self.about_author_links.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self.about_author_links.setOpenExternalLinks(True)
        self.about_author_links.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.about_author_links.setWordWrap(True)
        self.about_author_links.setAccessibleName("原作者 DeanClock，B站个人空间和 GitHub 项目")
        about_author_row.addWidget(self.about_author_links, 1)
        about_card.body.addLayout(about_author_row)
        about_thanks_row = QHBoxLayout()
        about_thanks_row.addWidget(_label("鸣谢", "Muted"), 0, Qt.AlignmentFlag.AlignTop)
        self.about_acknowledgements = _label(
            "感谢 usr-5F、无可救药sensei、阿门天天祷、月正向山倾 参与测试，"
            "为问题发现与体验改进提供宝贵反馈。",
            "Value",
        )
        self.about_acknowledgements.setWordWrap(True)
        about_thanks_row.addWidget(self.about_acknowledgements, 1)
        about_card.body.addLayout(about_thanks_row)
        about_actions = QHBoxLayout()
        self.disclaimer_button = QPushButton(DISCLAIMER_TITLE)
        self.disclaimer_button.setObjectName("GhostButton")
        self.disclaimer_button.setAutoDefault(True)
        self.disclaimer_button.clicked.connect(self._show_disclaimer)
        about_actions.addWidget(self.disclaimer_button)
        about_actions.addStretch(1)
        about_card.body.addLayout(about_actions)
        outer.addWidget(about_card)
        outer.addStretch(1)

        save_row = QHBoxLayout()
        save_row.addStretch(1)
        # 空串时高度不变（QLabel 始终占一行），不会让保存栏跳动。
        self.dirty_hint = QLabel("")
        self.dirty_hint.setToolTip("修改表单后点「保存设置」才会生效")
        set_tone(self.dirty_hint, "warn")
        save_row.addWidget(self.dirty_hint)
        save = QPushButton("保存设置")
        save.setObjectName("PrimaryButton")
        save.clicked.connect(self.save)
        save_row.addWidget(save)
        root.addLayout(save_row)
        discard = QPushButton("放弃更改")
        discard.clicked.connect(self.discard_changes)
        save_row.insertWidget(save_row.count() - 1, discard)
        self._settings_groups = {
            "appearance": [form_card],
            "publishing": [publishing_form_card, template_card],
            "accounts": [account_form_card, tool_card],
            "game": [game_form_card, sav_card],
            "obs": [self.obs_card],
            "data": [self.data_safety_card],
            "about": [self.update_card, about_card],
        }
        self.settings_navigation = QWidget()
        navigation = FlowLayout(self.settings_navigation, h_spacing=8, v_spacing=6)
        navigation.setContentsMargins(28, 8, 28, 8)
        self._settings_buttons = {}
        self._settings_button_group = QButtonGroup(self)
        for key, text in (("appearance", "外观"), ("publishing", "投稿与文案"), ("accounts", "账号与浏览器"), ("game", "谱面与游戏"), ("obs", "OBS 录制"), ("data", "数据安全"), ("about", "更新与关于")):
            button = QPushButton(text)
            button.setCheckable(True)
            button.setObjectName("SegmentButton")
            self._settings_button_group.addButton(button)
            self._settings_buttons[key] = button
            button.clicked.connect(lambda _=False, tab=key: self.show_tab(tab))
            navigation.addWidget(button)
        root.insertWidget(0, self.settings_navigation)
        for layout in self.findChildren(QFormLayout):
            layout.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self._wire_dirty_tracking()
        self.load()
        self.show_tab("appearance")

    def _wire_dirty_tracking(self) -> None:
        """任一表单控件变化后延迟刷新脏标记（不含顶部导航与按钮）。"""

        for combo in self.findChildren(ChoiceCombo):
            combo.currentIndexChanged.connect(self._schedule_dirty_hint)
        for line_edit in self.findChildren(QLineEdit):
            line_edit.textChanged.connect(self._schedule_dirty_hint)
        for text_edit in self.findChildren(QPlainTextEdit):
            text_edit.textChanged.connect(self._schedule_dirty_hint)
        for check_box in self.findChildren(QCheckBox):
            check_box.toggled.connect(self._schedule_dirty_hint)
        for spin_box in self.findChildren(QSpinBox):
            spin_box.valueChanged.connect(self._schedule_dirty_hint)
        for double_spin in self.findChildren(QDoubleSpinBox):
            double_spin.valueChanged.connect(self._schedule_dirty_hint)

    def _schedule_dirty_hint(self, *_args: Any) -> None:
        self._dirty_timer.start()

    def _refresh_dirty_hint(self) -> None:
        self._dirty_timer.stop()
        self.dirty_hint.setText("有未保存的更改" if self.is_dirty() else "")

    def load(self) -> None:
        from .appearance import normalize_appearance
        appearance = normalize_appearance(self.settings)
        self.theme_combo.setCurrentIndex(max(0, self.theme_combo.findData(appearance["theme"])))
        self.text_scale_combo.setCurrentIndex(max(0, self.text_scale_combo.findData(appearance["text_scale"])))
        self.reduce_motion_check.setChecked(appearance["reduce_motion"])
        self.background_path_input.setText(appearance["background_path"])
        self.background_fit_combo.setCurrentIndex(max(0, self.background_fit_combo.findData(appearance["background_fit"])))
        self.background_strength_spin.setValue(appearance["background_strength"])
        self.appearance_status.clear()
        index = self.channel_combo.findData(self.settings.get("browser_channel") or "chrome")
        self.channel_combo.setCurrentIndex(max(0, index))
        self.profile_input.setText(self.settings.get("browser_profile_dir") or "")
        self.level_dir_input.setText(self.settings.get("level_dir") or "")
        self.level_filename_input.setText(self.settings.get("level_filename_template") or "")
        self.organize_levels.setChecked(bool(self.settings.get("organize_levels", True)))
        self.auto_extract_levels.setChecked(
            bool(self.settings.get("auto_extract_levels", True))
        )
        self.restore_draft.setChecked(bool(self.settings.get("restore_last_draft")))
        index = self.partition_combo.findText(self.settings.get("default_partition") or "单机游戏")
        self.partition_combo.setCurrentIndex(max(0, index))
        self.tags_input.setText(", ".join(self.settings.get("default_tags") or []))
        self.title_template.setText(self.settings.get("title_template") or "")
        self.desc_template.setPlainText(self.settings.get("desc_template") or "")
        self.template_status.clear()
        self.template_status.hide()
        self._snippets = normalize_copy_snippets(self.settings.get("copy_snippets"))
        self._refresh_snippet_table()
        self.sav_input.setText(self.settings.get("adofai_save_path") or "")
        self.obs_host_input.setText(
            str(self.settings.get("obs_host") or "127.0.0.1")
        )
        try:
            obs_port = int(self.settings.get("obs_port") or 4455)
        except (TypeError, ValueError):
            obs_port = 4455
        self.obs_port_input.setValue(max(1, min(65535, obs_port)))
        self.obs_password_input.setText(str(self.settings.get("obs_password") or ""))
        self.obs_exe_path_input.setText(str(self.settings.get("obs_exe_path") or ""))
        self.auto_check_updates_checkbox.setChecked(
            bool(self.settings.get("auto_check_updates", True))
        )
        self.update_repo_input.setText(str(self.settings.get("update_repo") or ""))
        self.update_notes.hide()
        self.update_download_button.hide()
        self.update_install_button.hide()
        self._reset_update_download_ui()
        if not str(self.settings.get("update_repo") or "").strip():
            self.set_update_status("未配置更新仓库", None)
        else:
            self.set_update_status("已配置更新仓库，点击「检查更新」", None)
        self.set_obs_advanced_visible(self._obs_advanced_should_expand())
        self._baseline = self._snapshot()
        self._refresh_dirty_hint()

    def collect(self) -> dict[str, Any]:
        return {
            "theme": self.theme_combo.currentData() or "system",
            "text_scale": self.text_scale_combo.currentData() or 100,
            "reduce_motion": self.reduce_motion_check.isChecked(),
            "background_path": self.background_path_input.text().strip(),
            "background_fit": self.background_fit_combo.currentData() or "cover",
            "background_strength": self.background_strength_spin.value(),
            "browser_channel": self.channel_combo.currentData() or "chrome",
            "browser_profile_dir": self.profile_input.text().strip(),
            "level_dir": self.level_dir_input.text().strip(),
            "level_filename_template": self.level_filename_input.text().strip(),
            "organize_levels": self.organize_levels.isChecked(),
            "auto_extract_levels": self.auto_extract_levels.isChecked(),
            "restore_last_draft": self.restore_draft.isChecked(),
            "default_partition": self.partition_combo.currentText(),
            "default_tags": _parse_tags(self.tags_input.text()),
            "title_template": self.title_template.text(),
            "desc_template": self.desc_template.toPlainText(),
            "copy_snippets": [dict(item) for item in self._snippets],
            "adofai_save_path": self.sav_input.text().strip(),
            "obs_host": self.obs_host_input.text().strip() or "127.0.0.1",
            "obs_port": self.obs_port_input.value(),
            "obs_password": self.obs_password_input.text(),
            "obs_exe_path": self.obs_exe_path_input.text().strip(),
            "auto_check_updates": self.auto_check_updates_checkbox.isChecked(),
            "update_repo": self.update_repo_input.text().strip(),
        }

    def _snapshot(self) -> dict[str, Any]:
        return deepcopy(self.collect())

    def is_dirty(self) -> bool:
        """当前表单是否和上次 load() / save() 时不同。"""
        return self.collect() != self._baseline

    def show_tab(self, tab: str) -> bool:
        aliases = {"general": "appearance", "copy": "publishing", "templates": "publishing", "browser": "accounts", "tools": "game", "update": "about", "updates": "about"}
        tab = aliases.get(tab, tab)
        if tab not in self._settings_groups:
            return False
        self.current_tab = tab
        for key, cards in self._settings_groups.items():
            self._settings_buttons[key].setChecked(key == tab)
            for card in cards:
                card.setVisible(key == tab)
        self._scroll_area.verticalScrollBar().setValue(0)
        return True

    def _preview_data_backup(self) -> None:
        from ..data_backup import DataBackupError, preview_backup
        try:
            preview = preview_backup()
        except (OSError, DataBackupError, ValueError, TypeError, AttributeError, OverflowError) as exc:
            self.data_safety_status.setText(f"无法读取备份内容：{exc}")
            set_tone(self.data_safety_status, "bad")
            return
        size = format_bytes(preview["size"])
        self.data_safety_status.setText(
            f"发现 {preview['count']} 个可备份文件，共 {size}。\n"
            "导出时将核对 ZIP 完整性；已有目标不会被覆盖。恢复前须先备份现状并验证格式。"
        )
        set_tone(self.data_safety_status, "info")
        QMessageBox.information(
            self,
            "备份内容预览",
            f"将备份 {preview['count']} 个文件，共 {size}。\n\n"
            "包含：应用设置（排除敏感字段）、草稿、投稿历史、谱面索引、下载任务和整理撤销记录。\n\n"
            "不包含：浏览器登录资料、令牌、OBS 密码、日志、图片、音频和视频。\n"
            "备份可能含谱面名称与本地路径，请作为个人资料妥善保存。",
        )

    def _export_data_backup(self) -> None:
        from datetime import datetime
        from ..data_backup import DataBackupError, export_backup, preview_backup
        try:
            preview = preview_backup()
        except (OSError, DataBackupError, ValueError, TypeError, AttributeError, OverflowError) as exc:
            QMessageBox.warning(self, "无法导出备份", str(exc))
            return
        message = QMessageBox(self)
        message.setWindowTitle("确认导出数据备份")
        message.setIcon(QMessageBox.Icon.Information)
        message.setText(
            f"将导出 {preview['count']} 个文件。\n"
            "登录资料、令牌、OBS 密码与日志不会包含在备份中。"
        )
        message.setInformativeText("备份可能含谱面名称与本地路径。导出只写入你选择的新文件，不修改或覆盖现有数据。")
        export_choice = message.addButton("选择位置并导出", QMessageBox.ButtonRole.AcceptRole)
        message.addButton(QMessageBox.StandardButton.Cancel)
        message.exec()
        if message.clickedButton() is not export_choice:
            return
        filename, _selected = QFileDialog.getSaveFileName(
            self,
            "导出数据备份",
            f"ADOFAI-GO-数据备份-{datetime.now():%Y%m%d-%H%M%S}.zip",
            "ZIP 备份 (*.zip)",
        )
        if not filename:
            self.data_safety_status.setText("已取消导出，现有数据未改动。")
            return
        try:
            result = export_backup(filename)
        except (OSError, DataBackupError, ValueError, TypeError, AttributeError, OverflowError) as exc:
            self.data_safety_status.setText(str(exc))
            set_tone(self.data_safety_status, "bad")
            QMessageBox.warning(self, "未能导出备份", str(exc))
            return
        from zipfile import ZipFile
        import json
        with ZipFile(result) as archive:
            skipped = json.loads(archive.read("backup-manifest.json")).get("skipped") or []
        suffix = f"\n有 {len(skipped)} 个格式不受支持的文件未导出，已记录在清单中。" if skipped else ""
        self.data_safety_status.setText(f"备份已导出并通过完整性核对：{result}{suffix}")
        set_tone(self.data_safety_status, "warn" if skipped else "ok")
        QMessageBox.information(self, "备份导出完成", f"已保存并核对：\n{result}\n\n请妥善保存这份个人资料备份。{suffix}")

    def _restore_data_backup(self) -> None:
        from ..data_restore import RestoreValidationError, inspect_backup
        filename, _selected = QFileDialog.getOpenFileName(self, "选择数据备份", "", "ZIP 备份 (*.zip)")
        if not filename:
            return
        try:
            plan = inspect_backup(filename)
        except (OSError, RestoreValidationError) as exc:
            QMessageBox.warning(self, "备份无法恢复", str(exc))
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("选择要恢复的数据")
        layout = QVBoxLayout(dialog)
        description = _label(
            f"备份时间：{plan['created_at'] or '未记录'} · 来源版本：{plan['application_version'] or '未记录'}\n"
            "清单与 SHA256 已通过。默认不选择任何项目；仅恢复勾选的数据文件。\n"
            "敏感登录字段不会写回，撤销历史不会作为可执行计划恢复。",
            "CardHint",
        )
        description.setWordWrap(True)
        layout.addWidget(description)
        checks = {}
        for item in plan["items"]:
            check = QCheckBox(f"{item['description']}（{item['path']}）")
            check.setChecked(False)
            layout.addWidget(check)
            checks[item["path"]] = check
        warning = _label("继续后将先备份当前数据，再替换所选文件。请勿在后台任务进行中恢复。", "CardHint")
        warning.setWordWrap(True)
        layout.addWidget(warning)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("确认恢复所选项目")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        selected = {name for name, check in checks.items() if check.isChecked()}
        if not selected:
            QMessageBox.information(self, "未选择数据", "没有选择任何数据，现有文件未改动。")
            return
        if QMessageBox.warning(self, "最后确认", f"将恢复 {len(selected)} 个文件，先备份现状。确认继续吗？", QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        callback = getattr(self, "restore_data_callback", None)
        if callback is None:
            QMessageBox.warning(self, "无法恢复", "当前窗口未提供恢复入口。")
            return
        success, result = callback(plan, selected)
        self.data_safety_status.setText(result)
        set_tone(self.data_safety_status, "ok" if success else "bad")
        if success:
            QMessageBox.information(self, "恢复完成", result)
        else:
            QMessageBox.warning(self, "未能恢复", result)

    def _export_diagnostics(self) -> None:
        from datetime import datetime
        from ..diagnostics import export_diagnostics, diagnostics_preview
        entries = diagnostics_preview()
        dialog = QDialog(self)
        dialog.setWindowTitle("预览脱敏诊断包")
        dialog.resize(760, 560)
        layout = QVBoxLayout(dialog)
        note = _label("以下内容将全部写入诊断包。包含运行环境与脱敏日志，不含个人数据文件；请检查后再导出。", "CardHint")
        note.setWordWrap(True)
        layout.addWidget(note)
        text = QPlainTextEdit()
        text.setReadOnly(True)
        text.setPlainText("\n\n".join(f"===== {name} =====\n{content}" for name, content in entries.items()))
        layout.addWidget(text, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("选择位置并导出")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        filename, _selected = QFileDialog.getSaveFileName(self, "导出脱敏诊断包", f"ADOFAI-GO-脱敏诊断-{datetime.now():%Y%m%d-%H%M%S}.zip", "ZIP 诊断包 (*.zip)")
        if not filename:
            return
        try:
            result = export_diagnostics(filename)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "诊断包导出失败", str(exc))
            return
        self.data_safety_status.setText(f"脱敏诊断包已导出：{result}。不会自动上传，请检查后自行反馈。")
        set_tone(self.data_safety_status, "ok")
        QMessageBox.information(self, "诊断包已导出", f"已保存并核对：\n{result}\n\n不会自动上传，请在反馈时自行附上。")

    def _show_disclaimer(self) -> None:
        dialog = QDialog(self)
        dialog.setObjectName("DisclaimerDialog")
        dialog.setWindowTitle(DISCLAIMER_TITLE)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(12)
        title = _label(DISCLAIMER_TITLE, "CardTitle")
        title.setWordWrap(True)
        layout.addWidget(title)
        text = QPlainTextEdit(dialog)
        text.setObjectName("DisclaimerText")
        text.setAccessibleName(DISCLAIMER_TITLE)
        text.setReadOnly(True)
        text.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        text.setPlainText(DISCLAIMER_TEXT)
        layout.addWidget(text, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close_button = buttons.button(QDialogButtonBox.StandardButton.Close)
        close_button.setText("关闭")
        close_button.setObjectName("GhostButton")
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        screen = self.screen() or QGuiApplication.primaryScreen()
        available = screen.availableGeometry() if screen is not None else QRect(0, 0, 800, 640)
        dialog.resize(
            min(760, max(1, available.width() - 48)),
            min(620, max(1, available.height() - 48)),
        )
        dialog.move(available.center() - dialog.rect().center())
        text.setFocus()
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def _browse_background(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择静态背景", "", "图片 (*.png *.jpg *.jpeg *.webp);;所有文件 (*.*)")
        if not path:
            return
        from .appearance import BackgroundError
        try:
            self._background_image(path)
        except BackgroundError as exc:
            self._appearance_error(str(exc))
            return
        self.background_path_input.setText(path)
        self.appearance_status.setText("图片已选择，预览后可保存。")
        set_tone(self.appearance_status, None)

    def _background_image(self, path: str) -> QImage:
        """选择和恢复已保存背景时解码；缩略图与预览复用缓存。"""
        if path not in self._background_images:
            from .appearance import load_background
            image = load_background(path)
            # 保留当前选择及最近几张图片，避免连续选图时无限占用内存。
            if len(self._background_images) >= 4:
                self._background_images.pop(next(iter(self._background_images)))
            self._background_images[path] = image
        return self._background_images[path]

    def _update_background_thumbnail(self, path: str) -> None:
        from .appearance import BackgroundError
        self.background_thumbnail.setPixmap(QPixmap())
        if not path:
            self.background_thumbnail.setText("未设置背景")
            return
        try:
            image = self._background_image(path)
        except BackgroundError:
            self.background_thumbnail.setText("背景无法读取\n请重新选择图片")
            return
        self.background_thumbnail.setText("")
        self.background_thumbnail.setPixmap(QPixmap.fromImage(image).scaled(
            self.background_thumbnail.size(), Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        ))

    def _appearance_error(self, message: str) -> None:
        self.appearance_status.setText(f"设置未保存：{message}")
        set_tone(self.appearance_status, "bad")
        self.show_tab("appearance")
        self.background_choose_button.setFocus()

    def preview_appearance(self) -> bool:
        from .appearance import BackgroundError, normalize_appearance
        values = normalize_appearance(self.collect())
        try:
            if values["background_path"]:
                self._background_image(values["background_path"])
        except BackgroundError as exc:
            self._appearance_error(str(exc))
            return False
        self.appearancePreviewRequested.emit(values)
        self.appearance_status.setText("正在预览；保存后生效，放弃更改可恢复。")
        set_tone(self.appearance_status, None)
        return True

    def save(self) -> bool:
        """先完成背景校验和托管，失败时保留整个未保存表单。"""
        from .appearance import BackgroundError, commit_background
        values = self.collect()
        for key, label, control in (
            ("title_template", "标题模板", self.title_template),
            ("desc_template", "简介模板", self.desc_template),
        ):
            error = validate_copy_template(values[key])
            if error:
                self.template_status.setText(f"{label}未保存：{error}")
                self.template_status.show()
                self.show_tab("publishing")
                control.setFocus()
                return False
        self.template_status.clear()
        self.template_status.hide()
        selected = values["background_path"]
        try:
            if selected and selected != (self.settings.get("background_path") or ""):
                values["background_path"] = commit_background(selected)
        except (BackgroundError, OSError) as exc:
            self._appearance_error(str(exc))
            return False
        if self.persist_settings_callback is not None:
            try:
                persisted = self.persist_settings_callback(values)
            except OSError as exc:
                self._appearance_error(str(exc))
                return False
            if not persisted:
                self._appearance_error("无法写入设置，请检查目录权限后重试。未保存的修改已保留。")
                return False
        if selected in self._background_images and values["background_path"] != selected:
            self._background_images[values["background_path"]] = self._background_images[selected]
        self.background_path_input.setText(values["background_path"])
        self.saved.emit(values)
        self.appearance_changed.emit(values)
        self.theme_changed.emit(values["theme"])
        self._baseline = deepcopy(values)
        self.appearance_status.setText("设置已保存。")
        set_tone(self.appearance_status, "ok")
        self._refresh_dirty_hint()
        return True

    def discard_changes(self) -> None:
        """丢弃未保存修改，恢复已保存外观和同一份表单。"""
        self.appearancePreviewCancelled.emit()
        self.load()

    def _refresh_snippet_table(self) -> None:
        self.snippet_table.setRowCount(len(self._snippets))
        for row, item in enumerate(self._snippets):
            group_item = QTableWidgetItem(item["group"])
            text_item = QTableWidgetItem(item["text"])
            for cell in (group_item, text_item):
                cell.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            self.snippet_table.setItem(row, 0, group_item)
            self.snippet_table.setItem(row, 1, text_item)
        self.snippet_count.setText(
            f"共 {len(self._snippets)} 条 · 修改后点击底部「保存设置」"
        )
        # 词条表也能影响设置内容，增删改后要刷新脏标记。
        timer = getattr(self, "_dirty_timer", None)
        if timer is not None:
            timer.start()

    def _selected_snippet_index(self) -> int:
        row = self.snippet_table.currentRow()
        return row if 0 <= row < len(self._snippets) else -1

    def add_snippet(self, text: str, group: str) -> int | None:
        text = (text or "").strip()
        if not text:
            return None
        group = group if group in SNIPPET_GROUPS else "自定义"
        if any(
            item["text"] == text and item["group"] == group
            for item in self._snippets
        ):
            return None
        self._snippets.append({"text": text, "group": group})
        self._refresh_snippet_table()
        index = len(self._snippets) - 1
        self.snippet_table.selectRow(index)
        return index

    def update_snippet(self, index: int, text: str, group: str) -> bool:
        if not 0 <= index < len(self._snippets):
            return False
        text = (text or "").strip()
        if not text:
            return False
        group = group if group in SNIPPET_GROUPS else "自定义"
        if any(
            item_index != index
            and item["text"] == text
            and item["group"] == group
            for item_index, item in enumerate(self._snippets)
        ):
            return False
        self._snippets[index] = {"text": text, "group": group}
        self._refresh_snippet_table()
        self.snippet_table.selectRow(index)
        return True

    def remove_snippet(self, index: int) -> bool:
        if not 0 <= index < len(self._snippets):
            return False
        del self._snippets[index]
        self._refresh_snippet_table()
        next_row = min(index, len(self._snippets) - 1)
        if next_row >= 0:
            self.snippet_table.selectRow(next_row)
        return True

    def _add_snippet(self, _checked: bool = False) -> None:
        dialog = CopySnippetDialog(parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        text, group = dialog.value()
        if self.add_snippet(text, group) is None:
            QMessageBox.information(self, "无法添加", "词条为空或已存在。")

    def _edit_snippet(self, _checked: bool = False) -> None:
        index = self._selected_snippet_index()
        if index < 0:
            QMessageBox.information(self, "先选一条", "请先在表格里选中要编辑的词条。")
            return
        item = self._snippets[index]
        dialog = CopySnippetDialog(item["text"], item["group"], parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        text, group = dialog.value()
        if not self.update_snippet(index, text, group):
            QMessageBox.information(self, "无法保存", "词条为空或与另一条重复。")

    def _delete_snippet(self, _checked: bool = False) -> None:
        index = self._selected_snippet_index()
        if index < 0:
            QMessageBox.information(self, "先选一条", "请先在表格里选中要删除的词条。")
            return
        text = self._snippets[index]["text"]
        if QMessageBox.question(
            self,
            "删除词条",
            f"确定删除「{text}」？",
        ) != QMessageBox.StandardButton.Yes:
            return
        self.remove_snippet(index)

    def _restore_snippets(self, _checked: bool = False) -> None:
        if QMessageBox.question(
            self,
            "恢复内置词条",
            "将恢复全部内置词条，并清除你新增或修改的词条。继续吗？",
        ) != QMessageBox.StandardButton.Yes:
            return
        self._snippets = default_copy_snippets()
        self._refresh_snippet_table()

    def _browse_profile(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择浏览器配置目录")
        if path:
            self.profile_input.setText(path)

    def _browse_level_dir(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择谱面目录")
        if path:
            self.level_dir_input.setText(path)

    def _browse_sav(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择 data.sav", "", "存档 (*.sav);;所有文件 (*.*)")
        if path:
            self.sav_input.setText(path)

    def _browse_obs_exe(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择 OBS 程序",
            "",
            "OBS Studio (obs64.exe);;可执行文件 (*.exe);;所有文件 (*.*)",
        )
        if path:
            self.obs_exe_path_input.setText(path)
            self.set_obs_advanced_visible(True)

    def _toggle_obs_advanced(self, checked: bool | None = None) -> None:
        visible = (
            bool(checked)
            if checked is not None
            else not self.obs_advanced_panel.isVisibleTo(self)
        )
        self.set_obs_advanced_visible(visible)

    def set_obs_advanced_visible(self, visible: bool) -> None:
        self.obs_advanced_panel.setVisible(bool(visible))
        self.obs_advanced_button.setChecked(bool(visible))
        self.obs_advanced_button.setArrowType(
            Qt.ArrowType.DownArrow if visible else Qt.ArrowType.RightArrow
        )

    def _obs_advanced_should_expand(self) -> bool:
        host = self.obs_host_input.text().strip() or "127.0.0.1"
        return (
            host != "127.0.0.1"
            or self.obs_port_input.value() != 4455
            or bool(self.obs_exe_path_input.text().strip())
        )

    def focus_obs_section(self) -> None:
        self.show_tab("obs")
        self._scroll_area.ensureWidgetVisible(self.obs_card, 0, 12)
        self.obs_password_input.setFocus()

    def focus_login_section(self) -> None:
        """把「工具与账号」卡片滚到可见，并聚焦浏览器登录按钮。"""

        self.show_tab("accounts")
        self._scroll_area.ensureWidgetVisible(self.tool_card, 0, 12)
        self.login_button.setFocus()

    def focus_update_section(self) -> None:
        """把「软件更新」卡片滚到可见。"""
        self.show_tab("about")
        self._scroll_area.ensureWidgetVisible(self.update_card, 0, 12)

    def set_sav_result(self, message: str, ok: bool | None) -> None:
        tone = "ok" if ok else ("warn" if ok is None else "bad")
        self.sav_status.setText(message)
        set_tone(self.sav_status, tone)

    def set_login_status(self, bili: bool, tuf: bool) -> None:
        if bili and tuf:
            self.login_status.setText("B 站与 TUF 均已登录")
            set_tone(self.login_status, "ok")
        elif bili or tuf:
            self.login_status.setText("B 站已登录，TUF 未登录" if bili else "TUF 已登录，B 站未登录")
            set_tone(self.login_status, "warn")
        else:
            self.login_status.setText("双站均未登录")
            set_tone(self.login_status, "bad")

    def set_diagnostics_status(self, message: str, tone: str = "ok") -> None:
        self.diagnostics_status.setText(message)
        set_tone(self.diagnostics_status, tone)

    def _on_obs_test(self) -> None:
        self.obsTestRequested.emit()

    def _on_obs_launch(self) -> None:
        self.obsLaunchRequested.emit()

    def _on_obs_start(self) -> None:
        self.obsStartRequested.emit()

    def _on_obs_stop(self) -> None:
        self.obsStopRequested.emit()

    def _on_obs_open_folder(self) -> None:
        path = self.obs_path.property("folder") or ""
        if path:
            self.obsOpenFolderRequested.emit(str(path))

    def set_obs_busy(self, busy: bool, text: str = "") -> None:
        self.obs_launch_button.setEnabled(not busy)
        self.obs_test_button.setEnabled(not busy)
        recording = bool(self.obs_stop_button.property("recording"))
        self.obs_stop_button.setEnabled(not busy and recording)
        self.obs_start_button.setEnabled(not busy and not recording)
        if text:
            self.set_obs_status(text, None)

    def set_obs_status(self, message: str, level: str | None) -> None:
        self.obs_status.setText(message)
        set_tone(self.obs_status, level or "faint")

    def set_obs_recording(self, recording: bool) -> None:
        self.obs_stop_button.setProperty("recording", recording)
        self.obs_stop_button.setEnabled(recording)
        self.obs_start_button.setEnabled(not recording)

    def set_obs_output_path(self, path: str) -> None:
        self.obs_path.setText(f"最近保存：{path}" if path else "")
        self.obs_path.setProperty("folder", str(Path(path).parent) if path else "")
        self.obs_open_button.setEnabled(bool(path))

    def _on_update_check(self) -> None:
        self.updateCheckRequested.emit(self.update_repo_input.text().strip())

    def _on_update_open(self) -> None:
        url = str(self.update_download_button.property("url") or "")
        if url:
            self.updateOpenRequested.emit(url)

    def _on_update_install(self) -> None:
        self.updateInstallRequested.emit()

    def _on_update_cancel(self) -> None:
        self.update_cancel_button.setEnabled(False)
        self.set_update_status("正在取消下载…", None)
        self.updateCancelRequested.emit()

    def set_update_busy(self, busy: bool) -> None:
        self.update_check_button.setEnabled(not busy)
        self.update_check_button.setText("检查中…" if busy else "检查更新")
        self.update_repo_input.setEnabled(not busy)
        if busy:
            self.set_update_status("正在检查更新…", None)

    def set_update_status(self, message: str, level: str | None) -> None:
        self._update_status_level = level
        self.update_status.setText(message)
        set_tone(self.update_status, level or "faint")

    def refresh_theme(self) -> None:
        level = getattr(self, "_update_status_level", None)
        self.set_update_status(self.update_status.text(), level)

    # -- 应用内下载更新 -----------------------------------------------------

    def _reset_update_download_ui(self) -> None:
        """下载结束/取消/失败后，把进度区恢复成可再次下载的状态。"""
        self.update_progress_panel.hide()
        self.update_progress.setValue(0)
        self.update_cancel_button.setEnabled(True)
        self.update_install_button.setEnabled(True)
        self.update_install_button.setText("下载并安装更新")
        self.set_update_busy(False)

    def set_update_download_started(self) -> None:
        self.update_install_button.setEnabled(False)
        self.update_install_button.setText("下载中…")
        self.update_check_button.setEnabled(False)
        self.update_repo_input.setEnabled(False)
        self.update_progress.setValue(0)
        self.update_progress_panel.show()
        self.update_cancel_button.setEnabled(True)
        self.set_update_status("正在下载更新包…", None)

    def set_update_download_progress(self, received: int, total: int) -> None:
        received = max(0, int(received or 0))
        total = max(0, int(total or 0))
        if total > 0:
            percent = max(0, min(100, round(received * 100 / total)))
            self.update_progress.setValue(percent)
            self.set_update_status(
                f"正在下载更新包：{percent}%"
                f"（{format_bytes(received)} / {format_bytes(total)}）",
                None,
            )
        else:
            self.set_update_status(
                f"正在下载更新包：{format_bytes(received)}", None
            )

    def set_update_download_stage(self, stage: str) -> None:
        if stage == "checksum":
            self.set_update_status("正在校验 SHA256…", None)

    def set_update_download_cancelling(self) -> None:
        self.update_cancel_button.setEnabled(False)
        self.set_update_status("正在取消下载…", None)

    def set_update_download_finished(
        self, result: dict[str, Any], *, auto_install: bool = True
    ) -> None:
        verified = bool(result.get("checksum_verified"))
        self.update_progress.setValue(100)
        self.update_progress_panel.hide()
        self.update_cancel_button.setEnabled(True)
        self.update_install_button.setEnabled(False)
        self.update_install_button.setText("已下载")
        self.set_update_busy(False)
        if verified:
            message = "更新包已下载并通过 SHA256 校验"
        else:
            message = "更新包已下载（发布未提供 SHA256 校验文件，已跳过校验）"
        if auto_install:
            message += "，关闭窗口时可选择安装或保留"
        else:
            message += "；当前是源码运行，不会自动替换"
        self.set_update_status(
            message, "ok" if verified and auto_install else "warn"
        )

    def set_update_download_error(self, message: str) -> None:
        self._reset_update_download_ui()
        self.set_update_status(f"更新下载失败：{message}", "bad")

    def set_update_download_cancelled(self) -> None:
        self._reset_update_download_ui()
        self.set_update_status("已取消下载更新", None)

    def show_update_result(self, result: dict[str, Any]) -> None:
        latest = str(result.get("latest") or "")
        current = str(result.get("current") or __version__)
        self._reset_update_download_ui()
        if result.get("has_update"):
            assets = result.get("assets") or []
            exe_asset = pick_exe_asset(assets)
            message = f"发现新版本 {latest}（当前 v{current}）"
            if exe_asset is None:
                message += "；该版本没有 exe 安装包，请打开发布页手动下载"
            self.set_update_status(message, "warn")
            body = " ".join(str(result.get("body") or "").split())
            if len(body) > 320:
                body = body[:320].rstrip() + "…"
            self.update_notes.setText(body or "该版本没有填写更新说明。")
            self.update_notes.show()
            self.update_download_button.setProperty(
                "url", str(result.get("html_url") or "")
            )
            self.update_download_button.show()
            self.update_install_button.setVisible(exe_asset is not None)
        else:
            self.set_update_status(
                f"未发现新版本（当前 v{current}，最新 Release {latest}）",
                "ok",
            )
            self.update_notes.hide()
            self.update_download_button.hide()
            self.update_install_button.hide()

    def set_update_error(self, message: str) -> None:
        self.update_notes.hide()
        self.update_download_button.hide()
        self.update_install_button.hide()
        self._reset_update_download_ui()
        self.set_update_status(message, "bad")


class LevelProfileDialog(QDialog):
    def __init__(self, profile: ARDProfile, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("谱面详档")
        self.resize(660, 540)
        layout = QVBoxLayout(self)
        title = _label(Path(profile.path).name or "谱面详档", "CardTitle")
        layout.addWidget(title)
        detail = QPlainTextEdit()
        detail.setReadOnly(True)
        detail.setPlainText(_format_profile(profile))
        layout.addWidget(detail, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("关闭")
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)


def _format_profile(profile: ARDProfile) -> str:
    if profile.error:
        return "解析失败：" + profile.error
    lines = [
        "文件：" + (Path(profile.path).name or "-"),
        "物量（tile）：" + str(profile.tile_count),
        "自动/无旋转格：" + str(profile.zero_angle_count),
        "旋转格：" + str(profile.midspin_count),
        "时长：" + _duration_text(profile.song_duration_ms),
        "BPM：" + str(profile.bpm or "-"),
        "版本：" + str(profile.version or "-"),
        "默认判定音：" + (profile.hitsound or "-"),
        "谱面作者：" + (profile.author or "-"),
        "曲名：" + (profile.song or "-"),
        "曲师：" + (profile.artist or "-"),
        "音频：" + (profile.song_filename or "-"),
        "",
        "事件分布：",
    ]
    if profile.event_summary:
        for name, count in sorted(profile.event_summary.items(), key=lambda item: (-item[1], item[0])):
            lines.append(f"  {name}：{count}")
    else:
        lines.append("  （无）")
    if profile.notes:
        lines.append("")
        lines.extend(profile.notes)
    return "\n".join(lines)


def _format_profile_summary(profile: dict[str, Any]) -> str:
    if profile.get("error"):
        return "谱面详档解析失败：" + str(profile["error"])
    events = profile.get("event_summary") or {}
    top = "、".join(
        f"{name} {count}"
        for name, count in sorted(events.items(), key=lambda item: (-item[1], item[0]))[:5]
    )
    return (
        f"物量 {profile.get('tile_count', 0)}"
        f" · 自动/无旋转 {profile.get('zero_angle_count', 0)}"
        f" · 旋转格 {profile.get('midspin_count', 0)}"
        f" · 时长 {_duration_text(profile.get('song_duration_ms'))}"
        f" · 事件：{top or '无'}"
    )


def _duration_text(value: Any) -> str:
    try:
        milliseconds = float(value or 0)
    except (TypeError, ValueError):
        return "-"
    if milliseconds <= 0:
        return "-"
    seconds = int(round(milliseconds / 1000))
    return f"{seconds // 60}:{seconds % 60:02d}"


def _parse_tags(text: str) -> list[str]:
    import re

    parts = re.split(r"[,，;；\n]+", text or "")
    result: list[str] = []
    for part in parts:
        tag = part.strip()
        if tag and tag not in result:
            result.append(tag)
    return result


def _status_text(status: str | None) -> str:
    return {
        "draft": "草稿",
        "bili_only": "仅 B 站",
        "bili_uploaded": "已上 B 站",
        "submitted": "已双投",
        "failed": "失败",
    }.get(status or "", status or "-")
