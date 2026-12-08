"""The recovery acceptance scene uses only new synthetic files, offline."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys


def test_recovery_preview_preserves_sources_and_verifies_backups(tmp_path):
    probe = r'''
import socket
import sys
import traceback
from unittest.mock import patch
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from tools import preview_ui
from tools.preview_beta_recovery import RecoveryPreview, synthetic_sources

original_init = RecoveryPreview.__init__
original_pop = preview_ui.os.environ.pop

def preserve_offscreen(key, *args):
    return "offscreen" if key == "QT_QPA_PLATFORM" else original_pop(key, *args)

def check(controller):
    code = 1
    try:
        assert synthetic_sources() == synthetic_sources()
        for name, payload in synthetic_sources().items():
            assert (controller.profile / name).read_bytes() == payload, name
        controller.save_draft()
        assert controller.result.text() == "草稿已保存；已逐字节核对损坏原文备份一致。"
        controller.save_history()
        assert controller.result.text() == "历史已保存；已逐字节核对损坏原文备份一致。"
        controller.check_library()
        assert controller.result.text() == "坏谱面库已拒绝覆盖；原文字节完全一致。"
        assert not controller.window._jobs
        print("RECOVERY_PREVIEW_OK", flush=True)
        code = 0
    except BaseException:
        traceback.print_exc()
    finally:
        controller.window._save_timer.stop()
        controller.close()
        QApplication.instance().exit(code)

def initialize(controller, *args, **kwargs):
    original_init(controller, *args, **kwargs)
    QTimer.singleShot(0, lambda: check(controller))

sys.argv = ["preview_ui.py", "--scenario", "beta-recovery"]
with patch.object(RecoveryPreview, "__init__", initialize), patch.object(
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
    assert "RECOVERY_PREVIEW_OK" in result.stdout
