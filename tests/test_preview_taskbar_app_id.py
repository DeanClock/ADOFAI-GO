from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path


def test_preview_sets_windows_app_id_before_creating_qapplication():
    preview_path = Path(__file__).resolve().parents[1] / "tools" / "preview_ui.py"
    module = ast.parse(preview_path.read_text(encoding="utf-8"))
    main_function = next(
        node
        for node in module.body
        if isinstance(node, ast.FunctionDef) and node.name == "main"
    )

    app_id_import_index = next(
        index
        for index, node in enumerate(main_function.body)
        if isinstance(node, ast.ImportFrom)
        and node.module == "adofai_publisher.main"
        and any(alias.name == "_set_windows_app_id" for alias in node.names)
    )
    app_id_call_index = next(
        index
        for index, node in enumerate(main_function.body)
        if isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name)
        and node.value.func.id == "_set_windows_app_id"
    )
    application_creation_index = next(
        index
        for index, node in enumerate(main_function.body)
        if isinstance(node, ast.Assign)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name)
        and node.value.func.id == "QApplication"
    )

    assert app_id_import_index < app_id_call_index < application_creation_index


def test_preview_initializes_application_icon_before_creating_window(tmp_path):
    project = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    environment.update(
        {
            "ADOFAI_TUF_HOME": str(tmp_path / "profile"),
            "ADOFAI_NO_AUTOLOGIN": "1",
            "QT_QPA_PLATFORM": "offscreen",
            "PYTHONIOENCODING": "utf-8",
        }
    )
    probe = """
import sys
from unittest.mock import patch

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMainWindow

from adofai_publisher.resources import icon_path
from adofai_publisher.ui import main_window
from tools import preview_ui


class StartupVerified(Exception):
    pass


class StartupWindow(QMainWindow):
    def __init__(self, settings):
        super().__init__()
        app = QApplication.instance()
        assert app.applicationName() == "ADOFAI GO"
        assert app.organizationName() == "AdofaiTufBridge"
        expected = QIcon(str(icon_path())).pixmap(32, 32).toImage()
        assert not expected.isNull()
        assert not app.windowIcon().isNull()
        assert app.windowIcon().pixmap(32, 32).toImage() == expected
        assert self.windowIcon().pixmap(32, 32).toImage() == expected
        self.winId()
        assert self.windowHandle().icon().pixmap(32, 32).toImage() == expected
        raise StartupVerified


sys.argv = ["preview_ui.py", "--capture-dir", sys.argv[1]]
with patch.object(main_window, "MainWindow", StartupWindow):
    try:
        preview_ui.main()
    except StartupVerified:
        print("preview application icon verified with real Qt")
    else:
        raise AssertionError("preview window was not constructed")
"""
    result = subprocess.run(
        [sys.executable, "-c", probe, str(tmp_path / "captures")],
        cwd=project,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "preview application icon verified with real Qt" in result.stdout
