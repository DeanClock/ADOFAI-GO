"""功能设置与首次引导。仅编辑草稿，保存和活动任务检查由调用方负责。"""

from __future__ import annotations

from collections.abc import Iterable
from functools import partial

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QHBoxLayout, QLabel, QListWidget, QMessageBox,
    QPushButton, QVBoxLayout, QWidget,
)

from ..modules import ACTIONS, DEFAULT_ACTIONS, MAX_ACTIONS, MODULES, MODULE_HINTS, PRESETS, action_available
from .design_tokens import METRICS
from .dialog_layout import DialogActionLayout, DialogLayoutController, scrollable_dialog_body
from .widgets import Card, ChoiceCombo


def _button(title, callback):
    button = QPushButton(title)
    button.setAutoDefault(False)
    button.clicked.connect(callback)
    return button


class ModuleDialog(QDialog):
    def __init__(self, enabled: Iterable[str], actions: Iterable[str],
                 parent: QWidget | None = None, *, onboarding: bool = False) -> None:
        super().__init__(parent)
        self.enabled = frozenset(enabled)
        self.actions = tuple(actions)
        self.setWindowTitle("选择常用功能" if onboarding else "功能与个性化")
        self.resize(860, 540)
        outer = QVBoxLayout(self)
        intro = QLabel("选择适合你的方案，随时可以在「功能与个性化」中调整。" if onboarding else
                       "按使用习惯调整导航和首页。停用功能会保留本地数据，不会卸载组件。")
        intro.setWordWrap(True)
        outer.addWidget(intro)
        self.scroll, body = scrollable_dialog_body(outer)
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
        self.restore = _button("恢复默认", self._reset)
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
        self._keys = list(DEFAULT_ACTIONS)
        self._set_modules(frozenset(MODULES))

    def _skip(self):
        self._reset()
        self.accept()

    def accept(self):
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
