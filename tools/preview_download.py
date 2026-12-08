"""仅在隔离预览进程内模拟下载失败、重试与延迟线程退出。"""

from __future__ import annotations

import time
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDockWidget, QHBoxLayout, QLabel, QPushButton, QWidget

from adofai_publisher.models import LevelInfo
from adofai_publisher.workers import ChartDownloadWorker
from tools.preview_feedback import FeedbackPreview


class DownloadPreview(FeedbackPreview):
    def _install(self) -> None:
        from adofai_publisher.ui import main_window

        attempts: dict[int, int] = {}

        class OfflineDownloadWorker(ChartDownloadWorker):
            def run(self) -> None:
                key = int(self.level.tuf_id or 0)
                attempts[key] = attempts.get(key, 0) + 1
                if attempts[key] == 1:
                    self.failed.emit("合成首次失败：请立即重试；旧线程将延迟 4 秒退出。")
                    # 终态已送到 UI，但旧线程尚未完成；不访问真实网络或文件。
                    self._cancel_event.wait(4)
                    self.progress.emit({"received": 999, "total": 1000})
                    self.log.emit("过期线程的合成日志，不应覆盖新任务")
                    return
                self.stage.emit("download")
                # 留出充足的人工窗口等待旧线程退出并操作取消；自动回归仍会
                # 在 4.5 秒后触发取消，不必等待该合成超时。
                for value in range(300):
                    if self._cancel_event.wait(0.1):
                        # 留出可观察的“正在取消”状态，仍由当前 worker 合作退出。
                        time.sleep(0.35)
                        self.cancelled.emit("合成下载已取消，未访问真实文件")
                        return
                    self.progress.emit({"received": value + 1, "total": 300})
                self.failed.emit("合成超时结束：可再次重试并检查取消。")

        self.offline_worker_type = OfflineDownloadWorker
        self._replace(main_window, "ChartDownloadWorker", OfflineDownloadWorker)
        self._next_id = 995000
        self.window.open_page("library", "local")
        self.window.setWindowTitle("ADOFAI GO · 隔离源码验收 · 下载重试与取消")

    def _build_controls(self) -> None:
        dock = QDockWidget("离线合成验收 · 仅本次临时资料", self.window)
        dock.setFeatures(QDockWidget.DockWidgetFeature.NoDockWidgetFeatures)
        content = QWidget(dock)
        layout = QHBoxLayout(content)
        description = QLabel(
            "添加任务后首次会失败：立即点“重试”，再等旧线程退出，点“取消”。"
            "新任务应停止；取消按钮在“正在取消”时禁用。全程无联网和文件下载。",
            content,
        )
        description.setWordWrap(True)
        layout.addWidget(description, 1)
        self.action_button = QPushButton("添加合成失败任务", content)
        self.action_button.clicked.connect(self.activate)
        layout.addWidget(self.action_button)
        dock.setWidget(content)
        self.window.addDockWidget(Qt.DockWidgetArea.TopDockWidgetArea, dock)

    def activate(self) -> None:
        if self._closing:
            return
        self._next_id += 1
        self.window._download_library_card(
            LevelInfo(tuf_id=self._next_id, song=f"合成重试任务 {self._next_id - 995000}")
        )
        self.window._show_download_tasks()

    def allows(self, worker: Any) -> bool:
        return not self._closing and isinstance(worker, self.offline_worker_type)
