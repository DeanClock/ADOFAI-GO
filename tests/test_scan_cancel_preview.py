"""真实扫描取消的源码验收只能接触本次合成目录，并且可以重复操作。"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys


def test_scan_cancel_preview_is_offline_atomic_and_can_rescan(tmp_path):
    probe = r'''
import socket
import sys
import time
import traceback
from unittest.mock import patch
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from adofai_publisher.level_library import LevelLibraryDB
from tools import preview_ui
from tools.preview_scan_cancel import ScanCancelPreview

state = {"phase": "initial", "done": False}
original_init = ScanCancelPreview.__init__
original_scan = LevelLibraryDB._scan_chart
original_pop = preview_ui.os.environ.pop

def preserve_offscreen(key, *args):
    return "offscreen" if key == "QT_QPA_PLATFORM" else original_pop(key, *args)

def stop(controller, code):
    if state["done"]:
        return
    state["done"] = True
    try:
        controller.window._save_timer.stop()
        assert controller.close()
        assert not any(t.isRunning() for t in controller.window._jobs)
        assert LevelLibraryDB._scan_chart is original_scan
        if code == 0:
            assert controller._library_bytes() == state["full_library"]
            assert controller.source_snapshot() == controller._source_bytes
            print("SCAN_CANCEL_PREVIEW_OK", flush=True)
    except BaseException:
        traceback.print_exc()
        code = 1
    QApplication.instance().exit(code)

def poll(controller):
    if state["done"]:
        return
    try:
        window = controller.window
        phase = state["phase"]
        if phase == "initial":
            assert window._feedback is controller
            assert not window.library_db.all()
            assert controller.source_snapshot() == controller._source_bytes
            assert len(controller._source_bytes) == controller.expected_count
            state["empty_library"] = controller._library_bytes()
            controller.action_button.click()
            assert not controller.action_button.isEnabled()
            assert controller.cancel_button.isEnabled()
            state["phase"] = "scanning"
        elif phase in ("scanning", "nonempty_scanning") and controller.scanned_count >= 3:
            # 等生产扫描器实际解析多张谱面后再取消，不能靠启动前取消蒙混过关。
            assert controller.scan_started.is_set()
            assert controller.thread.isRunning()
            assert controller.worker is not None
            assert 3 <= controller.scanned_count < controller.expected_count
            controller.cancel_button.click()
            assert not controller.cancel_button.isEnabled()
            state["cancel_time"] = time.monotonic()
            state["phase"] = "cancelled" if phase == "scanning" else "nonempty_cancelled"
        elif phase in ("cancelled", "nonempty_cancelled") and controller.worker is None:
            assert time.monotonic() - state["cancel_time"] < 2
            assert not controller.thread.isRunning()
            assert controller.terminals == ["cancelled"], controller.terminals
            expected = state["empty_library"] if phase == "cancelled" else state["full_library"]
            assert controller._library_bytes() == expected
            assert len(LevelLibraryDB(window.library_db.path, migrate=False).all()) == (0 if phase == "cancelled" else 96)
            assert controller.source_snapshot() == controller._source_bytes
            assert "谱面库未写入部分结果" in controller.result.text()
            assert "单一终态" in controller.result.text()
            assert "线程已结束" in controller.result.text()
            assert controller.action_button.isEnabled()
            controller.check_button.click()
            if phase == "nonempty_cancelled":
                controller.action_button.click()
                state["phase"] = "closing_scan"
            else:
                controller.action_button.click()
                state["phase"] = "rescan"
        elif phase == "rescan" and controller.worker is None:
            assert not controller.thread.isRunning()
            assert controller.terminals == ["finished"], controller.terminals
            assert controller.scanned_count == controller.expected_count
            assert len(window.library_db.all()) == 96
            assert len(LevelLibraryDB(window.library_db.path, migrate=False).all()) == 96
            assert controller.source_snapshot() == controller._source_bytes
            assert "扫描完成：96 项" in controller.result.text()
            state["full_library"] = controller._library_bytes()
            controller.action_button.click()
            state["phase"] = "nonempty_scanning"
        elif phase == "closing_scan" and controller.scanned_count >= 3:
            assert controller.thread.isRunning()
            assert LevelLibraryDB._scan_chart is not original_scan
            stop(controller, 0)
            return
        QTimer.singleShot(20, lambda: poll(controller))
    except BaseException:
        traceback.print_exc()
        stop(controller, 1)

def initialize(controller, *args, **kwargs):
    original_init(controller, *args, **kwargs)
    # preview_ui 赋值 window._feedback 后再开始，走实际预览 worker 许可门卫。
    QTimer.singleShot(0, lambda: poll(controller))
    QTimer.singleShot(35000, lambda: stop(controller, 2))

sys.argv = ["preview_ui.py", "--scenario", "scan-cancel"]
with patch.object(ScanCancelPreview, "__init__", initialize), patch.object(
    preview_ui.os.environ, "pop", preserve_offscreen
), patch.object(socket.socket, "connect", side_effect=AssertionError("unexpected network")):
    raise SystemExit(preview_ui.main())
'''
    environment = os.environ.copy()
    environment.pop("PYTHONHOME", None)
    environment.pop("__PYVENV_LAUNCHER__", None)
    environment.update({"ADOFAI_TUF_HOME": str(tmp_path / "profile"),
                        "ADOFAI_NO_AUTOLOGIN": "1", "QT_QPA_PLATFORM": "offscreen",
                        "PYTHONIOENCODING": "utf-8"})
    result = subprocess.run([sys.executable, "-c", probe],
                            cwd=Path(__file__).resolve().parents[1], env=environment,
                            capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "SCAN_CANCEL_PREVIEW_OK" in result.stdout
