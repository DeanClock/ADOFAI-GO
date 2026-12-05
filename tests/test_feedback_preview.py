from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize("scenario", ["upload-login-cancel", "archive-import", "batch-stop"])
def test_feedback_preview_runs_real_jobs_and_exits(tmp_path, scenario):
    project = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    environment.pop("PYTHONHOME", None)
    environment.pop("__PYVENV_LAUNCHER__", None)
    environment.update(
        {
            "ADOFAI_TUF_HOME": str(tmp_path / "profile"),
            "ADOFAI_NO_AUTOLOGIN": "1",
            "QT_QPA_PLATFORM": "offscreen",
            "PYTHONIOENCODING": "utf-8",
        }
    )
    probe = r'''
import sys
import time
import traceback
import socket
from unittest.mock import patch

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox
from tools import preview_ui
from tools.preview_feedback import FeedbackPreview

scenario = sys.argv[1]
original_build = FeedbackPreview._build_controls
original_environment_pop = preview_ui.os.environ.pop
state = {"phase": "start", "done": False}


def preserve_offscreen(name, *default):
    if name == "QT_QPA_PLATFORM":
        return "offscreen"
    return original_environment_pop(name, *default)


def fail(controller, message):
    if state["done"]:
        return
    state["done"] = True
    print(message, flush=True)
    for thread, worker in list(controller.window._jobs.items()):
        if hasattr(worker, "cancel"):
            worker.cancel()
        thread.quit()
        thread.wait(2000)
    controller.close()
    QApplication.instance().exit(1)


def complete(controller):
    assert not any(thread.isRunning() for thread in controller.window._jobs)
    port = controller.server.server_port if controller.server is not None else None
    service_thread = controller.server_thread
    controller.close()
    assert not controller._restores
    assert service_thread is None or not service_thread.is_alive()
    assert all(not handler.is_alive() for handler in controller._handler_threads)
    if port is not None:
        with socket.socket() as connection:
            connection.settimeout(0.5)
            assert connection.connect_ex(("127.0.0.1", port)) != 0
    state["done"] = True
    print("FEEDBACK_OK " + scenario, flush=True)
    controller.window.close()
    QApplication.instance().exit(0)


def poll(controller):
    if state["done"]:
        return
    try:
        window = controller.window
        if scenario == "archive-import":
            if not any(thread.isRunning() for thread in window._jobs):
                window.library_db.load()
                entries = window.library_db.all()
                assert len(entries) == 3, entries
                assert sum(entry["song"] == "The Last Page" for entry in entries) == 2
                assert sum(entry["song"] == "Identical Copy" for entry in entries) == 1
                assert (controller.levels / "The Last Page.zip").is_file()
                complete(controller)
                return
        elif scenario == "upload-login-cancel":
            if state["phase"] == "waiting":
                if controller.browser is not None and "等待" in window.publish_panel.stage_label.text():
                    controller.browser.reject()
                    state["phase"] = "cancelled"
            elif not window._busy and not any(thread.isRunning() for thread in window._jobs):
                assert window.publish_panel.upload_button.isEnabled()
                assert not window.draft.bvid
                assert not window.publish_panel._busy
                complete(controller)
                return
        else:
            dialog = getattr(window, "_batch_dialog", None)
            if state["phase"] == "waiting" and dialog is not None:
                dialog.search_button.click()
                state["phase"] = "searching"
            elif state["phase"] == "searching" and controller._request_count >= 2:
                state["stop_started"] = time.monotonic()
                dialog.reject()
                assert dialog.isVisible(), "running dialog closed before its search stopped"
                state["phase"] = "stopping"
            elif state["phase"] == "stopping" and dialog is None:
                assert time.monotonic() - state["stop_started"] < 6
                assert len(window.library_db.all()) == 6
                assert all(not entry.get("tuf_id") for entry in window.library_db.all())
                complete(controller)
                return
        QTimer.singleShot(20, lambda: poll(controller))
    except BaseException:
        fail(controller, traceback.format_exc())


def begin(controller):
    try:
        state["phase"] = "waiting"
        QTimer.singleShot(20, lambda: poll(controller))
        controller.activate()
    except BaseException:
        fail(controller, traceback.format_exc())


def instrument(controller):
    original_build(controller)
    QTimer.singleShot(0, lambda: begin(controller))
    QTimer.singleShot(18000, lambda: fail(controller, "feedback scenario did not finish"))


sys.argv = ["preview_ui.py", "--scenario", scenario]
with patch.object(FeedbackPreview, "_build_controls", instrument), patch.object(
    QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes
), patch.object(
    preview_ui.os.environ, "pop", preserve_offscreen
):
    raise SystemExit(preview_ui.main())
'''
    result = subprocess.run(
        [sys.executable, "-c", probe, scenario],
        cwd=project,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=35,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"FEEDBACK_OK {scenario}" in result.stdout
