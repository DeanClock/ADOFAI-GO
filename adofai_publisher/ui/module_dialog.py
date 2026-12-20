"""功能设置与首次引导。仅编辑草稿，保存和活动任务检查由调用方负责。"""

from __future__ import annotations

from collections.abc import Iterable
from functools import partial

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QDialog, QHBoxLayout, QLabel, QListWidget,
    QListWidgetItem, QMessageBox, QPushButton, QStackedWidget, QVBoxLayout, QWidget,
)

from ..modules import (
    ACTIONS, DEFAULT_ACTIONS, HOME_SECTIONS, MAX_ACTIONS, MODULES, MODULE_HINTS,
    NAV_LABELS, PRESETS, action_available,
)
from .design_tokens import METRICS
from .dialog_layout import DialogActionLayout, DialogLayoutController, scrollable_dialog_body
from .widgets import Card, ChoiceCombo


def _button(title, callback):
    button = QPushButton(title)
    button.setAutoDefault(False)
    button.clicked.connect(callback)
    return button


_PRESET_GUIDES = {
    "轻量游玩": "只玩已有的谱面？无需登录，去「谱面库 → 本地谱面」导入目录即可。",
    "谱面探索": "在线找谱、下载和管理本地谱面，也支持模组管理。先去「谱面库 → 在线 TUF」搜一首歌。",
    "视频创作": "从找谱到制作视频，支持 OBS 联动。先在「工作台」添加素材，再预览文案。",
    "完整体验": "包含游玩、找谱、模组和视频投稿。到首页点「上手指引」，选择一条路线快速上手。",
}


def _onboarding_guide(enabled: Iterable[str]) -> str:
    enabled = frozenset(enabled).intersection(MODULES)
    if not enabled:
        return "当前未启用功能。仍可打开首页和设置，稍后在「设置 → 功能与个性化」中选择。"
    preset = next((name for name, keys in PRESETS.items() if keys == enabled), None)
    if preset in _PRESET_GUIDES:
        return _PRESET_GUIDES[preset]
    selected = "、".join(MODULES[key] for key in MODULES if key in enabled)
    for key, step in (
        ("publish", "在工作台准备素材，要投稿时再去设置登录。"),
        ("create", "先到工作台添加视频素材。"),
        ("local", "先到谱面库导入本地目录。"),
        ("online", "先到谱面库搜索曲名。"),
        ("mods", "先到模组页核对游戏目录。"),
    ):
        if key in enabled:
            return f"已选{selected}。{step}"
    raise ValueError("未识别的功能组合")


class _OrderPage(QWidget):
    """列表模型保存草稿，拖动与按钮移动都保留键和勾选状态。"""

    def __init__(self, title, hint, labels, order, hidden=None):
        super().__init__()
        self.labels = labels
        self.checkable = hidden is not None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.hint = QLabel(hint)
        self.hint.setWordWrap(True)
        self.hint.setObjectName("CardHint")
        layout.addWidget(self.hint)
        self.items = QListWidget()
        self.items.setAccessibleName(title)
        self.items.setAccessibleDescription(hint)
        self.items.setDragDropMode(QListWidget.DragDropMode.InternalMove)
        self.items.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.items.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        layout.addWidget(self.items, 1)
        controls = QHBoxLayout()
        self.up = _button("上移", lambda: self._move(-1))
        self.down = _button("下移", lambda: self._move(1))
        controls.addWidget(self.up)
        controls.addWidget(self.down)
        controls.addStretch()
        layout.addLayout(controls)
        self.items.currentRowChanged.connect(self._selection)
        self.items.model().rowsMoved.connect(self._selection)
        if self.checkable:
            self.items.itemChanged.connect(self._mark_hidden)
        self.populate(order, hidden)

    def _mark_hidden(self, item):
        # 选中行的高亮色可能遮住勾选标记，隐藏项另外给出文字反馈。
        label = self.labels[item.data(Qt.ItemDataRole.UserRole)]
        if item.checkState() == Qt.CheckState.Unchecked:
            label += "（隐藏）"
        if item.text() != label:
            item.setText(label)

    def populate(self, order, hidden=()):
        self.items.clear()
        for key in order:
            item = QListWidgetItem(self.labels[key])
            item.setData(Qt.ItemDataRole.UserRole, key)
            if self.checkable:
                item.setCheckState(Qt.CheckState.Unchecked if key in hidden else Qt.CheckState.Checked)
            self.items.addItem(item)
            if self.checkable:
                self._mark_hidden(item)
        self.items.setCurrentRow(0)

    def keys(self, *, hidden_only=False):
        items = (self.items.item(i) for i in range(self.items.count()))
        return tuple(item.data(Qt.ItemDataRole.UserRole) for item in items
                     if not hidden_only or item.checkState() == Qt.CheckState.Unchecked)

    def _selection(self):
        row = self.items.currentRow()
        self.up.setEnabled(row > 0)
        self.down.setEnabled(0 <= row < self.items.count() - 1)

    def _move(self, delta):
        row = self.items.currentRow()
        # moveRow 的插入位置以移动前的行号计算。
        root = self.items.rootIndex()
        self.items.model().moveRow(root, row, root, row - 1 if delta < 0 else row + 2)
        self.items.scrollToItem(self.items.currentItem())


