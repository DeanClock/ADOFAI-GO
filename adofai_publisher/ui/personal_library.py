"""本地谱面个人操作。菜单打开时固定目标，避免弹窗期间列表刷新后误改别的谱面。"""
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QInputDialog, QMenu, QMessageBox


class PersonalMenu(QMenu):
    requested = Signal(list, str, str)

    def __init__(self, page):
        super().__init__("收藏与备注", page)
        self.page = page
        self.keys = []
        self.folders = []
        self.memberships = []
        self.note_text = ""
        self.star = self.addAction("添加星标", self._star)
        self.add = self.addAction("加入收藏夹…", lambda: self._edit("add"))
        self.remove = self.addAction("移出收藏夹…", lambda: self._edit("remove"))
        self.note = self.addAction("个人备注…", lambda: self._edit("note"))
        self.addSeparator()
        self.addAction("新建收藏夹…", lambda: self._edit("create"))
        self.rename = self.addAction("重命名收藏夹…", lambda: self._edit("rename"))
        self.delete = self.addAction("删除收藏夹…", lambda: self._edit("delete"))
        self.aboutToShow.connect(self._prepare)

    def _prepare(self):
        self.keys = self.page.selected_local_keys()
        selected = set(self.keys)
        entries = [e for e in self.page._local_entries if e.get("key") in selected]
        self.folders = self.page.personal_folders
        self.memberships = sorted({name for e in entries for name in e.get("favorite_folders", [])})
        self.note_text = entries[0].get("personal_note", "") if len(entries) == 1 else ""
        self.unstar = bool(entries) and all(e.get("starred") for e in entries)
        count = f"（{len(entries)} 张）" if len(entries) > 1 else ""
        self.star.setText(("取消星标" if self.unstar else "添加星标") + count)
        self.star.setEnabled(bool(entries))
        self.add.setEnabled(bool(entries))
        self.remove.setEnabled(bool(self.memberships))
        self.note.setEnabled(len(entries) == 1)
        self.rename.setEnabled(bool(self.folders))
        self.delete.setEnabled(bool(self.folders))

    def _star(self):
        self.requested.emit(self.keys, "unstar" if self.unstar else "star", "")

    def _edit(self, action):
        title = {"add": "加入收藏夹", "remove": "移出收藏夹", "note": "个人备注",
                 "create": "新建收藏夹", "rename": "重命名收藏夹", "delete": "删除收藏夹"}[action]
        keys = self.keys if action in ("add", "remove", "note") else []
        dlg = QInputDialog(self.page)
        dlg.setWindowTitle(title)
        dlg.setOkButtonText("确定")
        dlg.setCancelButtonText("取消")
        dlg.setMinimumWidth(360)
        if action == "note":
            dlg.setOption(QInputDialog.UsePlainTextEditForTextInput)
            dlg.setLabelText("仅保存在本地谱面库，清空可移除备注")
            dlg.setTextValue(self.note_text)
            dlg.resize(480, 300)
        elif action == "create":
            dlg.setLabelText("收藏夹名称")
        else:
            names = self.memberships if action == "remove" else self.folders
            dlg.setLabelText(f"已选 {len(keys)} 张，选择或输入新收藏夹名称" if action == "add"
                             else "选择收藏夹")
            if names:
                dlg.setComboBoxItems(names)
                dlg.setComboBoxEditable(action == "add")
                current = str(self.page.personal_filter.currentData() or "")
                if current.startswith("folder:") and current[7:] in names:
                    dlg.setTextValue(current[7:])
        try:
            if not dlg.exec():
                return
            value = dlg.textValue()
            if action == "rename":
                keys = [value]
                dlg.setComboBoxItems([])
                dlg.setLabelText("新名称")
                dlg.setTextValue(value)
                if not dlg.exec():
                    return
                value = dlg.textValue()
            elif action == "delete":
                box = QMessageBox(dlg)
                box.setTextFormat(Qt.PlainText)
                box.setWindowTitle(title)
                box.setText(f"删除收藏夹「{value}」？谱面、星标、备注和其他收藏夹均会保留。")
                box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
                box.setDefaultButton(QMessageBox.No)
                if box.exec() != QMessageBox.Yes:
                    return
            self.requested.emit(keys, action, value)
        finally:
            dlg.deleteLater()
