"""用合成资源详情验收全局下拉弹层；不登录、不联网、不下载或安装。"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main() -> int:
    profile = Path(tempfile.mkdtemp(prefix="adofai-combo-preview-"))
    os.environ["ADOFAI_TUF_HOME"] = str(profile)
    os.environ["ADOFAI_NO_AUTOLOGIN"] = "1"
    os.environ.pop("QT_QPA_PLATFORM", None)

    from PySide6.QtGui import QDesktopServices
    from PySide6.QtWidgets import QApplication

    from adofai_publisher.ui.online_mod_dialog import OnlineModDialog
    from adofai_publisher.ui.theme import apply_appearance

    QDesktopServices.openUrl = staticmethod(lambda *_: False)
    app = QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    apply_appearance({"theme": "dark", "text_scale": 100}, app)
    versions = [
        {
            "id": str(index),
            "versionId": f"0.{40 - index}.0",
            "versionType": "",
            "changelog": "仅用于弹层边界验收的合成版本。",
            "files": [{"name": "synthetic.zip", "status": "READY", "url": "about:blank"}],
        }
        for index in range(40)
    ]
    dialog = OnlineModDialog(
        {"display_name": "合成资源详情", "slug": "synthetic", "resource_type": "MOD"},
        {"displayName": "合成资源详情", "description": "此窗口不连接真实资源站。", "versions": versions},
        [],
        None,
    )
    dialog.installRequested.connect(
        lambda *_: dialog.compare_label.setText("隔离预览：不会下载或安装。")
    )
    dialog.setWindowTitle("ADOFAI GO · 全局下拉边界验收")
    dialog.resize(760, 540)
    dialog.show()
    dialog.version_combo.setFocus()
    print(f"临时验收目录：{profile}", flush=True)
    print("已打开合成资源详情；点击“请选择版本…”检查八项弹层与滚动。", flush=True)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
