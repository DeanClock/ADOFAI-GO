"""无控制台源码启动器；运行失败时给出可读错误，不静默退出。"""

from __future__ import annotations

import ctypes
import runpy
import sys
import traceback
from pathlib import Path


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    arguments = sys.argv[1:]
    if arguments[:2] == ["--app", "--preview-home"]:
        script = root / "tools" / "preview_ui.py"
        arguments = ["--page", "home", "--motion", *arguments[2:]]
    else:
        script = root / "run.py"
        arguments = arguments[1:] if arguments[:1] == ["--app"] else arguments
    sys.argv = [str(script), *arguments]
    try:
        runpy.run_path(str(script), run_name="__main__")
    except SystemExit as exc:
        if exc.code in (None, 0):
            return 0
        _show_error(str(exc))
        return 1
    except Exception:
        _show_error(traceback.format_exc())
        return 1
    return 0


def _show_error(details: str) -> None:
    ctypes.windll.user32.MessageBoxW(
        None,
        "ADOFAI GO 启动失败。可运行 run.cmd 查看终端诊断。\n\n" + details,
        "ADOFAI GO",
        0x10,
    )


if __name__ == "__main__":
    raise SystemExit(main())
