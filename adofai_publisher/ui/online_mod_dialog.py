from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QPlainTextEdit,
    QPushButton, QVBoxLayout,
)

from ..adofaitools import resource_page_url, version_items
from .widgets import ChoiceCombo


class OnlineModDialog(QDialog):
    """Read-only detail; switching versions never downloads or installs anything."""

    installRequested = Signal(object)
    bindingRequested = Signal(str)

    def __init__(self, item: dict[str, Any], detail: dict[str, Any],
                 installed: list[dict[str, Any]], local: dict[str, Any] | None,
                 parent=None) -> None:
        super().__init__(parent)
        self.item = dict(item)
        self.versions = version_items(detail)
        self.local = local
        self.setWindowTitle(f"资源详情 · {item.get('display_name') or item.get('slug')}")
        self.resize(800, 700)
        layout = QVBoxLayout(self)
        title = QLabel(str(detail.get("displayName") or item.get("display_name") or item.get("slug")))
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setObjectName("Value")
        layout.addWidget(title)
        self.description = QPlainTextEdit()
        self.description.setReadOnly(True)
        # Markdown/HTML from the site remains plain text: no embedded remote resources.
        self.description.setPlainText(str(detail.get("description") or detail.get("summary") or "未提供介绍。"))
        layout.addWidget(self.description, 1)
        self.meta = QLabel(
            f"资源类型：{item.get('resource_type') or 'MOD'}  ·  标识：{item.get('slug')}\n"
            f"下载：{detail.get('downloadCount', '未知')}  ·  更新：{detail.get('updatedAt') or '未知'}"
        )
        self.meta.setTextFormat(Qt.TextFormat.PlainText)
        self.meta.setWordWrap(True)
        layout.addWidget(self.meta)
        binding_row = QHBoxLayout()
        binding_row.addWidget(QLabel("关联本地 UMM 模组"))
        self.binding_combo = ChoiceCombo()
        self.binding_combo.addItem("不关联 / 未可靠匹配", "")
        for mod in installed:
            self.binding_combo.addItem(f"{mod['id']} · {mod.get('version') or '版本未知'}", mod["id"])
        if local:
            self.binding_combo.setCurrentIndex(max(0, self.binding_combo.findData(local["id"])))
        self.binding_combo.setEnabled(item.get("resource_type", "MOD") == "MOD")
        binding_row.addWidget(self.binding_combo, 1)
        self.bind_button = QPushButton("保存关联")
        self.bind_button.setEnabled(self.binding_combo.isEnabled())
        self.bind_button.clicked.connect(lambda: self.bindingRequested.emit(self.binding_combo.currentData() or ""))
        binding_row.addWidget(self.bind_button)
        layout.addLayout(binding_row)
        channel_row = QHBoxLayout()
        channel_row.addWidget(QLabel("版本类型（作者定义）"))
        self.channel_combo = ChoiceCombo()
        self.channel_combo.addItem("全部版本类型", None)
        types = sorted({v["version_type"] for v in self.versions if v["version_type"]})
        for value in types:
            self.channel_combo.addItem(value, value)
        if any(not v["version_type"] for v in self.versions):
            self.channel_combo.addItem("未标注类型", "")
        channel_row.addWidget(self.channel_combo, 1)
        self.channel_hint = QLabel("无统一稳定 / 测试语义；选择类型仅过滤版本，不自动安装。"
                                   if types else "接口未提供版本类型；不推测稳定 / 测试通道。")
        self.channel_hint.setObjectName("Faint")
        self.channel_hint.setWordWrap(True)
        layout.addLayout(channel_row)
        layout.addWidget(self.channel_hint)
        self.version_combo = ChoiceCombo()
        layout.addWidget(self.version_combo)
        self.file_combo = ChoiceCombo()
        layout.addWidget(self.file_combo)
        self.version_text = QPlainTextEdit()
        self.version_text.setReadOnly(True)
        layout.addWidget(self.version_text, 1)
        self.compare_label = QLabel()
        self.compare_label.setWordWrap(True)
        self.compare_label.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.compare_label)
        actions = QHBoxLayout()
        website = QPushButton("在网站查看")
        website.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(resource_page_url(
            str(item.get("resource_type") or "MOD"), str(item.get("slug") or "")))))
        actions.addWidget(website)
        actions.addStretch(1)
        self.install_button = QPushButton("下载所选文件并安装")
        self.install_button.setObjectName("TaskAction")
        self.install_button.clicked.connect(self._request_install)
        actions.addWidget(self.install_button)
        layout.addLayout(actions)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.channel_combo.currentIndexChanged.connect(self._fill_versions)
        self.version_combo.currentIndexChanged.connect(self._fill_files)
        self.file_combo.currentIndexChanged.connect(self._update_install_enabled)
        self._fill_versions()

    def _fill_versions(self, *_args) -> None:
        selected_type = self.channel_combo.currentData()
        self.version_combo.blockSignals(True)
        self.version_combo.clear()
        self.version_combo.addItem("请选择版本…", None)
        for version in self.versions:
            if selected_type is not None and version["version_type"] != selected_type:
                continue
            label = f"{version['version']} · {version['version_type'] or '未标注类型'}"
            self.version_combo.addItem(label, version)
        self.version_combo.setCurrentIndex(0)
        self.version_combo.blockSignals(False)
        self._fill_files()

    def _fill_files(self, *_args) -> None:
        version = self.version_combo.currentData()
        self.file_combo.clear()
        self.file_combo.addItem("请选择文件…", None)
        if version:
            for file in version["files"]:
                if str(file.get("status") or "") not in {"", "READY"}:
                    continue
                if not (file.get("downloadUrl") or file.get("sourceUrl") or file.get("url")):
                    continue
                self.file_combo.addItem(str(file.get("name") or "未命名文件"), file)
            self.version_text.setPlainText(
                f"发布时间：{version['published_at'] or '未知'}\n\n{version['changelog'] or '未提供更新说明。'}")
            self.compare_label.setText(f"本地：{(self.local or {}).get('version') or '未关联 / 未知'} · "
                                       f"所选：{version['version']} · 请自行核对兼容性。")
        else:
            self.version_text.setPlainText("请选择一个版本。" if self.versions else "接口未返回版本列表。")
            self.compare_label.clear()
        self._update_install_enabled()

    def _update_install_enabled(self, *_args) -> None:
        self.install_button.setEnabled(bool(self.version_combo.currentData() and self.file_combo.currentData()))
        self.install_button.setText("手动替换所选版本" if self.local else "下载并安装所选版本")

    def _request_install(self) -> None:
        version, file = self.version_combo.currentData(), self.file_combo.currentData()
        if not version or not file:
            return
        self.installRequested.emit({**self.item, "version": version["version"],
                                    "selected_version_id": version["id"],
                                    "version_type": version["version_type"],
                                    "download_url": str(file.get("downloadUrl") or file.get("sourceUrl") or file.get("url")),
                                    "file_name": str(file.get("name") or "")})