class ModuleDialog(QDialog):
    def __init__(self, enabled: Iterable[str], actions: Iterable[str],
                 parent: QWidget | None = None, *, onboarding: bool = False,
                 nav_order: Iterable[str] | None = None, home_order: Iterable[str] | None = None,
                 hidden_sections: Iterable[str] = ()) -> None:
        super().__init__(parent)
        self.enabled = frozenset(enabled)
        self.actions = tuple(actions)
        self.nav_order = tuple(NAV_LABELS if nav_order is None else nav_order)
        self.home_order = tuple(HOME_SECTIONS if home_order is None else home_order)
        self.hidden_sections = tuple(hidden_sections)
        self.setWindowTitle("选择常用功能" if onboarding else "功能与个性化")
        self.resize(860, 540 if onboarding else 620)
        outer = QVBoxLayout(self)
        self.intro = QLabel(
            "以后可在「设置 → 功能与个性化」调整。进入主窗口后，按 F1 查看帮助。" if onboarding else
            "按使用习惯调整导航和首页。停用功能会保留本地数据，不会卸载组件。"
        )
        self.intro.setWordWrap(True)
        outer.addWidget(self.intro)
        self.pages = None
        feature_layout = outer
        if not onboarding:
            self.pages = QStackedWidget()
            self.tabs = QButtonGroup(self)
            switches = DialogActionLayout()
            for index, title in enumerate(("功能与快捷操作", "侧栏", "首页")):
                button = QPushButton(title)
                button.setAutoDefault(False)
                button.setObjectName("SegmentButton")
                button.setCheckable(True)
                self.tabs.addButton(button, index)
                switches.addWidget(button)
            self.tabs.button(0).setChecked(True)
            self.tabs.idClicked.connect(self.pages.setCurrentIndex)
            outer.addLayout(switches)
            outer.addWidget(self.pages, 1)
            feature_page = QWidget()
            feature_layout = QVBoxLayout(feature_page)
            feature_layout.setContentsMargins(0, 0, 0, 0)
            self.pages.addWidget(feature_page)
            self.nav = _OrderPage(
                "侧栏顺序", "拖动或选中后上移、下移。停用功能后，对应入口会隐藏并保留位置。",
                NAV_LABELS, self.nav_order,
            )
            self.home = _OrderPage(
                "首页分区", "勾选要显示的分区，拖动或选中后上移、下移。全部隐藏后，顶部常用操作和个性化入口仍会保留。",
                HOME_SECTIONS, self.home_order, self.hidden_sections,
            )
            self.pages.addWidget(self.nav)
            self.pages.addWidget(self.home)
        self.scroll, body = scrollable_dialog_body(feature_layout)
        cards = QHBoxLayout()
        cards.setSpacing(METRICS.space_12)
        body.addLayout(cards)

        features = Card("启用功能", "停用后保留数据，重新启用即可使用。" if onboarding else
                        "选择预设方案，或逐项勾选来自定义。")
        cards.addWidget(features, 1)
        self.preset = ChoiceCombo()
        self.preset.setAccessibleName("功能方案")
        self.preset.addItems([*PRESETS, "自定义"])
        self.preset.currentTextChanged.connect(self._choose_preset)
        features.body.addWidget(self.preset)
        self.guide = None
        if onboarding:
            self.guide = QLabel()
            self.guide.setObjectName("CardHint")
            self.guide.setAccessibleName("当前方案说明")
            self.guide.setWordWrap(True)
            features.body.addWidget(self.guide)
        self.checks = {}
        for key, label in MODULES.items():
            check = QCheckBox(label)
            check.clicked[bool].connect(partial(self._toggle, key))
            features.body.addWidget(check)
            description = QLabel(MODULE_HINTS[key])
            description.setObjectName("CardHint")
            description.setWordWrap(True)
            check.setAccessibleDescription(description.text())
            features.body.addWidget(description)
            self.checks[key] = check
        features.body.addStretch()
        hint = QLabel("启动游戏需要启用本地谱面。投稿发布需要启用视频创作。")
        hint.setObjectName("CardHint")
        hint.setWordWrap(True)
        features.body.addWidget(hint)

        shortcuts = Card("首页常用操作", "按列表顺序显示，选中一项可调整位置。")
        cards.addWidget(shortcuts, 1)
        picker = QHBoxLayout()
        self.available = ChoiceCombo()
        self.available.setAccessibleName("可添加的快捷操作")
        picker.addWidget(self.available, 1)
        self.add = _button("添加", self._add)
        picker.addWidget(self.add)
        shortcuts.body.addLayout(picker)
        self.items = QListWidget()
        self.items.setAccessibleName("快捷操作顺序")
        self.items.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.items.setMinimumHeight(self.fontMetrics().height() * 6)
        shortcuts.body.addWidget(self.items, 1)
        self.count = QLabel()
        self.count.setWordWrap(True)
        self.count.setObjectName("CardHint")
        shortcuts.body.addWidget(self.count)
        order = DialogActionLayout()
        self.up = _button("上移", lambda: self._move(-1))
        self.down = _button("下移", lambda: self._move(1))
        self.remove = _button("移除", self._remove)
        for button in (self.up, self.down, self.remove):
            order.addWidget(button)
        shortcuts.body.addLayout(order)
        self.items.currentRowChanged.connect(self._selection)

        footer = QHBoxLayout()
        self.restore = _button("恢复默认" if onboarding else "恢复本页默认", self._reset)
        footer.addWidget(self.restore)
        footer.addStretch()
        self.cancel = _button("跳过并全开" if onboarding else "取消",
                              self._skip if onboarding else self.reject)
        footer.addWidget(self.cancel)
        self.save = _button("开始使用" if onboarding else "保存", self.accept)
        self.save.setObjectName("PrimaryButton")
        self.save.setDefault(True)
        footer.addWidget(self.save)
        outer.addLayout(footer)
        self._layout_controller = DialogLayoutController(self, cards, picker, footer)
        self._keys = list(dict.fromkeys(key for key in self.actions if key in ACTIONS))[:MAX_ACTIONS]
        initial = self.enabled.intersection(MODULES)
        if "create" not in initial:
            initial = initial.difference({"publish"})
        self._set_modules(initial)

    def _reset(self):
        if self.pages is not None and self.pages.currentIndex() != 0:
            page = self.pages.currentWidget()
            page.populate(page.labels)
            return
        self._keys = list(DEFAULT_ACTIONS)
        self._set_modules(frozenset(MODULES))

    def _skip(self):
        self._reset()
        self.accept()

    def accept(self):
        if self.pages is not None:
            self.nav_order = self.nav.keys()
            self.home_order = self.home.keys()
            self.hidden_sections = self.home.keys(hidden_only=True)
        self.enabled = self._enabled
        self.actions = tuple(self._keys)
        super().accept()

    def _choose_preset(self, name):
        if name in PRESETS:
            self._set_modules(PRESETS[name])

    def _toggle(self, key, checked):
        target = set(self._enabled)
        if checked:
            target.add(key)
        else:
            target.discard(key)
        if "publish" in target and "create" not in target:
            enabling = key == "publish"
            other = "create" if enabling else "publish"
            verb = "启用" if enabling else "停用"
            answer = QMessageBox.question(
                self, "确认关联功能",
                f"「{MODULES['publish']}」需要「{MODULES['create']}」。"
                f"是否同时{verb}「{MODULES[other]}」？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                self.checks[key].setChecked(not checked)
                return
            if enabling:
                target.add(other)
            else:
                target.remove(other)
        self._set_modules(frozenset(target))

    def _set_modules(self, enabled):
        self._enabled = frozenset(enabled)
        for key, check in self.checks.items():
            check.setChecked(key in enabled)
        name = next((name for name, keys in PRESETS.items() if keys == enabled), "自定义")
        with QSignalBlocker(self.preset):
            self.preset.setCurrentText(name)
        if self.guide is not None:
            self.guide.setText(_onboarding_guide(enabled))
        self._refresh(max(0, self.items.currentRow()))

    def _refresh(self, row):
        self.items.clear()
        self.available.clear()
        for key in self._keys:
            suffix = "" if self._visible(key) else "（已停用）"
            self.items.addItem(ACTIONS[key] + suffix)
        for key, label in ACTIONS.items():
            if key not in self._keys and self._visible(key):
                self.available.addItem(label, key)
        self.items.setCurrentRow(min(row, len(self._keys) - 1))
        self._selection(self.items.currentRow())
        can_add = len(self._keys) < MAX_ACTIONS and self.available.count() > 0
        self.available.setEnabled(can_add)
        self.add.setEnabled(can_add)
        self.count.setText(f"已选 {len(self._keys)} / {MAX_ACTIONS} 项 · 停用项在首页隐藏")

    def _visible(self, key):
        return action_available(key, self._enabled)

    def _selection(self, row):
        self.up.setEnabled(row > 0)
        self.down.setEnabled(0 <= row < len(self._keys) - 1)
        self.remove.setEnabled(row >= 0)

    def _add(self):
        self._keys.append(self.available.currentData())
        self._refresh(len(self._keys) - 1)

    def _move(self, delta):
        row = self.items.currentRow()
        self._keys.insert(row + delta, self._keys.pop(row))
        self._refresh(row + delta)

    def _remove(self):
        row = self.items.currentRow()
        self._keys.pop(row)
        self._refresh(row)
