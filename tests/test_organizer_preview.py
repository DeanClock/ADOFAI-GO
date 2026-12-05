from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.parametrize("scenario", ["disk-organize", "binding-ambiguity"])
def test_organizer_preview_uses_real_jobs_and_exits(tmp_path, scenario):
    environment = os.environ.copy()
    environment.pop("PYTHONHOME", None)
    environment.pop("__PYVENV_LAUNCHER__", None)
    environment.update({
        "ADOFAI_TUF_HOME": str(tmp_path / "profile"), "ADOFAI_NO_AUTOLOGIN": "1",
        "QT_QPA_PLATFORM": "offscreen", "PYTHONIOENCODING": "utf-8",
    })
    probe = r'''
import sys
import traceback
from unittest.mock import patch

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox
from adofai_publisher.ui.disk_organizer import DiskOrganizerDialog
from tools import preview_ui
from tools.preview_organizer import OrganizerPreview

scenario = sys.argv[1]
original_build = OrganizerPreview._build_controls
original_pop = preview_ui.os.environ.pop
state = {"phase": "initial", "done": False}

def preserve_offscreen(name, *default):
    return "offscreen" if name == "QT_QPA_PLATFORM" else original_pop(name, *default)

def finish(controller, code, message):
    if state["done"]:
        return
    state["done"] = True
    print(message, flush=True)
    controller.close()
    for dialog in QApplication.topLevelWidgets():
        if dialog is not controller.window:
            dialog.close()
    controller.window.close()
    QApplication.instance().exit(code)

def poll(controller):
    if state["done"]:
        return
    try:
        window = controller.window
        running = any(thread.isRunning() for thread in window._jobs)
        if scenario == "disk-organize":
            dialog = next((widget for widget in QApplication.topLevelWidgets()
                           if isinstance(widget, DiskOrganizerDialog)), None)
            if dialog is None:
                QTimer.singleShot(20, lambda: poll(controller))
                return
            if state["phase"] == "initial" and not dialog._busy:
                assert dialog._plan.counts() == {"move": 6, "same": 0, "conflict": 2, "skip": 0}
                assert all(item.key.startswith("tuf:") for item in dialog._plan.items)
                dialog.select_all_button.click()
                state["phase"] = "applied"
                dialog.apply_button.click()
            elif state["phase"] == "applied" and not running and not dialog._busy:
                assert "失败 0" in dialog.status.text(), dialog.status.text()
                assert dialog._plan.counts() == {"move": 0, "same": 6, "conflict": 2, "skip": 0}
                assert controller.verify_files()
                assert controller._inventory() != controller.original_files
                state["phase"] = "undone"
                dialog.undo_button.click()
            elif state["phase"] == "undone" and not running and not dialog._busy:
                assert "失败 0" in dialog.status.text(), dialog.status.text()
                assert dialog._plan.counts()["move"] == 6
                assert controller.verify_files()
                assert controller._inventory() == controller.original_files
                finish(controller, 0, "ORGANIZER_OK " + scenario)
                return
        else:
            dialog = window._batch_dialog
            if state["phase"] == "initial":
                state["phase"] = "searched"
                dialog.search_button.click()
            elif state["phase"] == "searched" and not running and not dialog._searching:
                assert sorted(match.kind for match in dialog._matches.values()) == ["name_only", "numeric_multi", "numeric_unique"]
                assert len(dialog.selected_bindings()) == 1
                assert not any(entry.get("tuf_id") for entry in window.library_db.all())
                key, match = next((key, match) for key, match in dialog._matches.items() if match.kind == "numeric_multi")
                assert match.selected is None and match.rating_ambiguous
                dialog._select_candidate(dialog._rows[key], match.candidates[0].level)
                assert len(dialog.selected_bindings()) == 2
                state["phase"] = "bound"
                dialog.bind_button.click()
            elif state["phase"] == "bound" and not running:
                window.library_db.load()
                assert len(window.library_db.all()) == 3
                assert sum(bool(entry.get("tuf_id")) for entry in window.library_db.all()) == 2
                assert dialog.table.rowCount() == 1
                assert not dialog.selected_bindings()
                finish(controller, 0, "ORGANIZER_OK " + scenario)
                return
        QTimer.singleShot(20, lambda: poll(controller))
    except BaseException:
        finish(controller, 1, traceback.format_exc())

def begin(controller):
    original_root = controller.window.settings.get("level_dir")
    outside = controller.profile.parent / (controller.profile.name + "-must-not-be-created")
    assert not outside.exists()
    controller.window.settings.set("level_dir", str(outside))
    controller.window._open_level_dir()
    assert not outside.exists(), "offline preview created a folder outside its temporary profile"
    controller.window.settings.set("level_dir", original_root)
    QTimer.singleShot(20, lambda: poll(controller))
    controller.activate()

def instrument(controller):
    original_build(controller)
    QTimer.singleShot(0, lambda: begin(controller))
    QTimer.singleShot(20000, lambda: finish(controller, 1, "organizer preview timed out"))

sys.argv = ["preview_ui.py", "--scenario", scenario]
with patch.object(OrganizerPreview, "_build_controls", instrument), patch.object(
    preview_ui.os.environ, "pop", preserve_offscreen
), patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes), patch.object(
    QMessageBox, "exec", return_value=QMessageBox.StandardButton.Yes
):
    raise SystemExit(preview_ui.main())
'''
    result = subprocess.run(
        [sys.executable, "-c", probe, scenario], cwd=Path(__file__).resolve().parents[1],
        env=environment, capture_output=True, text=True, encoding="utf-8", timeout=35,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"ORGANIZER_OK {scenario}" in result.stdout
