"""首页快捷设置与本次更新检查得到的公告。仅持久化已读标记。"""
from __future__ import annotations

import hashlib

from PySide6.QtCore import Qt
from PySide6.QtGui import QActionGroup
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QMenu, QPlainTextEdit, QPushButton, QVBoxLayout


class HomeControls(QMenu):
    def __init__(self, window):
        super().__init__(window.home.controls_button)
        self.host = window
        self.button = window.home.controls_button
        self.button.setMenu(self)
        self.themes = QActionGroup(self)
        for name, key in (("静夜星海", "dark"), ("破晓", "light"), ("跟随系统", "system")):
            action = self.addAction(name)
            action.setData(key)
            action.setCheckable(True)
            self.themes.addAction(action)
        self.themes.triggered.connect(lambda action: self.change("theme", action.data()))
        self.reduced = self.addAction("减少动态效果")
        self.reduced.setCheckable(True)
        self.reduced.triggered.connect(lambda checked: self.change("reduce_motion", checked))
        self.addAction("更多外观设置", lambda: window.open_page("settings", "appearance"))
        self.addSeparator()
        self.announcement = self.addAction("更新公告", self.show_announcement)
        self.addAction("软件更新", window._goto_update_section)
        self.aboutToShow.connect(self.sync)
        self.version = self.body = self.marker = ""
        self.sync()

    def sync(self):
        settings = self.host.settings
        for action in self.themes.actions():
            action.setChecked(settings.get("theme") == action.data())
        self.reduced.setChecked(bool(settings.get("reduce_motion")))
        unread = bool(self.marker and settings.get("read_announcement") != self.marker)
        self.button.setText("控制中心  ●" if unread else "控制中心")
        self.button.setAccessibleName("控制中心，有未读更新公告" if unread else "控制中心")
        self.announcement.setText("更新公告（未读）" if unread else "更新公告")
        self.announcement.setEnabled(bool(self.marker))

    def change(self, key, value):
        settings = self.host.settings
        old = settings.get(key)
        settings.set(key, value)
        try:
            settings.save()
        except (ValueError, OSError):
            settings.set(key, old)
            self.host.toast.show_message("设置未保存，请检查设置文件和目录权限。", "bad")
        else:
            if key in ("theme", "reduce_motion"):
                self.host._apply_theme()
        self.sync()

    def update_notice(self, result):
        self.version = str(result.get("latest") or "").strip()
        self.body = str(result.get("body") or "").strip()
        self.marker = ""
        if self.version and self.body:
            content = (self.version + "\n" + self.body).encode("utf-8", "replace")
            self.marker = hashlib.sha256(content).hexdigest()
        self.sync()

    def show_announcement(self):
        marker = self.marker
        if not marker:
            return
        dialog = QDialog(self.host)
        dialog.setWindowTitle("更新公告")
        dialog.resize(560, 400)
        layout = QVBoxLayout(dialog)
        heading = QLabel()
        heading.setTextFormat(Qt.PlainText)
        heading.setText(self.version[:80])
        heading.setWordWrap(True)
        layout.addWidget(heading)
        text = QPlainTextEdit()
        text.setReadOnly(True)
        text.setPlainText(self.body)
        layout.addWidget(text, 1)
        buttons = QHBoxLayout()
        read = self.host.settings.get("read_announcement") == marker
        toggle = QPushButton("标为未读" if read else "标为已读")
        toggle.setObjectName("PrimaryButton")
        toggle.clicked.connect(dialog.accept)
        buttons.addStretch()
        buttons.addWidget(toggle)
        close = QPushButton("关闭")
        close.clicked.connect(dialog.reject)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        if dialog.exec() and self.marker == marker:
            self.change("read_announcement", "" if read else marker)
        dialog.deleteLater()
