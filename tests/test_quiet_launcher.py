"""静默启动器保持页面参数，并复用现有隔离预览。"""

import importlib.machinery
import importlib.util
from pathlib import Path
from unittest.mock import Mock

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def launcher():
    loader = importlib.machinery.SourceFileLoader("gui_launch_test", str(ROOT / "tools/gui_launch.pyw"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def test_regular_entry_preserves_start_page(launcher, monkeypatch):
    monkeypatch.setattr(launcher.sys, "argv", ["gui_launch.pyw", "--app", "--page", "umm"])
    run = Mock()
    monkeypatch.setattr(launcher.runpy, "run_path", run)
    assert launcher.main() == 0
    run.assert_called_once_with(str(ROOT / "run.py"), run_name="__main__")
    assert launcher.sys.argv == [str(ROOT / "run.py"), "--page", "umm"]


def test_home_entry_reuses_synthetic_preview_and_forwards_options(launcher, monkeypatch):
    monkeypatch.setattr(launcher.sys, "argv", ["gui_launch.pyw", "--app", "--preview-home", "--theme", "light"])
    run = Mock()
    monkeypatch.setattr(launcher.runpy, "run_path", run)
    assert launcher.main() == 0
    run.assert_called_once_with(str(ROOT / "tools/preview_ui.py"), run_name="__main__")
    assert launcher.sys.argv[1:] == ["--page", "home", "--motion", "--theme", "light"]


@pytest.mark.parametrize("error", [RuntimeError("broken import"), SystemExit(2)])
def test_failed_start_reports_gui_error(launcher, monkeypatch, error):
    monkeypatch.setattr(launcher.sys, "argv", ["gui_launch.pyw", "--app"])
    monkeypatch.setattr(launcher.runpy, "run_path", Mock(side_effect=error))
    show = Mock()
    monkeypatch.setattr(launcher, "_show_error", show)
    assert launcher.main() == 1
    show.assert_called_once()
    assert str(error) in show.call_args.args[0]


def test_clean_exit_does_not_show_error(launcher, monkeypatch):
    monkeypatch.setattr(launcher.sys, "argv", ["gui_launch.pyw", "--app"])
    monkeypatch.setattr(launcher.runpy, "run_path", Mock(side_effect=SystemExit(0)))
    show = Mock()
    monkeypatch.setattr(launcher, "_show_error", show)
    assert launcher.main() == 0
    show.assert_not_called()
