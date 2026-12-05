from __future__ import annotations

import json
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QDockWidget,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


SCENARIOS = ("upload-login-cancel", "archive-import", "batch-stop")


class _OfflinePage:
    def __init__(self, context: "_OfflineContext") -> None:
        self.context = context
        self.url = "about:blank"
        self._listeners: dict[str, list[Any]] = {}

    def on(self, event: str, callback: Any) -> None:
        self._listeners.setdefault(event, []).append(callback)

    def is_closed(self) -> bool:
        return self.context.closed.is_set()

    def goto(self, *_args: Any, **_kwargs: Any) -> None:
        self._check_open()
        self.url = "https://passport.bilibili.com/offline-preview"

    def wait_for_timeout(self, milliseconds: float) -> None:
        self.context.closed.wait(milliseconds / 1000)
        self._check_open()

    def _check_open(self) -> None:
        if self.is_closed():
            from playwright.sync_api import Error

            raise Error("Target page, context or browser has been closed")


class _OfflineContext:
    def __init__(self, controller: "FeedbackPreview") -> None:
        self.controller = controller
        self.closed = threading.Event()
        self.page = _OfflinePage(self)
        self._listeners: dict[str, list[Any]] = {}

    def on(self, event: str, callback: Any) -> None:
        self._listeners.setdefault(event, []).append(callback)

    @property
    def pages(self) -> list[_OfflinePage]:
        return [] if self.closed.is_set() else [self.page]

    def new_page(self) -> _OfflinePage:
        self.page._check_open()
        return self.page

    def cookies(self, *_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        self.page._check_open()
        return []

    def close(self) -> None:
        self.closed.set()
        self.controller.browserClosed.emit(self)


class _OfflinePlaywright:
    def __enter__(self) -> "_OfflinePlaywright":
        return self

    def __exit__(self, *_args: Any) -> bool:
        return False


class FeedbackPreview(QObject):
    browserRequested = Signal(object)
    browserClosed = Signal(object)

    def __init__(self, window: Any, profile: Path, scenario: str) -> None:
        super().__init__(window)
        self.window = window
        self.profile = profile.resolve()
        self.scenario = scenario
        self.levels = self.profile / "feedback-levels"
        self.browser: QDialog | None = None
        self.context: _OfflineContext | None = None
        self.server: ThreadingHTTPServer | None = None
        self.server_thread: threading.Thread | None = None
        self._server_stopping = threading.Event()
        self._request_count = 0
        self._closing = False
        self._handler_threads: set[threading.Thread] = set()
        self._handlers_lock = threading.Lock()
        self._restores: list[tuple[Any, str, Any]] = []
        self.browserRequested.connect(self._show_browser)
        self.browserClosed.connect(self._close_browser)
        try:
            self._install()
            self._build_controls()
        except BaseException:
            self.close()
            raise

    def _replace(self, owner: Any, name: str, value: Any) -> None:
        self._restores.append((owner, name, getattr(owner, name)))
        setattr(owner, name, value)

    def _install(self) -> None:
        if self.scenario == "upload-login-cancel":
            from playwright import sync_api
            from adofai_publisher import workers

            self._replace(sync_api, "sync_playwright", _OfflinePlaywright)
            self._replace(workers, "launch_context", self._launch_browser)
            video = self.profile / "离线合成视频.mp4"
            video.write_bytes(b"offline synthetic video")
            self.window.draft.video_path = str(video)
            self.window.draft.title = "离线合成验收 · 登录取消"
            self.window.workspace.load_draft(self.window.draft)
            self.window._validate = lambda: []
            self.window.open_page("workspace", "", stage="publish")
        elif self.scenario == "archive-import":
            self._prepare_archives()
            self.window.open_page("library", "local")
        elif self.scenario == "batch-stop":
            self._prepare_batch()
            self._start_server()
            self.window.open_page("library", "local")
        self.window.setWindowTitle(f"ADOFAI GO · 隔离源码验收 · {self.scenario}")

    def _build_controls(self) -> None:
        descriptions = {
            "upload-login-cancel": (
                "开始后会打开合成登录窗口。关闭它或点击“取消并关闭浏览器”，"
                "应恢复可重试状态；未执行真实登录或投稿。",
                "开始登录取消验收",
            ),
            "archive-import": (
                "导入同名目录和 ZIP：The Last Page 应保留两张不同谱面，"
                "Identical Copy 的相同解压副本只入库一次。可重复导入检查幂等性。",
                "导入合成目录与 ZIP",
            ),
            "batch-stop": (
                "打开助手并自动搜索：首条快速返回，后续本机请求故意延迟。"
                "停止应中断当前请求；关闭、X、Esc 应先停止再关闭。",
                "打开批量绑定助手",
            ),
        }
        description, action_text = descriptions[self.scenario]
        dock = QDockWidget("离线合成验收 · 仅本次临时资料", self.window)
        dock.setFeatures(QDockWidget.DockWidgetFeature.NoDockWidgetFeatures)
        content = QWidget(dock)
        layout = QHBoxLayout(content)
        label = QLabel(description, content)
        label.setWordWrap(True)
        layout.addWidget(label, 1)
        action = QPushButton(action_text, content)
        action.setObjectName("PrimaryButton")
        action.clicked.connect(self.activate)
        layout.addWidget(action)
        dock.setWidget(content)
        self.window.addDockWidget(Qt.DockWidgetArea.TopDockWidgetArea, dock)
        self.action_button = action

    def activate(self) -> None:
        if self._closing:
            return
        if self.scenario == "upload-login-cancel":
            self.window._start_upload()
        elif self.scenario == "archive-import":
            self.import_directory()
        else:
            self.window._open_batch_bind()

    def allows(self, worker: Any) -> bool:
        from adofai_publisher.workers import (
            BatchLevelLookupWorker,
            BiliUploadWorker,
            LevelScanWorker,
        )

        if self._closing:
            return False
        if self.scenario == "upload-login-cancel" and isinstance(worker, BiliUploadWorker):
            return Path(worker.video_path).resolve().parent == self.profile
        if self.scenario == "archive-import" and isinstance(worker, LevelScanWorker):
            return Path(worker.directory).resolve() == self.levels.resolve()
        return self.scenario == "batch-stop" and isinstance(worker, BatchLevelLookupWorker)

    def start_upload(self) -> None:
        from adofai_publisher.ui.main_window import MainWindow

        if self.scenario == "upload-login-cancel":
            MainWindow._start_upload(self.window)
        else:
            self.window._preview_notice()

    def import_directory(self) -> None:
        from adofai_publisher.workers import LevelScanWorker

        if self.scenario != "archive-import":
            self.window._preview_notice()
            return
        if any(thread.isRunning() for thread in self.window._jobs):
            return
        self.window.status_line.show_message("正在扫描离线合成目录…")
        self.window._start_worker(
            LevelScanWorker(str(self.window.library_db.path), str(self.levels)),
            on_finished=self.window._on_scan_finished,
            on_failed=lambda message: self.window.toast.show_message(message, "bad", 6000),
        )

    def _launch_browser(self, *_args: Any, **_kwargs: Any) -> _OfflineContext:
        context = _OfflineContext(self)
        self.context = context
        self.browserRequested.emit(context)
        return context

    def _show_browser(self, context: _OfflineContext) -> None:
        if context.closed.is_set():
            return
        browser = QDialog(self.window)
        browser.setWindowTitle("合成 B 站登录窗口 · 未联网")
        browser.resize(540, 240)
        layout = QVBoxLayout(browser)
        text = QLabel(
            "这是离线浏览器替身，不需要扫码或填写账号。\n\n"
            "请等待主窗口显示“等待 B 站登录”后关闭此窗口，\n"
            "观察上传任务是否取消并恢复可重试状态。",
            browser,
        )
        text.setWordWrap(True)
        layout.addWidget(text)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, browser)
        buttons.rejected.connect(browser.reject)
        layout.addWidget(buttons)
        browser.finished.connect(lambda _result: context.closed.set())
        self.browser = browser
        browser.show()

    def _close_browser(self, context: _OfflineContext) -> None:
        if context is self.context and self.browser is not None:
            self.browser.close()
            self.browser.deleteLater()
            self.browser = None

    @staticmethod
    def _chart(song: str, angles: list[int]) -> bytes:
        return json.dumps(
            {
                "angleData": angles,
                "settings": {
                    "song": song,
                    "artist": "合成曲师",
                    "author": "合成谱师",
                    "bpm": 180,
                },
                "actions": [],
            },
            ensure_ascii=False,
        ).encode("utf-8")

    def _prepare_archives(self) -> None:
        variants = (
            ("The Last Page", [0, 90, 180], [0, 90, 180, 270, 0]),
            ("Identical Copy", [0, 90, 180, 270], [0, 90, 180, 270]),
        )
        for name, folder_angles, archive_angles in variants:
            folder = self.levels / name
            folder.mkdir(parents=True)
            (folder / "level.adofai").write_bytes(self._chart(name, folder_angles))
            (folder / "song.ogg").write_bytes(b"synthetic audio")
            with zipfile.ZipFile(self.levels / f"{name}.zip", "w") as archive:
                archive.writestr("level.adofai", self._chart(name, archive_angles))
                archive.writestr("song.ogg", b"synthetic audio")

    def _prepare_batch(self) -> None:
        from adofai_publisher.models import LevelInfo

        self.levels.mkdir(parents=True)
        for index in range(6):
            folder = self.levels / f"合成匹配谱面 {index + 1}"
            folder.mkdir()
            chart = folder / "level.adofai"
            chart.write_bytes(self._chart(folder.name, [0, 90, 180]))
            self.window.library_db.upsert(
                LevelInfo(song=folder.name, bpm=180, tilecount=3, midspin_count=0),
                chart,
                {"folder": str(folder), "source": "scan", "parse_error": ""},
            )
        self.window.library_db.save()
        self.window._refresh_library()

    def _start_server(self) -> None:
        from adofai_publisher import levellookup, workers

        controller = self

        class OfflineHandler(BaseHTTPRequestHandler):
            def log_message(self, *_args: Any) -> None:
                pass

            def do_GET(self) -> None:
                controller._request_count += 1
                if controller._request_count > 1:
                    controller._server_stopping.wait(30)
                if controller._server_stopping.is_set():
                    return
                payload = json.dumps(
                    {
                        "results": [
                            {
                                "id": 990001,
                                "song": "合成搜索候选 · 仅本机返回",
                                "difficulty": "P10",
                                "bpm": 180,
                                "tilecount": 3,
                                "midspinCount": 0,
                            }
                        ]
                    },
                    ensure_ascii=False,
                ).encode("utf-8")
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                except (ConnectionError, OSError):
                    pass

        class OfflineServer(ThreadingHTTPServer):
            daemon_threads = True

            def process_request(self, request: Any, client_address: Any) -> None:
                handler = threading.Thread(
                    target=self.process_request_thread,
                    args=(request, client_address),
                    name="offline-feedback-handler",
                    daemon=True,
                )
                with controller._handlers_lock:
                    controller._handler_threads.add(handler)
                try:
                    handler.start()
                except BaseException:
                    with controller._handlers_lock:
                        controller._handler_threads.discard(handler)
                    self.shutdown_request(request)
                    raise

        server = OfflineServer(("127.0.0.1", 0), OfflineHandler)
        server.daemon_threads = True
        self.server = server
        self.server_thread = threading.Thread(
            target=lambda: server.serve_forever(poll_interval=0.05),
            name="offline-feedback-search",
            daemon=True,
        )
        self.server_thread.start()
        self._replace(levellookup, "BASE_URL", f"http://127.0.0.1:{server.server_port}")
        original_lookup = levellookup.LevelLookup

        class OfflineLookup(original_lookup):
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                super().__init__(*args, **kwargs)
                self.session.trust_env = False

        self._replace(workers, "LevelLookup", OfflineLookup)

    def close(self) -> None:
        self._closing = True
        if self.context is not None:
            self.context.closed.set()
        self._server_stopping.set()
        running = [thread for thread in self.window._jobs if thread.isRunning()]
        for thread in running:
            worker = self.window._jobs[thread]
            if hasattr(worker, "cancel"):
                worker.cancel()
            thread.quit()
        deadline = time.monotonic() + 6
        for thread in running:
            thread.wait(max(0, int((deadline - time.monotonic()) * 1000)))
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.server = None
        if self.server_thread is not None:
            self.server_thread.join(timeout=1)
            self.server_thread = None
        with self._handlers_lock:
            handlers = tuple(self._handler_threads)
        deadline = time.monotonic() + 1
        for handler in handlers:
            handler.join(timeout=max(0, deadline - time.monotonic()))
        if any(thread.isRunning() for thread in running) or any(
            handler.is_alive() for handler in handlers
        ):
            return
        for owner, name, original in reversed(self._restores):
            setattr(owner, name, original)
        self._restores.clear()
