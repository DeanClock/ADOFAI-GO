from __future__ import annotations

import hashlib
import json
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDockWidget, QHBoxLayout, QLabel, QPushButton, QWidget

from adofai_publisher.models import LevelInfo
from tools.preview_feedback import FeedbackPreview


class OrganizerPreview(FeedbackPreview):
    def _install(self) -> None:
        if self.scenario == "disk-organize":
            self._prepare_organizer()
        else:
            self._prepare_ambiguity()
        self.window.settings.set("level_dir", str(self.levels))
        self.window.open_page("library", "local")
        self.window.setWindowTitle(f"ADOFAI GO · 隔离源码验收 · {self.scenario}")

    def _build_controls(self) -> None:
        dock = QDockWidget("离线合成验收 · 仅本次临时资料", self.window)
        dock.setFeatures(QDockWidget.DockWidgetFeature.NoDockWidgetFeatures)
        content = QWidget(dock)
        layout = QHBoxLayout(content)
        if self.scenario == "disk-organize":
            description = (
                "8 张合成谱面：独立、共父目录、根目录及混合 ZIP 可单独整理；"
                "真正嵌套的两张目录谱应冲突。全选可移动 → 应用 → 撤销，可核对完整性。"
            )
            action_text = "打开磁盘整理预览"
        else:
            description = (
                "自动搜索后，唯一数值匹配可勾选；同数值多评级、仅名称变体均须点击候选手动选择，"
                "不能只勾行默认接受第一项。全部候选为离线合成数据。"
            )
            action_text = "打开歧义绑定助手"
        self.description = QLabel(description, content)
        self.description.setWordWrap(True)
        layout.addWidget(self.description, 1)
        self.action_button = QPushButton(action_text, content)
        self.action_button.setObjectName("PrimaryButton")
        self.action_button.clicked.connect(self.activate)
        layout.addWidget(self.action_button)
        if self.scenario == "disk-organize":
            self.verify_button = QPushButton("核对合成文件完整性", content)
            self.verify_button.clicked.connect(self.verify_files)
            layout.addWidget(self.verify_button)
        dock.setWidget(content)
        self.window.addDockWidget(Qt.DockWidgetArea.TopDockWidgetArea, dock)

    def activate(self) -> None:
        if self._closing:
            return
        if self.scenario == "disk-organize":
            self.window._open_disk_organizer()
        else:
            self.window._open_batch_bind()

    def allows(self, worker: Any) -> bool:
        from adofai_publisher.workers import (
            BatchLevelLookupWorker,
            LevelOrganizePreviewWorker,
            LevelOrganizeWorker,
        )

        if self._closing:
            return False
        if self.scenario == "binding-ambiguity":
            return isinstance(worker, BatchLevelLookupWorker) and all(
                str(target.get("key") or "") in self.preview_keys
                for target in worker.targets
            )
        if isinstance(worker, LevelOrganizePreviewWorker):
            return (
                Path(worker.root).resolve() == self.levels.resolve()
                and Path(worker.library_path).resolve() == self.window.library_db.path.resolve()
            )
        return (
            isinstance(worker, LevelOrganizeWorker)
            and Path(worker.root).resolve() == self.levels.resolve()
            and Path(worker.library_path).resolve() == self.window.library_db.path.resolve()
            and Path(worker.history_dir).resolve() == self.profile / "organize_history"
        )

    def _prepare_organizer(self) -> None:
        cases = (
            ("inbox/独立父目录/alpha.zip", "ZIP 独立父目录", "P10"),
            ("inbox/共用父目录/beta.zip", "ZIP 共用父目录 A", "G2"),
            ("inbox/共用父目录/gamma.adozip", "ZIP 共用父目录 B", "U3"),
            ("root-delta.zip", "ZIP 根目录", "P11"),
            ("inbox/混合/epsilon.zip", "ZIP 混合目录", "G4"),
            ("inbox/混合/解压谱面/level.adofai", "已解压混合谱面", "U5"),
            ("inbox/嵌套父谱/level.adofai", "嵌套父谱", "P7"),
            ("inbox/嵌套父谱/子谱/level.adofai", "嵌套子谱", "G7"),
        )
        ratings = {}
        for index, (relative, song, difficulty) in enumerate(cases):
            path = self.levels / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            chart = self._chart(song, [0, 90, 180])
            if path.suffix in (".zip", ".adozip"):
                with zipfile.ZipFile(path, "w") as archive:
                    archive.writestr("level.adofai", chart)
                    archive.writestr("song.ogg", b"synthetic archive audio")
            else:
                path.write_bytes(chart)
                (path.parent / "song.ogg").write_bytes(b"synthetic directory audio")
            ratings[song] = (991001 + index, difficulty)
        self.marker = self.levels / "inbox/共用父目录/旁观文件.txt"
        self.marker.write_text("只保留在原处，不随 ZIP 移动。", encoding="utf-8")
        db = self.window.library_db
        db.scan(self.levels)
        for entry in list(db.all()):
            tuf_id, difficulty = ratings[entry["song"]]
            bound = db.bind_tuf(
                entry["key"],
                LevelInfo(tuf_id=tuf_id, song=entry["song"], difficulty=difficulty),
            )
            db.assign_collection(bound["key"], "合成准备分类")
            db.assign_collection(bound["key"], "")
        db.save()
        self.original_files = self._inventory()
        self.window._refresh_library()

    def _inventory(self) -> dict[str, tuple[int, str]]:
        inventory = {}
        for path in sorted(self.levels.rglob("*")):
            if not path.is_file():
                continue
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            inventory[path.relative_to(self.levels).as_posix()] = (
                path.stat().st_size, digest.hexdigest()
            )
        return inventory

    def verify_files(self) -> bool:
        actual = self._inventory()
        same_contents = Counter(actual.values()) == Counter(self.original_files.values())
        marker_unchanged = self.marker.is_file() and (
            actual.get(self.marker.relative_to(self.levels).as_posix())
            == self.original_files[self.marker.relative_to(self.levels).as_posix()]
        )
        valid = same_contents and marker_unchanged
        if valid:
            state = "且所有文件已回到原位置" if actual == self.original_files else "；整理后的布局已改变"
            message = f"合成文件核对通过：{len(actual)} 个文件内容一致，旁观文件未移动{state}。"
        else:
            message = "合成文件核对失败：内容或旁观文件位置发生非预期变化。"
        self.description.setText(message)
        self.window.status_line.show_message(message)
        return valid

    def _prepare_ambiguity(self) -> None:
        from adofai_publisher import workers
        from adofai_publisher.levellookup import LookupCancelled

        names = ("合成同包多评级", "合成名称变体", "合成唯一匹配")
        for index, name in enumerate(names):
            path = self.levels / name / "level.adofai"
            path.parent.mkdir(parents=True)
            payload = json.loads(self._chart(name, [0, 90, 180, 270, 0][:index + 3]))
            payload["settings"]["bpm"] = 180 + index
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        db = self.window.library_db
        db.scan(self.levels)
        db.save()
        self.preview_keys = {entry["key"] for entry in db.all()}
        candidates = []
        for tuf_id, song, difficulty, bpm, tilecount in (
            (992001, names[0], "U14", 180, 3),
            (992002, names[0], "U15", 180, 3),
            (992003, names[1] + " [Nerfed]", "G5", 181, 40),
            (992004, names[1] + " [Original]", "G8", 181, 41),
            (992005, names[2], "P10", 182, 5),
        ):
            candidates.append(LevelInfo(
                tuf_id=tuf_id, song=song, difficulty=difficulty,
                bpm=bpm, tilecount=tilecount,
                raw={"bpm": bpm, "tilecount": tilecount, "midspinCount": 0, "autoTileCount": 0},
            ))

        class OfflineLookup:
            def search(self, query: str, limit: int = 100, cancel_event=None) -> list[LevelInfo]:
                if cancel_event is not None and cancel_event.is_set():
                    raise LookupCancelled("已停止离线合成查询")
                matches = [
                    level for level in candidates
                    if f"bpm={int(level.bpm or 0)}" in query or names[(int(level.bpm or 180) - 180)] in query
                ]
                return matches[:limit]

            def close(self) -> None:
                pass

        self._replace(workers, "LevelLookup", OfflineLookup)
        self.window._refresh_library()
