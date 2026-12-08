"""离线下载验收使用真实线程调度，且不能连接远端。"""

import os
from pathlib import Path
import subprocess
import sys


def test_download_retry_preview_is_offline_and_cancels_current_attempt(tmp_path):
    probe = r'''
import socket
import sys
import time
import traceback
from unittest.mock import patch
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from tools import preview_ui
from tools.preview_download import DownloadPreview

state = {"phase": "start"}
original_build = DownloadPreview._build_controls
original_pop = preview_ui.os.environ.pop

def preserve_offscreen(key, *args):
    return "offscreen" if key == "QT_QPA_PLATFORM" else original_pop(key, *args)

def stop(controller, code):
    controller.close()
    assert not any(t.isRunning() for t in controller.window._jobs)
    QApplication.instance().exit(code)

def poll(controller):
    try:
        window = controller.window
        task = window._download_queue.tasks()[0]
        if state["phase"] == "start" and task.status == "failed":
            window._retry_download_task(task.task_id)
            state.update(phase="retry", retried=time.monotonic())
        elif state["phase"] == "retry" and time.monotonic() - state["retried"] > 4.5:
            assert task.status == "downloading", task.status
            assert task.task_id in window._download_workers
            window._cancel_download_task(task.task_id)
            button = window._download_dialog._rows[task.task_id]["action_button"]
            assert not button.isEnabled()
            state["phase"] = "cancel"
        elif state["phase"] == "cancel" and task.status == "cancelled":
            if not any(t.isRunning() for t in window._jobs):
                print("DOWNLOAD_PREVIEW_OK", flush=True)
                stop(controller, 0)
                return
        QTimer.singleShot(25, lambda: poll(controller))
    except BaseException:
        traceback.print_exc()
        stop(controller, 1)

def build(controller):
    original_build(controller)
    QTimer.singleShot(0, controller.activate)
    QTimer.singleShot(25, lambda: poll(controller))
    QTimer.singleShot(16000, lambda: stop(controller, 2))

sys.argv = ["preview_ui.py", "--scenario", "download-retry"]
with patch.object(DownloadPreview, "_build_controls", build), patch.object(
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
                            capture_output=True, text=True, encoding="utf-8", timeout=35)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "DOWNLOAD_PREVIEW_OK" in result.stdout
