"""首页按已启用功能展示的上手路线。"""
from __future__ import annotations

from collections.abc import Iterable

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QButtonGroup, QLabel, QPushButton

from ..modules import ACTIONS, MODULES
from .widgets import Card, FlowLayout


class HomeGuide(Card):
    actionRequested = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        header = FlowLayout(h_spacing=8)
        self.body.addLayout(header)
        title = QLabel("快速上手")
        title.setObjectName("CardTitle")
        header.addWidget(title)
        self._routes = QButtonGroup(self)
        self._tabs = {}
        for name in ("游玩", "找谱", "创作"):
            tab = QPushButton(name)
            tab.setObjectName("SegmentButton")
            tab.setCheckable(True)
            self._routes.addButton(tab)
            self._tabs[name] = tab
            header.addWidget(tab)
        self._routes.buttonClicked.connect(self._refresh)

        self._steps = QLabel()
        self._steps.setWordWrap(True)
        self.body.addWidget(self._steps)
        self._actions = FlowLayout(h_spacing=8)
        self.body.addLayout(self._actions)

        # 下列四个按钮由首页直接连接，切换路线时沿用原实例和忙碌状态。
        self.guide_workspace_button = QPushButton("去工作台", self)
        self.guide_workspace_button.setObjectName("PrimaryButton")
        self.guide_launch_button = QPushButton("打开 ADOFAI", self)
        self.guide_launch_button.setToolTip("使用已保存的游戏目录启动游戏")
        self.guide_obs_launch_button = QPushButton("启动 OBS", self)
        self.guide_obs_launch_button.setToolTip("OBS 未运行时会启动它，随后在设置页自动测试连接")
        self.guide_obs_settings_button = QPushButton("OBS 设置", self)
        self.guide_obs_settings_button.setObjectName("GhostButton")
        self._navigation = {}
        for key in ("library", "mods", "online", "preview", "settings"):
            button = QPushButton(ACTIONS[key], self)
            button.clicked.connect(lambda checked=False, key=key: self.actionRequested.emit(key))
            self._navigation[key] = button
        for key in ("library", "online"):
            self._navigation[key].setObjectName("PrimaryButton")
        for button in (
            self.guide_workspace_button, self.guide_launch_button,
            self.guide_obs_launch_button, self.guide_obs_settings_button,
            *self._navigation.values(),
        ):
            button.hide()
        self.set_modules(MODULES)

    def set_modules(self, enabled: Iterable[str]) -> None:
        self._enabled = set(enabled)
        available = {
            "游玩": bool(self._enabled & {"local", "mods"}),
            "找谱": "online" in self._enabled,
            "创作": "create" in self._enabled,
        }
        for name, tab in self._tabs.items():
            tab.setVisible(available[name])
        current = self._routes.checkedButton()
        if current is None or current.isHidden():
            self._routes.setExclusive(False)
            if current is not None:
                current.setChecked(False)
            self._routes.setExclusive(True)
            for tab in self._tabs.values():
                if not tab.isHidden():
                    tab.setChecked(True)
                    break
        self._refresh()

    def _refresh(self) -> None:
        enabled = self._enabled
        nav = self._navigation
        current = self._routes.checkedButton()
        steps = []
        buttons = []
        if current is self._tabs["游玩"]:
            if "local" in enabled:
                steps.append("在「本地谱面」导入本地目录，双击谱面查看详情。")
                buttons.append(nav["library"])
            if "mods" in enabled:
                steps.append("需要模组时，先退出游戏，在「模组管理」核对游戏目录和 UMM 状态。")
                buttons.append(nav["mods"])
            if "local" in enabled:
                steps.append("打开 ADOFAI，在游戏中选择谱面开始游玩。")
                buttons.append(self.guide_launch_button)
        elif current is self._tabs["找谱"]:
            steps.extend(("在「在线 TUF」输入曲名或编号，点击「查询」。",
                          "打开详情，核对谱师、变体和评级，再决定是否下载。"))
            buttons.append(nav["online"])
            if "local" in enabled:
                steps.append("下载完成后，到「本地谱面」查看。")
                buttons.append(nav["library"])
        elif current is self._tabs["创作"]:
            steps.extend(("准备好视频和封面。需要录制时，可先设置 OBS。",
                          "去工作台添加素材，填写谱面和成绩，再预览文案。"))
            buttons.extend((self.guide_workspace_button, nav["preview"],
                            self.guide_obs_settings_button, self.guide_obs_launch_button))
            if "publish" in enabled:
                steps.append("投稿前在「设置」登录对应平台，回到工作台核对「提交前检查」。")
                buttons.append(nav["settings"])
        else:
            steps.append("在「功能与个性化」启用感兴趣的功能，即可查看上手路线。")

        self._steps.setText("\n".join(f"{i:02}  {step}" for i, step in enumerate(steps, 1)))
        # FlowLayout 也会为隐藏项计算间距，只放入当前路线的按钮。
        while self._actions.count():
            self._actions.takeAt(0).widget().hide()
        previous = next((tab for tab in reversed(self._tabs.values()) if not tab.isHidden()), None)
        for button in buttons:
            self._actions.addWidget(button)
            button.show()
            if previous is not None:
                self.setTabOrder(previous, button)
            previous = button
        self._actions.invalidate()
        self.updateGeometry()
