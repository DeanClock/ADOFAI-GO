"""用新的临时资料打开完整源码界面；禁用联网、登录、上传、游戏和 OBS 操作。"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _sample_cover(path: Path) -> None:
    """固定构图和随机种子，便于对照不同版本的封面缩放。"""
    import math
    import random
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPen, QPolygonF

    rng = random.Random(180)
    image = QImage(1280, 720, QImage.Format.Format_RGB32)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    sky = QLinearGradient(0, 0, 0, 720)
    for stop, color in [(0, "#171646"), (.42, "#8566b7"), (.68, "#ff927d"), (1, "#fddca2")]:
        sky.setColorAt(stop, QColor(color))
    painter.fillRect(image.rect(), sky)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#fff5d6"))
    for _ in range(310):
        r = rng.uniform(.5, 2.4)
        painter.drawEllipse(QPointF(rng.randrange(1280), rng.randrange(420)), r, r)
    painter.drawEllipse(QPointF(815, 337), 169, 169)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(QColor("#cffffeff"), 3))
    painter.translate(815, 337)
    painter.rotate(-22)
    painter.drawEllipse(QPointF(), 432, 74)
    painter.resetTransform()
    painter.setPen(Qt.PenStyle.NoPen)
    for i, color in enumerate(("#9160a2", "#593b86", "#322966", "#16163c")):
        painter.setBrush(QColor(color))
        ridge = [QPointF(x, 364 + 75*i + 92*math.sin(x/187+i*.52)
                         + 38*math.sin(x/56+i) + rng.uniform(-14, 14)) for x in range(0, 1300, 16)]
        painter.drawPolygon(QPolygonF([QPointF(0, 720), *ridge, QPointF(1280, 720)]))
    painter.end()
    if not image.save(str(path)):
        raise OSError(path)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--modules", action="store_true", help="首次使用与功能设置隔离验收")
    parser.add_argument("--large-chart", action="store_true", help="离线大谱面下载和解压验收")
    parser.add_argument("--scan-guard", action="store_true", help="用微型合成文件验证扫描保护")
    parser.add_argument("--archive-formats", action="store_true", help="离线验收 7z、RAR4、RAR5 下载入库")
    parser.add_argument("--archive-variants", action="store_true", help="离线验收未解压的多变体谱面")
    parser.add_argument("--page", default="home")
    parser.add_argument("--local-mod", action="store_true", help="仅向临时游戏目录安装本地模组")
    parser.add_argument("--tab", default="")
    parser.add_argument("--stage", default="")
    parser.add_argument("--theme", choices=("dark", "light"), default="dark")
    parser.add_argument("--text-scale", type=int, choices=(100, 125, 150, 200), default=100)
    parser.add_argument("--size", default="1280x860")
    parser.add_argument(
        "--scenario",
        choices=("upload-login-cancel", "archive-import", "batch-stop", "disk-organize", "binding-ambiguity", "download-retry", "beta-recovery", "scan-cancel", "data-backup", "preflight", "continuation", "task-navigation", "cnb-update", "cnb-fallback", "help"),
        default="",
        help="离线合成反馈验收场景",
    )
    parser.add_argument("--capture-dir", type=Path, help="离屏采集页面截图后退出")
    parser.add_argument("--sample-cover", action="store_true", help="使用合成曲绘")
    parser.add_argument("--publish-overflow", action="store_true", help="用长简介与额外词条检查发布区滚动")
    parser.add_argument("--capture-current", action="store_true", help="仅采集当前页")
    parser.add_argument("--motion", action="store_true", help="可见窗口预览交互动效")
    args = parser.parse_args()
    # 大谱面样本会占用约 1 GiB，仅在此次验收窗口存续期间保留。
    sample_dir = tempfile.TemporaryDirectory(prefix="adofai-large-preview-") if args.large_chart else None
    profile = Path(sample_dir.name if sample_dir else tempfile.mkdtemp(prefix="adofai-ui-preview-"))
    os.environ["ADOFAI_TUF_HOME"] = str(profile)
    os.environ["ADOFAI_NO_AUTOLOGIN"] = "1"
    motion = args.motion and not args.capture_dir
    if motion:
        os.environ.pop("ADOFAI_REDUCE_MOTION", None)
    else:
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

    demo_workers = ()
    cnb_demo = args.scenario in ("cnb-update", "cnb-fallback")
    if cnb_demo:
        from tools.preview_cnb import install

        demo_workers = install(profile, fallback=args.scenario == "cnb-fallback")
    if args.large_chart:
        from tools.preview_large_chart import install_sample

        demo_workers = install_sample(profile)
    if args.scenario == "task-navigation":
        from adofai_publisher.ui import main_window as ui

        class DemoDownload(ui.UpdateDownloadWorker):
            def run(self):
                self.progress.emit(42, 100)
                self._cancel_event.wait(600)
                self.cancelled.emit("合成下载已取消")

        class DemoList(ui.TufSubmissionListWorker):
            def _read(self):
                self._stop.wait(12)
                return self._result()

        class DemoReview(ui.TufReviewSyncWorker):
            def run(self):
                self.finished.emit({"updates": [], "checked": 1})

        demo_workers = (DemoDownload, DemoList, DemoReview)
        ui.UpdateDownloadWorker, ui.TufSubmissionListWorker, ui.TufReviewSyncWorker = demo_workers

    class PreviewWindow(MainWindow):
        def _check_update(self, repo, *, silent=False):
            if args.scenario != "task-navigation":
                return super()._check_update(repo, silent=silent)
            self._update_result = {
                "latest": "v99.0.0", "has_update": True,
                "body": "离线合成更新：切换页面再返回，进度应保持 42%，仍可取消。",
                "assets": [{"name": "ADOFAI-GO-v99.0.0.exe", "url": "https://example.invalid/demo.exe"}],
            }
            self.settings_page.show_update_result(self._update_result)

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

        def _import_level_dir(self, *, force_rescan=False):
            feedback = getattr(self, "_feedback", None)
            if force_rescan:
                self._preview_notice()
            elif feedback is not None:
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
            from adofai_publisher.ui.chart_library import ChartVariantSwitchWorker
            from adofai_publisher.workers import UmmActionWorker

            feedback = getattr(self, "_feedback", None)
            local_demo = (
                args.local_mod and isinstance(worker, UmmActionWorker)
                and worker.action == "install_local_mod"
                and Path(worker.payload["game_dir"]) == profile / "synthetic-game"
            )
            variant_demo = (
                args.archive_variants and isinstance(worker, ChartVariantSwitchWorker)
                and not uses_browser_profile
                and Path(worker.library_path) == profile / "level_library.json"
                and worker.member in {"level.adofai", "extra.adofai"}
                and (worker.expected_entry or {}).get("path") == str(profile / "variant-samples" / "variants.rar")
            )
            if (isinstance(worker, demo_workers) or local_demo or variant_demo
                    or (feedback is not None and feedback.allows(worker))):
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
                     "game_hotkey_enabled": False, "reduce_motion": not motion,
                     "umm_game_dir": str(profile / "synthetic-game")})
    if args.publish_overflow:
        from adofai_publisher.copy_snippets import default_copy_snippets

        settings.set("copy_snippets", default_copy_snippets() + [
            {"group": "自定义", "text": f"合成词条 {n:02d}"} for n in range(1, 61)
        ])
    apply_appearance(settings, app)
    install_interactions(app)
    if args.scenario == "beta-recovery":
        from tools.preview_beta_recovery import seed_recovery_preview

        settings.set("restore_last_draft", True)
        seed_recovery_preview(profile)
    if args.modules:
        from adofai_publisher.ui.module_control import choose_initial_modules

        if not choose_initial_modules(settings):
            return 0
    window = PreviewWindow(settings)
    window.umm.dir_input.setReadOnly(True)
    window.umm.installer_dir_input.setReadOnly(True)
    window.setWindowTitle("ADOFAI GO · 隔离源码验收")
    if args.scenario == "continuation":
        window.setWindowTitle("ADOFAI GO · 待续办隔离验收")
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
    if args.sample_cover:
        cover = profile / "Warm Orbit.png"
        _sample_cover(cover)
        draft.cover_path = str(cover)
    if args.publish_overflow:
        draft.description = "\n".join(f"第 {n:02d} 行 · 合成简介，仅用于检查滚动。" for n in range(1, 41))
    window._replace_draft(draft)
    initial_records = () if cnb_demo or args.modules or args.scenario in ("beta-recovery", "help") else (
        ("draft", "bili_uploaded", "failed", "bili_only", "submitted", "submitted", "submitted", "bili_only")
        if args.scenario == "continuation"
        else ("draft", "bili_only", "failed")
    )
    samples_to_add = []
    for index, status in enumerate(initial_records):
        record = {
            "song": f"示例投稿 {index + 1} · Warm Orbit",
            "title": "仅用于界面检查的合成记录",
            "status": status,
            "difficulty": "P10",
            "accuracy": "99.50%",
            "last_error": "示例失败原因：离线验收未执行上传。" if status == "failed" else "",
        }
        if args.scenario == "continuation":
            if status in {"bili_uploaded", "bili_only", "submitted"}:
                record["bvid"] = f"BVsynthetic{index + 1:02d}"
            record["title"] = record["song"]
            if index == 1:
                record.update(speed=1.25, feeling_rating="G12")
            if index == 7:
                record["bvid"] = ""
                record["title"] = record["song"] = "示例投稿 8 · 仅 B 站（待补 BV）"
            if status == "submitted" and index == 6:
                record["title"] = record["song"] = "示例投稿 7 · 双投成功（未返回编号）"
            elif status == "submitted":
                record["tuf_record_id"] = f"synthetic-{index + 1:02d}"
                record["review_status"] = "approved" if index == 5 else "pending"
        samples_to_add.append(window.db._normalize(record))
    if samples_to_add:
        # 只为隔离预览批量初始化，避免连续多次替换同一个历史文件。
        window.db._commit([*window.db.all(), *samples_to_add])
    if args.scenario == "continuation":
        from adofai_publisher.download_tasks import (
            STATUS_CANCELLED,
            STATUS_COMPLETED,
            STATUS_FAILED,
            STATUS_PENDING,
        )

        for index, status in enumerate(
            (STATUS_PENDING, STATUS_FAILED, STATUS_CANCELLED, STATUS_COMPLETED),
            start=1,
        ):
            task_level = LevelInfo(
                tuf_id=910000 + index,
                song=f"合成下载任务 {index}",
                difficulty="P10",
            )
            task = window._download_queue.add(task_level)
            if status == STATUS_FAILED:
                window._download_queue.mark_failed(task.task_id, "合成网络中断")
            elif status == STATUS_CANCELLED:
                window._download_queue.mark_cancelled(task.task_id, "合成任务取消")
            elif status == STATUS_COMPLETED:
                completed_chart = profile / "completed-synthetic.adofai"
                completed_chart.write_text('{"angleData":[0,90],"settings":{}}', encoding="utf-8")
                window._download_queue.mark_completed(
                    task.task_id, str(completed_chart)
                )
        window._sync_download_ui()
    if args.scenario == "task-navigation":
        window.db.add({"title": "合成审核记录", "status": "submitted", "tuf_record_id": "synthetic"})
    window._refresh_history()
    if args.scan_guard:
        import zipfile
        from unittest.mock import patch
        from adofai_publisher import archive_extract

        samples = profile / "scan-samples"
        samples.mkdir()
        for title, padding in (("01-超过演示限额", 256), ("02-正常谱面", 0)):
            with zipfile.ZipFile(samples / f"{title}.zip", "x", zipfile.ZIP_STORED) as sample:
                payload = '{"angleData":[0,90,180],"settings":{"song":"正常谱面","bpm":180}}'
                sample.writestr("main.adofai", payload.encode("utf-8") + b" " * padding)
        # 仅缩小演示限额，使用真实扫描代码，不涉及外部路径。
        with patch.object(archive_extract, "MAX_MAIN_BYTES", 128):
            result = window.library_db.scan(samples)
        if len(result) != 2 or result.failed_count != 1:
            raise RuntimeError("扫描保护验收结果异常")
        window.setWindowTitle("ADOFAI GO · 扫描保护隔离验收")
    elif args.archive_variants:
        import runpy

        fixture = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tests/test_download_formats.py"))
        samples = profile / "variant-samples"
        samples.mkdir()
        chart = fixture["_CHART_BYTES"]
        payload = fixture["_build_rar4_stored"]([
            ("level.adofai", chart),
            ("extra.adofai", chart.replace(b"Archive Format", b"Extra").replace(b"184", b"210")),
        ])
        (samples / "variants.rar").write_bytes(payload)
        result = window.library_db.scan(samples)
        if len(result) != 1 or result.failed_count:
            raise RuntimeError("多变体样本扫描失败")
        window.library_db.save()
        window.setWindowTitle("ADOFAI GO · RAR 多变体离线验收")
    elif args.archive_formats:
        import runpy
        from adofai_publisher.levellookup import LevelLookup

        fixture = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tests/test_download_formats.py"))
        samples = profile / "format-samples"
        for index, (label, payload) in enumerate((
            ("7z", fixture["_DIRECTORY_7Z"]),
            ("RAR4", fixture["_build_rar4_stored"](fixture["_DIRECTORY_ENTRIES"])),
            ("RAR5", fixture["_build_rar5_stored"](fixture["_DIRECTORY_ENTRIES"])),
        )):
            lookup = LevelLookup()
            lookup.session = fixture["_ChunkedArchiveSession"](payload)
            level = LevelInfo(tuf_id=900001 + index, song=label, dl_link=fixture["_DISGUISED_URL"])
            chart = lookup.download_level(level.tuf_id, samples, "{song}", level=level, organize=False, extract=True)
            if not (chart.parent / "Empty").is_dir() or chart.read_bytes() != fixture["_CHART_BYTES"]:
                raise RuntimeError(f"{label} 合成目录验收失败")
        result = window.library_db.scan(samples)
        if len(window.library_db.all()) != 3 or result.failed_count:
            raise RuntimeError("合成格式验收失败")
        window.setWindowTitle("ADOFAI GO · 7z / RAR4 / RAR5 含文件夹离线验收")
    elif not args.scenario:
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
    if args.scenario == "help":
        window.setWindowTitle("ADOFAI GO · 帮助与反馈 · 离线合成验收")
        QTimer.singleShot(0, window, window._open_help)
    if cnb_demo:
        label = "GitHub 回退" if args.scenario == "cnb-fallback" else "CNB 免登录更新"
        window.setWindowTitle(f"ADOFAI GO · {label} · 离线合成验收")
        window.settings_page.focus_update_section()
        window._check_update("DeanClock/ADOFAI-GO", silent=True)
        QTimer.singleShot(600, window, window.settings_page.focus_update_section)
    if args.scan_guard:
        window.status_line.show_message("合成扫描完成 · 演示上限 128 字节 · 已拦截 1 个，正常读取 1 个")
    if args.archive_formats:
        window.status_line.show_message("7z、RAR4、RAR5 已分别下载并解压 · 同一张合成谱面共 3 份 · 原包已保留")
    if args.scenario == "task-navigation":
        window.setWindowTitle("ADOFAI GO · 更新与投稿记录隔离验收")
        window._check_update("")
        if args.capture_dir:
            window.settings_page.set_update_download_started()
            window.settings_page.set_update_download_progress(42, 100)
        else:
            window._start_update_download()
    if args.scenario == "continuation" and args.page == "home":
        def locate_continuation():
            from PySide6.QtWidgets import QScrollArea

            area = window.home.findChild(QScrollArea)
            if area is not None:
                area.ensureWidgetVisible(window.home.continuation_card, 0, 12)

        QTimer.singleShot(0, window, locate_continuation)
    if args.publish_overflow and args.page == "workspace" and args.stage == "publish":
        window.setWindowTitle("ADOFAI GO · 文案与发布 · 滚动验收")

        def show_editor():
            page = window.workspace
            page.stack_scroll.verticalScrollBar().setValue(page.publish_stage.y() + page.step_four.y() - 4)

        QTimer.singleShot(0, window, show_editor)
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
    if args.scenario and not cnb_demo and args.scenario not in ("preflight", "continuation", "task-navigation", "help"):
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
    if args.large_chart:
        window.setWindowTitle("ADOFAI GO · 大谱面离线验收")
        window.settings.set("level_dir", str(profile / "charts"))
        window.settings.set("auto_extract_levels", True)
        window._download_library_card(LevelInfo(
            tuf_id=840, song="大谱面解压验收 · 合成数据", difficulty="P10",
            dl_link="https://example.invalid/sample.zip",
        ))
        window._show_download_tasks()
    print(f"临时验收目录：{profile}", flush=True)
    try:
        if args.capture_dir:
            args.capture_dir.mkdir(parents=True, exist_ok=True)
            if args.capture_current:
                for _ in range(12):
                    app.processEvents()
                output = args.capture_dir / "workspace-publish.png"
                if window.size().toTuple() != (width, height) or not window.grab().save(str(output)):
                    raise RuntimeError((window.size(), output))
                return 0
            for page, tab, stage in (("home", "", ""), ("workspace", "", "video"),
                                     ("workspace", "", "performance"), ("workspace", "", "publish"),
                                     ("preview", "", ""), ("history", "", ""),
                                     ("library", "local", ""), ("library", "online", ""),
                                     ("umm", "", ""), ("umm", "tools", ""),
                                     ("settings", "appearance", ""), ("settings", "publishing", ""),
                                     ("settings", "accounts", ""), ("settings", "game", ""),
                                     ("settings", "obs", ""), ("settings", "data", ""), ("settings", "about", ""),
                                     ("styleguide", "", "")):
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
