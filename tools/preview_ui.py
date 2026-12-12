"""用新的临时资料打开完整源码界面；禁用联网、登录、上传、游戏和 OBS 操作。"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--page", default="home")
    parser.add_argument("--local-mod", action="store_true", help="仅向临时游戏目录安装本地模组")
    parser.add_argument("--tab", default="")
    parser.add_argument("--stage", default="")
    parser.add_argument("--theme", choices=("dark", "light"), default="dark")
    parser.add_argument("--text-scale", type=int, choices=(100, 125, 150, 200), default=100)
    parser.add_argument("--size", default="1280x860")
    parser.add_argument(
        "--scenario",
        choices=("upload-login-cancel", "archive-import", "batch-stop", "disk-organize", "binding-ambiguity", "download-retry", "beta-recovery", "scan-cancel", "data-backup", "preflight"),
        default="",
        help="离线合成反馈验收场景",
    )
    parser.add_argument("--capture-dir", type=Path, help="离屏采集页面截图后退出")
    args = parser.parse_args()
    profile = Path(tempfile.mkdtemp(prefix="adofai-ui-preview-"))
    os.environ["ADOFAI_TUF_HOME"] = str(profile)
    os.environ["ADOFAI_NO_AUTOLOGIN"] = "1"
    os.environ["ADOFAI_REDUCE_MOTION"] = "1"
    os.environ["ADOFAI_THUMBNAILS"] = "0"
    if args.capture_dir:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
    else:
        os.environ.pop("QT_QPA_PLATFORM", None)

    from PySide6.QtCore import QTimer
    from PySide6.QtGui import QDesktopServices, QIcon
    from PySide6.QtWidgets import QApplication
    from adofai_publisher.config import Settings
    from adofai_publisher.main import _load_fonts, _set_windows_app_id
    from adofai_publisher.models import Draft, LevelInfo
    from adofai_publisher.resources import icon_path
    from adofai_publisher.ui.interactions import install_interactions
    from adofai_publisher.ui.main_window import MainWindow
    from adofai_publisher.ui.theme import apply_appearance
    from adofai_publisher import umm as umm_module, game_bridge
    from adofai_publisher.ui import umm_page

    # 仅作用于本预览进程；不改变系统网络设置和日用启动行为。
    QDesktopServices.openUrl = staticmethod(lambda *_: False)
    umm_module.default_game_dir = lambda: None
    umm_page.default_game_dir = lambda: None
    game_bridge.is_game_running = lambda *args, **kwargs: False
    # 目录选择与自动探测也走页面本身，不能只拦截 worker。
    umm_page.UmmPage._auto_detect_dir = lambda self: None
    umm_page.UmmPage._browse_dir = lambda self: None

    class PreviewWindow(MainWindow):
        def _preview_notice(self, *args, **kwargs):
            self.status_line.show_message("离线源码预览：登录、联网、投稿、游戏与 OBS 操作已禁用。")

        _launch_game = _preview_notice
        _obs_launch = _preview_notice
        _obs_test_connection = _preview_notice
        _obs_start_recording = _preview_notice
        _obs_stop_recording = _preview_notice
        _open_folder = _preview_notice
        _open_level_dir = _preview_notice
        _start_tuf = _preview_notice
        _check_login = _preview_notice
        _login = _preview_notice
        _check_sav = _preview_notice
        _open_chart_in_game = _preview_notice

        def _start_upload(self):
            feedback = getattr(self, "_feedback", None)
            if feedback is not None:
                feedback.start_upload()
            else:
                self._preview_notice()

        def _import_level_dir(self):
            feedback = getattr(self, "_feedback", None)
            if feedback is not None:
                feedback.import_directory()
            else:
                self._preview_notice()

        def _ensure_bridge_ready_for_open(self, *args, **kwargs):
            self._preview_notice()
            return False

        def _ensure_online_browse(self):
            pass

        def _start_worker(self, worker, on_finished=None, on_failed=None,
                          on_cancelled=None, on_thread_finished=None,
                          uses_browser_profile=False):
            from adofai_publisher.workers import UmmActionWorker

            feedback = getattr(self, "_feedback", None)
            local_demo = (
                args.local_mod and isinstance(worker, UmmActionWorker)
                and worker.action == "install_local_mod"
                and Path(worker.payload["game_dir"]) == profile / "synthetic-game"
            )
            if local_demo or (feedback is not None and feedback.allows(worker)):
                return super()._start_worker(
                    worker, on_finished=on_finished, on_failed=on_failed,
                    on_cancelled=on_cancelled, on_thread_finished=on_thread_finished,
                    uses_browser_profile=uses_browser_profile,
                )
            self._preview_notice()
            if on_failed:
                QTimer.singleShot(0, lambda: on_failed("离线预览不会执行此操作。"))
            if on_thread_finished:
                QTimer.singleShot(0, on_thread_finished)
            worker.deleteLater()
            return None

        def _enforce_window_visible(self):
            if not args.capture_dir:
                super()._enforce_window_visible()

    _set_windows_app_id()
    app = QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    app.setApplicationName("ADOFAI GO")
    app.setOrganizationName("AdofaiTufBridge")
    app.setWindowIcon(QIcon(str(icon_path())))
    _load_fonts()
    settings = Settings(profile / "settings.json")
    (profile / "synthetic-game").mkdir()
    if args.local_mod:
        from tools.preview_local_mod import create_samples

        (profile / "synthetic-game" / umm_module.GAME_EXE).touch()
        samples = create_samples(profile)
    settings.update({"theme": args.theme, "text_scale": args.text_scale,
                     "auto_check_updates": False, "restore_last_draft": False,
                     "game_hotkey_enabled": False, "reduce_motion": True,
                     "umm_game_dir": str(profile / "synthetic-game")})
    apply_appearance(settings, app)
    install_interactions(app)
    if args.scenario == "beta-recovery":
        from tools.preview_beta_recovery import seed_recovery_preview

        settings.set("restore_last_draft", True)
        seed_recovery_preview(profile)
    window = PreviewWindow(settings)
    window.umm.dir_input.setReadOnly(True)
    window.umm.installer_dir_input.setReadOnly(True)
    window.setWindowTitle("ADOFAI GO · 隔离源码验收")
    level = LevelInfo(tuf_id=900001, song="示例谱面 · Warm Orbit", artist="示例曲师",
                      charter="示例谱师", difficulty="P10", bpm=180, duration_ms=120000)
    video_path = profile / "示例视频.mp4"
    tags: list[str] = []
    feeling_rating = ""
    if args.scenario == "preflight":
        video_path = profile / "合成通关视频.mp4"
        video_path.write_bytes(b"synthetic video placeholder")
        # 故意留下成绩与标签缺项，方便在可见窗口里逐项点「去处理」。
        feeling_rating = ""
    draft = Draft(video_path=str(video_path), level=level, tags=tags,
                  feeling_rating=feeling_rating,
                  title="【冰与火之舞】示例谱面 P10 通关", description="仅用于界面检查的合成文案。")
    window.workspace.load_draft(draft)
    window.draft = draft
    initial_records = () if args.scenario == "beta-recovery" else ("draft", "bili_only", "failed")
    for index, status in enumerate(initial_records):
        window.db.add({"song": f"示例投稿 {index + 1} · Warm Orbit",
                       "title": "仅用于界面检查的合成记录", "status": status,
                       "difficulty": "P10", "accuracy": "99.50%",
                       "last_error": "示例失败原因：离线验收未执行上传。" if status == "failed" else ""})
    window._refresh_history()
    if not args.scenario:
        for index in range(8):
            item = LevelInfo(tuf_id=900001 + index, song=f"示例谱面 {index + 1} · Warm Orbit",
                             artist="示例曲师", charter="示例谱师", difficulty="P10", bpm=180)
            window.library_db.upsert(item, profile / f"synthetic-level-{index}.adofai")
    window._refresh_library()
    window.setMinimumSize(960, 640)
    width, height = map(int, args.size.lower().split("x", 1))
    window.resize(width, height)
    window.show()
    window.open_page(args.page, args.tab, stage=args.stage)
    window.status_line.show_message("隔离源码验收 · 合成资料 · 联网与投稿已禁用")
    if args.local_mod:
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QPushButton

        card = window.umm.mods_card
        samples_button = QPushButton("打开验收样本（临时目录）")
        samples_button.clicked.connect(lambda: os.startfile(str(samples)))
        card.body.insertWidget(2, samples_button, 0, Qt.AlignmentFlag.AlignLeft)
        window.setWindowTitle("ADOFAI GO · 本地模组隔离验收")

        def locate_card():
            area = window.umm.stack.widget(0)
            bar = area.verticalScrollBar()
            bar.setValue(bar.maximum())
            button = card.install_button
            print(f"安装入口完整可见：{button.visibleRegion().boundingRect() == button.rect()}", flush=True)
            print(f"验收样本：{samples}", flush=True)

        QTimer.singleShot(500, locate_card)
    if args.scenario and args.scenario != "preflight":
        from tools.preview_feedback import FeedbackPreview

        controller = FeedbackPreview
        if args.scenario in ("disk-organize", "binding-ambiguity"):
            from tools.preview_organizer import OrganizerPreview

            controller = OrganizerPreview
        elif args.scenario == "download-retry":
            from tools.preview_download import DownloadPreview

            controller = DownloadPreview
        elif args.scenario == "beta-recovery":
            from tools.preview_beta_recovery import RecoveryPreview

            controller = RecoveryPreview
        elif args.scenario == "scan-cancel":
            from tools.preview_scan_cancel import ScanCancelPreview

            controller = ScanCancelPreview
        elif args.scenario == "data-backup":
            from tools.preview_data_backup import DataBackupPreview

            controller = DataBackupPreview
        window._feedback = controller(window, profile, args.scenario)
        app.aboutToQuit.connect(window._feedback.close)
    print(f"临时验收目录：{profile}", flush=True)
    try:
        if args.capture_dir:
            args.capture_dir.mkdir(parents=True, exist_ok=True)
            for page, tab, stage in (("home", "", ""), ("workspace", "", "video"),
                                     ("workspace", "", "performance"), ("workspace", "", "publish"),
                                     ("preview", "", ""), ("history", "", ""),
                                     ("library", "local", ""), ("umm", "", ""),
                                     ("settings", "appearance", ""), ("styleguide", "", "")):
                window.open_page(page, tab, stage=stage)
                for _ in range(5):
                    app.processEvents()
                name = "-".join(filter(None, (page, tab, stage)))
                output = args.capture_dir / f"{name}.png"
                if not window.grab().save(str(output)):
                    raise OSError(f"无法保存截图：{output}")
            return 0
        return app.exec()
    finally:
        feedback = getattr(window, "_feedback", None)
        if feedback is not None:
            feedback.close()


if __name__ == "__main__":
    raise SystemExit(main())
