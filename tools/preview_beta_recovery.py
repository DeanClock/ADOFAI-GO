"""仅在新建临时目录中演示坏数据保全与受保护写入。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDockWidget, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from adofai_publisher.models import Draft, LevelInfo
from adofai_publisher.wizard_state import draft_recovery_info


def synthetic_sources() -> dict[str, bytes]:
    draft = Draft(title="合成损坏草稿；原文必须保留").to_dict()
    draft["speed"] = "synthetic-bad-speed"
    return {
        "draft.json": json.dumps(draft, ensure_ascii=False).encode("utf-8"),
        "records.json": b'{"records":[{"title":"Synthetic recovery"},',
        "level_library.json": b'{"entries":null}',
    }


def seed_recovery_preview(profile: Path) -> None:
    # 调用方刚用 mkdtemp 创建；独占写入，绝不覆盖任何既有文件。
    for name, payload in synthetic_sources().items():
        with (profile / name).open("xb") as stream:
            stream.write(payload)


class RecoveryPreview:
    def __init__(self, window: Any, profile: Path, scenario: str):
        self.window = window
        self.profile = profile
        self._closing = False
        self.window._save_timer.stop()
        self.window.setWindowTitle("ADOFAI GO · 隔离源码验收 · 数据恢复与保全")
        dock = QDockWidget("离线合成验收 · 只操作本次临时资料", window)
        dock.setFeatures(QDockWidget.DockWidgetFeature.NoDockWidgetFeatures)
        content = QWidget(dock)
        layout = QVBoxLayout(content)
        hint = QLabel(
            "本次已放入三份合成坏数据，程序应能正常打开。"
            "保存新草稿／历史前会先备份原文；坏谱面库继续拒绝覆盖。"
            "下方按钮可重复核对，不涉及你的真实资料。"
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        buttons = QHBoxLayout()
        for title, callback in (("安全保存新草稿", self.save_draft),
                                ("保存历史并核对原文", self.save_history),
                                ("核对坏谱面库保护", self.check_library)):
            button = QPushButton(title)
            button.clicked.connect(callback)
            buttons.addWidget(button)
        layout.addLayout(buttons)
        self.result = QLabel("启动恢复已完成；三份合成原文保持不变。")
        self.result.setWordWrap(True)
        layout.addWidget(self.result)
        dock.setWidget(content)
        window.addDockWidget(Qt.DockWidgetArea.TopDockWidgetArea, dock)
        window._show_data_recovery_status()

    def _has_original(self, name: str, backup_path: str) -> bool:
        if not backup_path:
            return False
        backup = Path(backup_path)
        return (backup.parent == self.profile and backup.is_file()
                and backup.read_bytes() == synthetic_sources()[name])

    def save_draft(self):
        self.window._save_timer.stop()
        if self.window._persist_draft():
            backup = str(draft_recovery_info().get("backup_path") or "")
            if self._has_original("draft.json", backup):
                self.result.setText("草稿已保存；已逐字节核对损坏原文备份一致。")
            else:
                self.result.setText("草稿备份核对未通过，请保留当前临时目录检查。")

    def save_history(self):
        ok, _ = self.window._write_history("add", {"title": "仅本次合成的新历史", "status": "draft"})
        if ok:
            self.window._refresh_history()
            if self._has_original("records.json", self.window.db.recovery_backup_path):
                self.result.setText("历史已保存；已逐字节核对损坏原文备份一致。")
            else:
                self.result.setText("历史备份核对未通过，请保留当前临时目录检查。")

    def check_library(self):
        self.window.library_db.upsert(LevelInfo(tuf_id=999999, song="合成拒写条目"),
                                      self.profile / "absent-synthetic.adofai")
        rejected = self.window._save_library() is False
        unchanged = ((self.profile / "level_library.json").read_bytes()
                     == synthetic_sources()["level_library.json"])
        self.result.setText("坏谱面库已拒绝覆盖；原文字节完全一致。" if rejected and unchanged
                            else "谱面库保护核对未通过，请保留当前临时目录检查。")

    def allows(self, _worker):
        return False

    def close(self):
        self._closing = True
        return True
