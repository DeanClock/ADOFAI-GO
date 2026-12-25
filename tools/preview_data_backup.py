from __future__ import annotations

import json
from pathlib import Path
from zipfile import ZipFile

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QFileDialog, QLabel, QMessageBox, QPushButton


class DataBackupPreview(QObject):
    def __init__(self, window, profile: Path, scenario: str) -> None:
        super().__init__(window)
        self.window = window
        self.profile = profile
        self.destination = profile / "验收导出"
        self.destination.mkdir()
        self.source = profile / "备份来源"
        self.source.mkdir()
        self.diagnostic_destination = profile / "诊断导出"
        self.diagnostic_destination.mkdir()
        self.archive = self.destination / "ADOFAI-GO-合成数据备份.zip"
        self.sample = self.source / "含整理历史的合成备份.zip"
        self.restore_source = profile / "待恢复合成设置.json"
        self.diagnostics_archive = self.diagnostic_destination / "ADOFAI-GO-脱敏诊断.zip"
        self._seed()
        self.window.open_page("settings", "data")
        self.window.setWindowTitle("ADOFAI GO · 数据备份隔离验收")
        note = QLabel("离线合成验收：预览备份 → 导出到本场景专用目录 → 核对 ZIP。不会读取真实登录资料。")
        note.setWordWrap(True)
        self.window.settings_page.data_safety_card.body.addWidget(note)
        self.verify_button = QPushButton("核对已导出的合成备份")
        self.verify_button.clicked.connect(self.verify)
        self.window.settings_page.data_safety_card.body.addWidget(self.verify_button)
        self.restore_note = QLabel("预览并恢复备份将打开含整理历史的合成样本。勾选应用设置和谱面库索引，核对浅色主题与恢复前副本。")
        self.restore_note.setWordWrap(True)
        self.window.settings_page.data_safety_card.body.addWidget(self.restore_note)
        original = QFileDialog.getSaveFileName
        self._original_file_dialog = original
        def choose_save(*_args, **_kwargs):
            title = str(_args[1]) if len(_args) > 1 else ""
            if "诊断" in title:
                return str(self.diagnostics_archive), "ZIP 诊断包 (*.zip)"
            return str(self.archive), "ZIP 备份 (*.zip)"
        QFileDialog.getSaveFileName = staticmethod(
            choose_save
        )
        self._original_open_dialog = QFileDialog.getOpenFileName
        QFileDialog.getOpenFileName = staticmethod(lambda *_args, **_kwargs: (str(self.sample), "ZIP 备份 (*.zip)"))
        self._restore = lambda: (setattr(QFileDialog, "getSaveFileName", self._original_file_dialog), setattr(QFileDialog, "getOpenFileName", self._original_open_dialog))
        log_dir = profile / "logs"
        log_dir.mkdir(exist_ok=True)
        (log_dir / "app.log").write_text("合成错误：C:\\Users\\Synthetic\\Private\\demo.adofai 无法读取\ntoken={{SECRET_kvspmdfg}}", encoding="utf-8")
        (self.source / "settings.json").write_text(json.dumps({"theme": "light", "obs_password": {"backup_excluded": True}, "adofaitools_token": {"backup_excluded": True}}), encoding="utf-8")
        (self.source / "draft.json").write_text(json.dumps(self.window.draft.to_dict()), encoding="utf-8")
        (self.source / "records.json").write_text((profile / "records.json").read_text(encoding="utf-8"), encoding="utf-8")
        (self.source / "level_library.json").write_text('{"version":1,"schema_version":4,"collections":[],"entries":{}}', encoding="utf-8")
        from adofai_publisher.download_tasks import DownloadQueue, save_queue
        from adofai_publisher.models import LevelInfo
        queue = DownloadQueue()
        self.expected_task = queue.add(LevelInfo(tuf_id=900002, song="恢复后的合成任务"))
        save_queue(queue, self.source / "download_queue.json")
        from adofai_publisher.data_backup import export_backup
        history = self.source / "organize_history"
        history.mkdir()
        (history / "organize-example.json").write_text('{"version":3,"mode":"organize","items":[]}', encoding="utf-8")
        export_backup(self.sample, self.source)
        self._original_restore = self.window.settings_page.restore_data_callback
        self.window.settings_page.restore_data_callback = self._restore_and_verify
        self.window.settings_page.data_diagnostics_button.clicked.disconnect()
        self.window.settings_page.data_diagnostics_button.clicked.connect(self._export_and_verify_diagnostics)

    def allows(self, worker) -> bool:
        return False

    def _seed(self) -> None:
        self.window.settings.update({"obs_password": "offline-synthetic-password", "adofaitools_token": "offline-synthetic-token"})
        self.window.settings.save()
        (self.profile / "draft.json").write_text(json.dumps(self.window.draft.to_dict()), encoding="utf-8")
        history = self.profile / "organize_history"
        history.mkdir(exist_ok=True)
        (history / "organize-synthetic.json").write_text('{"version":3,"mode":"organize","status":"applied","items":[]}', encoding="utf-8")
        from adofai_publisher.models import LevelInfo
        self.window._download_queue.add(LevelInfo(tuf_id=900001, song="恢复前的合成任务"))
        self.window._save_download_queue()
        self.window._sync_download_ui()

    def verify(self) -> str:
        path = self.archive
        if not path.is_file():
            QMessageBox.information(self.window, "合成备份核对", "请先导出数据备份。")
            return ""
        with ZipFile(path) as archive:
            assert archive.testzip() is None
            settings = json.loads(archive.read("settings.json"))
            assert settings["obs_password"] == {"backup_excluded": True}
            assert settings["adofaitools_token"] == {"backup_excluded": True}
            assert "browser_profile/Cookies" not in archive.namelist()
            skipped = json.loads(archive.read("backup-manifest.json"))["skipped"]
        result = f"已核对 {path.name}：ZIP 完整，令牌与 OBS 密码已排除，{len(skipped)} 个跳过项。"
        self.window.settings_page.data_safety_status.setText(result)
        QMessageBox.information(self.window, "合成备份核对", result)
        return result

    def verify_restore(self) -> str:
        backups = sorted((self.profile / "restore_backups").glob("*/settings.json"), key=lambda path: path.stat().st_mtime_ns)
        assert backups, "没有找到恢复前的现状备份"
        assert json.loads(backups[-1].read_text(encoding="utf-8")) == json.loads(self.restore_source.read_text(encoding="utf-8"))
        assert self.window.settings.get("theme") == "light"
        assert self.window.library_db.all() == []
        result = "恢复往返核对通过：浅色主题与空谱面索引已载入，恢复前现状备份逐字段一致。"
        self.restore_note.setText(result)
        QMessageBox.information(self.window, "恢复往返核对", result)
        return result

    def verify_diagnostics(self) -> str:
        with ZipFile(self.diagnostics_archive) as archive:
            assert archive.testzip() is None
            text = "\n".join(archive.read(name).decode("utf-8") for name in archive.namelist() if name.endswith((".log", ".txt", ".json")))
            assert "Synthetic" not in text
            assert "Private" not in text
            assert "{{SECRET_kvspmdfg}}" not in text
            assert "browser_profile" not in archive.namelist()
            assert "settings.json" not in archive.namelist()
        result = "诊断包核对通过：ZIP 完整，合成个人路径与令牌已脱敏，不含设置或浏览器资料。"
        self.window.settings_page.data_safety_status.setText(result)
        QMessageBox.information(self.window, "诊断包核对", result)
        return result

    def close(self) -> None:
        self._restore()

    def _restore_and_verify(self, plan, selected):
        self.restore_source.write_bytes(self.window.settings.path.read_bytes())
        ok, message = self._original_restore(plan, selected)
        if ok and "download_queue.json" in selected:
            from adofai_publisher.download_tasks import load_queue
            self.window._save_download_queue()
            tasks = load_queue().tasks()
            if [task.task_id for task in tasks] != [self.expected_task.task_id]:
                return False, "合成下载队列再次保存后核对失败。"
            result = "下载队列核对通过：再次保存后只保留「恢复后的合成任务」。"
            self.restore_note.setText(result)
            message = result + "\n" + message
        if ok and {"settings.json", "level_library.json"} <= selected:
            self.verify_restore()
        return ok, message

    def _export_and_verify_diagnostics(self):
        existed = self.diagnostics_archive.exists()
        self.window.settings_page._export_diagnostics()
        if not existed and self.diagnostics_archive.is_file():
            self.verify_diagnostics()
