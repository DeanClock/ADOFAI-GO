"""用真实扫描 worker 和本次新建的合成谱面验收合作取消。"""

from __future__ import annotations

import json
import threading
import time
import zipfile
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDockWidget, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from adofai_publisher.level_library import LevelLibraryDB
from adofai_publisher.workers import LevelScanWorker
from tools.preview_feedback import FeedbackPreview


class ScanCancelPreview(FeedbackPreview):
    def _install(self) -> None:
        self.worker: LevelScanWorker | None = None
        self.thread: Any = None
        if Path(self.window.library_db.path).resolve().parent != self.profile:
            raise ValueError("扫描取消预览只允许使用本次临时谱面库")
        self.levels = self.profile / "scan-cancel-levels"
        self.levels.mkdir()
        self.expected_count = 96
        for index in range(self.expected_count):
            payload = json.dumps({
                "angleData": [0, 90, 180, 270],
                "settings": {"song": f"合成取消谱面 {index + 1:03d}",
                             "artist": "合成曲师", "author": "合成谱师", "bpm": 180},
                "actions": [],
            }, ensure_ascii=False).encode("utf-8")
            if index < 72:
                folder = self.levels / f"合成谱面 {index + 1:03d}"
                folder.mkdir()
                (folder / "level.adofai").write_bytes(payload)
            else:
                with zipfile.ZipFile(self.levels / f"合成压缩谱面 {index + 1:03d}.zip", "w") as archive:
                    archive.writestr("level.adofai", payload)
        self._source_bytes = self.source_snapshot()
        self._library_before: bytes | None = None
        self.terminals: list[str] = []
        self.scan_started = threading.Event()
        self.scanned_count = 0
        self._terminal_message = ""
        original = LevelLibraryDB._scan_chart
        controller = self

        def paced_scan(db: LevelLibraryDB, *args: Any, **kwargs: Any) -> None:
            # 仅延缓本次合成扫描，留出人工操作时间；扫描与取消仍走生产代码。
            if Path(db.path).resolve() == Path(controller.window.library_db.path).resolve():
                controller.scan_started.set()
                time.sleep(0.04)
                original(db, *args, **kwargs)
                controller.scanned_count += 1
            else:
                original(db, *args, **kwargs)

        self._replace(LevelLibraryDB, "_scan_chart", paced_scan)
        self.window.open_page("library", "local")
        self.window.setWindowTitle("ADOFAI GO · 隔离源码验收 · 扫描取消")

    def _build_controls(self) -> None:
        dock = QDockWidget("离线合成验收 · 只操作本次临时资料", self.window)
        dock.setFeatures(QDockWidget.DockWidgetFeature.NoDockWidgetFeatures)
        content = QWidget(dock)
        layout = QVBoxLayout(content)
        description = QLabel(
            "开始真实扫描 72 张目录谱面与 24 个 ZIP（约 4 秒），期间点击取消。"
            "取消后应无部分入库、源文件不变且线程结束；之后可再次开始并等待完成。",
            content,
        )
        description.setWordWrap(True)
        layout.addWidget(description)
        buttons = QHBoxLayout()
        self.action_button = QPushButton("开始合成扫描", content)
        self.action_button.setObjectName("PrimaryButton")
        self.action_button.clicked.connect(self.activate)
        buttons.addWidget(self.action_button)
        self.cancel_button = QPushButton("取消扫描", content)
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self.cancel)
        buttons.addWidget(self.cancel_button)
        self.check_button = QPushButton("核对合成资料", content)
        self.check_button.clicked.connect(self.check_sources)
        buttons.addWidget(self.check_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        self.result = QLabel("合成资料已准备，尚未开始扫描。", content)
        self.result.setWordWrap(True)
        layout.addWidget(self.result)
        dock.setWidget(content)
        self.window.addDockWidget(Qt.DockWidgetArea.TopDockWidgetArea, dock)

    def source_snapshot(self) -> dict[str, bytes]:
        return {path.relative_to(self.levels).as_posix(): path.read_bytes()
                for path in self.levels.rglob("*") if path.is_file()}

    def _library_bytes(self) -> bytes | None:
        path = Path(self.window.library_db.path)
        return path.read_bytes() if path.exists() else None

    def allows(self, worker: Any) -> bool:
        return (not self._closing and type(worker) is LevelScanWorker
                and Path(worker.directory).resolve() == self.levels
                and Path(worker.library_path).resolve() == Path(self.window.library_db.path).resolve())

    def import_directory(self) -> None:
        self.activate()

    def start_upload(self) -> None:
        self.window._preview_notice()

    def activate(self) -> None:
        if self._closing or self.worker is not None:
            return
        self._library_before = self._library_bytes()
        self.terminals = []
        self._terminal_message = ""
        self.scan_started.clear()
        self.scanned_count = 0
        self.worker = LevelScanWorker(str(self.window.library_db.path), str(self.levels))
        self.action_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.check_button.setEnabled(False)
        self.result.setText("正在扫描合成目录与 ZIP，可点击取消扫描…")
        self.thread = self.window._start_worker(
            self.worker, on_finished=self._finished, on_failed=self._failed,
            on_cancelled=self._cancelled, on_thread_finished=self._thread_finished,
        )

    def cancel(self) -> None:
        if self.worker is None or self._closing:
            return
        self.cancel_button.setEnabled(False)
        self.result.setText("正在取消，等待实际扫描线程退出…")
        self.worker.cancel()

    def _finished(self, payload: dict[str, Any]) -> None:
        self.terminals.append("finished")
        self.window._on_scan_finished(payload)
        self._terminal_message = f"扫描完成：{payload['count']} 项；"

    def _failed(self, message: str) -> None:
        self.terminals.append("failed")
        self._terminal_message = f"扫描失败：{message}；"

    def _cancelled(self, _message: str) -> None:
        self.terminals.append("cancelled")
        unchanged = self._library_bytes() == self._library_before
        self._terminal_message = ("扫描已取消；谱面库未写入部分结果；" if unchanged
                                  else "核对失败：取消后谱面库内容发生改变；")

    def _thread_finished(self) -> None:
        # _start_worker 在原生线程实际停止后才把此回调转发到 UI 线程。
        self.worker = None
        self.cancel_button.setEnabled(False)
        self.action_button.setEnabled(not self._closing)
        self.check_button.setEnabled(True)
        self.check_sources()

    def check_sources(self) -> None:
        if self.worker is not None:
            return
        unchanged = self.source_snapshot() == self._source_bytes
        terminal_ok = len(self.terminals) <= 1
        source_text = "合成源文件字节与路径一致" if unchanged else "核对失败：合成源文件发生改变"
        terminal_text = "单一终态；" if self.terminals and terminal_ok else ""
        if not terminal_ok:
            terminal_text = "核对失败：出现多个终态；"
        self.result.setText(f"{self._terminal_message}{terminal_text}{source_text}；线程已结束，可再次扫描。")

    def close(self) -> bool:
        self._closing = True
        if self.worker is not None:
            self.worker.cancel()
        if self.thread is not None and self.thread.isRunning():
            self.thread.quit()
            self.thread.wait(6000)
            if self.thread.isRunning():
                return False
        # 即使关闭时超时，也必须等真实线程结束后才恢复进程内延时包装。
        for owner, name, original in reversed(self._restores):
            setattr(owner, name, original)
        self._restores.clear()
        return True
