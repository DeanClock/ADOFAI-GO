"""按当前页面提供离线指引和可预览的反馈模板。"""
from __future__ import annotations

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication, QTextCursor
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QDialog, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout,
)

from ..feedback import build_feedback, page_label
from .dialog_layout import DialogActionLayout, DialogLayoutController, scrollable_dialog_body
from .widgets import Card, ChoiceCombo

ISSUES = "https://github.com/DeanClock/ADOFAI-GO/issues"

# 只使用程序内固定的页面键，不从标题、账号状态、草稿或日志提取文字。
_GUIDES = {
    "home": ("从哪里开始", "设置", "", "",
             ("只管理本地谱面，可以选择「轻量游玩」，无需登录。",
              "想找谱、下载或管理模组，可以选择「谱面探索」。",
              "需要制作视频或投稿，可选「视频创作」或「完整体验」。",
              "以后可在「设置 → 功能与个性化」更改方案和首页布局。")),
    "local": ("导入本地谱面", "谱面库", "library", "local",
              ("在「本地谱面」选择「导入本地目录」，选中存放谱面的文件夹。",
               "等扫描完成，双击谱面卡片查看详情。",
               "找不到条目时，先在「谱面库工具」中重置筛选。")),
    "online": ("找谱与下载", "在线 TUF", "library", "online",
               ("在「在线 TUF」输入曲名或编号，点击「查询」。",
                "打开详情，核对谱师、变体和评级，再选择下载。",
                "在下载任务中心查看进度。下载完成后，到「本地谱面」查看。")),
    "mods": ("管理模组", "模组", "umm", "local",
             ("先退出游戏，在「UMM 与本地模组」核对游戏安装目录。",
              "检查 UMM 状态，再从「已安装模组」选择安装本地模组。",
              "只安装来源可信的模组。安装或更新后重新启动游戏。")),
    "create": ("视频与文案", "工作台", "workspace", "",
               ("在工作台选择视频与封面，接着填写谱面和成绩。",
                "在最后一步核对并复制文案。只做文案时不需要投稿。",
                "需要投稿时，先启用「投稿发布」，到「设置 → 账号与浏览器」登录，再核对提交前检查。")),
    "update": ("检查更新", "更新与关于", "settings", "about",
               ("在「设置 → 更新与关于」点击「检查更新」。",
                "官方仓库优先检查国内 CNB，玩家无需登录。国内源不可用时可通过 GitHub 下载。",
                "校验通过后，在关闭窗口时决定是否安装。若校验失败，请勿运行该文件。")),
    "data": ("备份与排错", "数据安全", "settings", "data",
             ("备份用于自己恢复资料，不适合公开分享。谱面和媒体文件需另行保管。",
              "反馈问题时，先复制反馈模板并补充复现步骤。",
              "需要提供日志时，到「数据安全」预览脱敏诊断包。仍可能含谱面名称等信息，请检查后自行决定是否分享。")),
}


def current_location(window):
    widget = window.stack.currentWidget()
    key = next((k for k, page in window.pages.items() if page is widget), "")
    section = ""
    if key == "settings":
        section = widget.current_tab
    elif key == "library":
        section = "local" if widget.stack.currentIndex() == 1 else "online"
    elif key == "umm":
        section = "online" if widget.stack.currentIndex() == 1 else "local"
    elif key == "workspace":
        section = widget.current_stage
    return key, section


def _topic(page, section):
    if page == "library":
        return section
    if page == "settings":
        return {"about": "update", "data": "data", "obs": "create"}.get(section, "home")
    return {"umm": "mods", "workspace": "create", "preview": "create", "history": "create"}.get(page, "home")


def _button(text, slot):
    button = QPushButton(text)
    button.setAutoDefault(False)
    button.setObjectName("GhostButton")
    button.clicked.connect(slot)
    return button


def _hint(text):
    label = QLabel(text)
    label.setWordWrap(True)
    label.setObjectName("CardHint")
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label


class HelpDialog(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("帮助与反馈")
        self.resize(660, 560)
        self.page, self.section = current_location(window)
        self._enabled = window.modules.enabled
        outer = QVBoxLayout(self)
        outer.addWidget(_hint("当前位置 · " + page_label(self.page, self.section)))
        tabs = DialogActionLayout()
        self.tabs = QButtonGroup(self)
        for index, text in enumerate(("快速上手", "反馈问题", "功能建议")):
            tab = QPushButton(text)
            tab.setObjectName("SegmentButton")
            tab.setAutoDefault(False)
            tab.setCheckable(True)
            self.tabs.addButton(tab, index)
            tabs.addWidget(tab)
        outer.addLayout(tabs)
        self.scroll, body = scrollable_dialog_body(outer)
        self.guide = Card("操作指引")
        self.topic = ChoiceCombo()
        self.topic.setAccessibleName("选择帮助主题")
        for key, (title, *_) in _GUIDES.items():
            self.topic.addItem(title, key)
        self.topic.setCurrentIndex(self.topic.findData(_topic(self.page, self.section)))
        self.guide.body.addWidget(self.topic)
        self.steps = QLabel()
        self.steps.setWordWrap(True)
        self.steps.setTextFormat(Qt.TextFormat.PlainText)
        self.steps.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.guide.body.addWidget(self.steps)
        self.go = _button("", self._navigate)
        self.guide.body.addWidget(self.go, 0, Qt.AlignmentFlag.AlignLeft)
        self.topic.currentIndexChanged.connect(self._show_guide)
        self._show_guide()
        body.addWidget(self.guide)
        self.feedback = Card("复制内容预览", "复制后请在反馈渠道补充细节。请勿公开账号、密钥、文件路径或备份。")
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setTabChangesFocus(True)
        self.preview.setAccessibleName("将复制的反馈模板")
        self.preview.setMinimumHeight(self.preview.fontMetrics().lineSpacing() * 6 + 24)
        self.feedback.body.addWidget(self.preview)
        self.diagnostics = QCheckBox("附加环境摘要（可选）")
        self.diagnostics.toggled.connect(self._refresh)
        self.feedback.body.addWidget(self.diagnostics)
        self.feedback.body.addWidget(_hint("仅列系统、程序位数、运行方式和组件版本，不读取日志或账号。"))
        body.addWidget(self.feedback)
        body.addStretch()
        self.status = _hint("")
        outer.addWidget(self.status)
        actions = DialogActionLayout()
        self.copy = _button("复制反馈模板", self._copy)
        self.copy.setObjectName("PrimaryButton")
        self.issues = _button("打开 GitHub Issues", self._open_issues)
        self.issues.setToolTip("仅打开公开问题列表，不发送任何反馈内容")
        self.close_button = _button("关闭", self.reject)
        for button in (self.copy, self.issues, self.close_button):
            actions.addWidget(button)
        outer.addLayout(actions)
        self.tabs.idClicked.connect(self._switch)
        self.tabs.button(0).setChecked(True)
        self._switch(0)
        self._layout_controller = DialogLayoutController(self)

    def _show_guide(self):
        key = self.topic.currentData()
        _, title, _, _, steps = _GUIDES[key]
        self.steps.setText("\n\n".join(f"{n:02}   {step}" for n, step in enumerate(steps, 1)))
        self._configure = key == "home" or (key in {"local", "online", "mods", "create"} and key not in self._enabled)
        self.go.setText("打开功能与个性化" if self._configure else "前往" + title)

    def _navigate(self):
        window = self.parentWidget()
        _, _, page, section, _ = _GUIDES[self.topic.currentData()]
        configure = self._configure
        self.accept()
        if configure:
            window._manage_modules()
        else:
            window.open_page(page, section)

    def _switch(self, index):
        feedback = index != 0
        self.guide.setVisible(not feedback)
        self.feedback.setVisible(feedback)
        self.copy.setVisible(feedback)
        self.issues.setVisible(feedback)
        self.scroll.verticalScrollBar().setValue(0)
        if feedback:
            self._refresh()
        else:
            self.status.setText("按 F1 可从主窗口打开帮助。遇到问题时，切换到「反馈问题」。")

    def _refresh(self):
        self.preview.setPlainText(build_feedback(self.page, self.section,
                                                diagnostics=self.diagnostics.isChecked(),
                                                suggestion=self.tabs.checkedId() == 2))
        if self.diagnostics.isChecked():
            self.preview.moveCursor(QTextCursor.MoveOperation.End)
        self.status.setText("仅在本机生成。打开 GitHub 后，请自行粘贴、检查并提交。")

    def _copy(self):
        try:
            QGuiApplication.clipboard().setText(self.preview.toPlainText())
        except RuntimeError:
            self.status.setText("未能写入剪贴板，请选中预览内容手动复制。")
            return
        self.status.setText("已复制。可以粘贴到已有反馈渠道，或在 GitHub 新建问题。")

    def _open_issues(self):
        if not QDesktopServices.openUrl(QUrl(ISSUES)):
            self.status.setText("未打开浏览器，请手动访问 " + ISSUES)
