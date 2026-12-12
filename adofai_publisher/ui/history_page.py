from __future__ import annotations

from typing import Any

from PySide6.QtCore import QEvent, QTimer, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QBoxLayout,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..tuf_review import normalize_review_status, review_text
from .interactions import set_tone
from .theme import active_theme, palette, text_scale
from .widgets import Card, ChoiceCombo, FlowLayout


def _scroll_container(inner: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setWidget(inner)
    return area


def _label(text: str, object_name: str = "") -> QLabel:
    label = QLabel(text)
    if object_name:
        label.setObjectName(object_name)
    return label


def _status_text(status: str | None) -> str:
    return {
        "draft": "草稿",
        "bili_only": "仅 B 站",
        "bili_uploaded": "已上 B 站",
        "submitted": "已双投",
        "failed": "失败",
    }.get(status or "", status or "-")


class HistoryPage(QWidget):
    loadRequested = Signal(dict)
    deleteRequested = Signal(str)
    refreshRequested = Signal()
    clearRequested = Signal()
    reviewSyncRequested = Signal()
    tufListRequested = Signal()

    #: 状态下拉的 (值, 文案) —— 文案与 ``_status_text()`` 一致。
    STATUS_FILTERS: tuple[tuple[str, str], ...] = (
        ("draft", "草稿"),
        ("bili_only", "仅 B 站"),
        ("bili_uploaded", "已上 B 站"),
        ("submitted", "已双投"),
        ("failed", "失败"),
    )
    #: 审核下拉的取值 —— 文案走 ``review_text()``，与表格「审核」列一致。
    REVIEW_FILTERS: tuple[str, ...] = ("pending", "approved", "declined")

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._records: list[dict[str, Any]] = []
        self._filtered_records: list[dict[str, Any]] = []
        self._details_dialog: QDialog | None = None
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        content = QWidget()
        outer = QVBoxLayout(content)
        self.history_scroll = _scroll_container(content)
        self.history_scroll.setFrameShape(QFrame.Shape.NoFrame)
        root.addWidget(self.history_scroll)
        outer.setContentsMargins(28, 8, 28, 18)
        outer.setSpacing(12)
        toolbar = FlowLayout(h_spacing=8, v_spacing=6)
        self.count_label = _label("0 条记录", "Muted")
        toolbar.addWidget(self.count_label)
        self.review_sync_button = QPushButton("同步审核状态")
        self.review_sync_button.setToolTip(
            "从 TUF 读取已投稿记录的审核进度（待处理 / 已通过 / 未通过）"
        )
        self.review_sync_button.clicked.connect(self.reviewSyncRequested)
        self.tuf_list_button = QPushButton("查看 TUF 投稿记录")
        self.tuf_list_button.setToolTip(
            "只读列出 TUF 服务器上当前账号的 pass 投稿，不依赖本地记录"
        )
        self.tuf_list_button.clicked.connect(self.tufListRequested)
        refresh = QPushButton("刷新")
        refresh.clicked.connect(self.refreshRequested)
        load = QPushButton("载入选中")
        load.setObjectName("PrimaryButton")
        load.clicked.connect(self._load_selected)
        delete = QPushButton("删除选中")
        delete.setObjectName("DangerButton")
        delete.clicked.connect(self._delete_selected)
        clear = QPushButton("清空")
        clear.setObjectName("DangerButton")
        clear.clicked.connect(self._clear)
        toolbar.addWidget(self.review_sync_button)
        toolbar.addWidget(self.tuf_list_button)
        toolbar.addWidget(refresh)
        self.show_details_button = QPushButton("查看详情")
        self.show_details_button.clicked.connect(self.show_selected_details)
        toolbar.addWidget(self.show_details_button)
        toolbar.addWidget(load)
        toolbar.addWidget(delete)
        toolbar.addWidget(clear)
        outer.addLayout(toolbar)

        filter_row = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.filter_row = filter_row
        filter_row.setSpacing(8)
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("搜索曲名 / 标题 / BV 号 / TUF 编号")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setToolTip("输入关键字即时过滤下面的记录")
        self.status_combo = ChoiceCombo()
        self.status_combo.setToolTip("按投稿状态筛选")
        self.status_combo.addItem("全部状态", "")
        for value, text in self.STATUS_FILTERS:
            self.status_combo.addItem(text, value)
        self.review_combo = ChoiceCombo()
        self.review_combo.setToolTip("按 TUF 审核状态筛选")
        self.review_combo.addItem("全部审核", "")
        for value in self.REVIEW_FILTERS:
            self.review_combo.addItem(review_text(value), value)
        filter_row.addWidget(self.search_input, 1)
        filter_row.addWidget(self.status_combo)
        filter_row.addWidget(self.review_combo)
        outer.addLayout(filter_row)

        self.table = QTableWidget(0, 8)
        self.table.setMinimumWidth(0)
        self.table.setMinimumHeight(280)
        self.table.setHorizontalHeaderLabels(
            ["时间", "谱面", "难度", "精准度", "BV 号", "TUF", "状态", "审核"]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        # All columns stay interactive. Do not combine last-section stretching
        # with content resizing: the next drag would reapply stretch and make
        # the review column jump. Set sensible widths once, not on each render.
        header = self.table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setMinimumSectionSize(56)
        header.setMaximumSectionSize(480)
        metrics = self.table.fontMetrics()
        widths = (
            metrics.horizontalAdvance("2026-11-30 11:16") + 24,
            260,
            64,
            88,
            metrics.horizontalAdvance("BV1xx411c7mD") + 24,
            56,
            metrics.horizontalAdvance("已上 B 站") + 24,
            metrics.horizontalAdvance("未通过") + 24,
        )
        for column, width in enumerate(widths):
            header.resizeSection(column, width)
        header.setToolTip("拖动列边界调整宽度（56–480）；放不下时可使用底部横向滚动条")
        self.table.setHorizontalScrollMode(QTableWidget.ScrollMode.ScrollPerPixel)
        self.table.setToolTip("右键：载入到工作台、复制 BV 号、打开 B 站视频或删除记录")
        self.table.doubleClicked.connect(lambda _: self.show_selected_details())
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        self.table.installEventFilter(self)
        self.table.itemSelectionChanged.connect(self._refresh_details)
        self.history_columns = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.history_columns.setSpacing(14)
        self.history_columns.addWidget(self.table, 3)
        self.detail_card = Card("投稿详情", "选中一条记录可查看详情并载入工作台。")
        self.detail_text = QPlainTextEdit()
        self.detail_text.setReadOnly(True)
        self.detail_text.setMinimumWidth(0)
        self.detail_text.setMinimumHeight(130)
        self.detail_card.body.addWidget(self.detail_text)
        self.detail_load_button = QPushButton("载入到工作台")
        self.detail_load_button.setObjectName("PrimaryButton")
        self.detail_load_button.clicked.connect(self._load_selected)
        self.detail_card.body.addWidget(self.detail_load_button)
        self.history_columns.addWidget(self.detail_card, 2)
        outer.addLayout(self.history_columns, 1)
        self.failure_label = _label("", "StatusText")
        self.failure_label.setWordWrap(True)
        self.failure_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.failure_label.hide()
        outer.addWidget(self.failure_label)
        self._refresh_details()

        self.empty_label = _label("还没有投稿记录。完成一次双投后会出现在这里。", "Muted")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        outer.addWidget(self.empty_label)

        self.search_input.textChanged.connect(lambda _text: self._apply_filters())
        self.status_combo.currentIndexChanged.connect(
            lambda _index: self._apply_filters()
        )
        self.review_combo.currentIndexChanged.connect(
            lambda _index: self._apply_filters()
        )
        self._adapt_history_layout()

    def set_records(self, records: list[dict[str, Any]]) -> None:
        self._records = list(records)
        self._apply_filters()

    def remember(self, records: list[dict[str, Any]]) -> None:
        self._records = list(records)

    # -- 过滤与渲染 ---------------------------------------------------------

    def _matches_query(self, record: dict[str, Any], query: str) -> bool:
        haystack = " ".join(
            str(record.get(key) or "")
            for key in ("song", "title", "bvid", "tuf_record_id", "tuf_id")
        ).lower()
        return query in haystack

    def _apply_filters(self) -> None:
        """按搜索框 / 状态 / 审核过滤，只重建表格，不动完整 ``_records``。"""

        query = self.search_input.text().strip().lower()
        status = self.status_combo.currentData() or ""
        review = self.review_combo.currentData() or ""
        filtered: list[dict[str, Any]] = []
        for record in self._records:
            if query and not self._matches_query(record, query):
                continue
            if status and (record.get("status") or "") != status:
                continue
            if review and normalize_review_status(record.get("review_status")) != review:
                continue
            filtered.append(record)
        self._filtered_records = filtered
        self._render_rows(filtered)
        total = len(self._records)
        self.count_label.setText(f"{len(filtered)} / {total} 条记录")
        if filtered:
            self.empty_label.setVisible(False)
            self.table.setVisible(True)
            self._adapt_history_layout()
            return
        self.table.setVisible(False)
        self.empty_label.setText(
            "没有符合筛选条件的记录。"
            if total
            else "还没有投稿记录。完成一次双投后会出现在这里。"
        )
        self.empty_label.setVisible(True)
        self._adapt_history_layout()

    def _render_rows(self, records: list[dict[str, Any]]) -> None:
        selected_id = self._selected_id()
        self.table.setRowCount(0)
        for record in records:
            row = self.table.rowCount()
            self.table.insertRow(row)
            values = [
                str(record.get("created_at", ""))[:16].replace("T", " "),
                record.get("song") or record.get("title") or "-",
                record.get("difficulty") or "-",
                record.get("accuracy") or "-",
                record.get("bvid") or "-",
                "是" if record.get("tuf_record_id") else "-",
                _status_text(record.get("status")),
                review_text(record.get("review_status")) or "-",
            ]
            for column, text in enumerate(values):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, record.get("id"))
                self.table.setItem(row, column, item)
            status_item = self.table.item(row, 6)
            if status_item is not None:
                status_item.setData(
                    Qt.ItemDataRole.UserRole, str(record.get("status") or "")
                )
            review_item = self.table.item(row, 7)
            if review_item is not None:
                review_item.setData(
                    Qt.ItemDataRole.UserRole,
                    normalize_review_status(record.get("review_status")),
                )
        self._apply_cell_colors()
        if records:
            selected_row = next((i for i, record in enumerate(records) if str(record.get("id") or "") == selected_id), 0)
            self.table.selectRow(selected_row)
        self._refresh_details()

    def eventFilter(self, watched, event) -> bool:
        if watched is self.table and event.type() == QEvent.Type.KeyPress and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.show_selected_details()
            return True
        return super().eventFilter(watched, event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "history_columns"):
            self._adapt_history_layout()
            QTimer.singleShot(0, self, self._adapt_history_layout)

    def _adapt_history_layout(self) -> None:
        compact = self.history_scroll.viewport().width() < max(900, 8 * text_scale())
        direction = QBoxLayout.Direction.TopToBottom if compact else QBoxLayout.Direction.LeftToRight
        self.filter_row.setDirection(direction)
        self.history_columns.setDirection(direction)
        self.detail_card.setVisible(bool(self._filtered_records))

    def show_selected_details(self, _checked: bool = False) -> QDialog | None:
        if self._record_at(self.table.currentRow()) is None:
            return None
        if self._details_dialog is not None:
            self._details_dialog.raise_()
            self._details_dialog.activateWindow()
            return self._details_dialog
        dialog = QDialog(self)
        dialog.setWindowTitle("投稿详情")
        dialog.resize(min(680, max(360, self.width() - 48)), min(620, max(360, self.height() - 48)))
        layout = QVBoxLayout(dialog)
        text = QPlainTextEdit(self.detail_text.toPlainText())
        text.setReadOnly(True)
        text.setObjectName("HistoryDetailText")
        layout.addWidget(text, 1)
        actions = FlowLayout(h_spacing=8, v_spacing=6)
        load_button = QPushButton("载入到工作台")
        load_button.setObjectName("PrimaryButton")
        load_button.setAutoDefault(False)
        load_button.clicked.connect(self._load_selected)
        load_button.clicked.connect(dialog.accept)
        actions.addWidget(load_button)
        close_button = QPushButton("关闭")
        close_button.setAutoDefault(False)
        close_button.clicked.connect(dialog.reject)
        actions.addWidget(close_button)
        layout.addLayout(actions)
        self._details_dialog = dialog
        dialog.finished.connect(lambda _result: setattr(self, "_details_dialog", None))
        dialog.finished.connect(dialog.deleteLater)
        dialog.open()
        return dialog

    def set_error(self, message: str) -> None:
        """持久保留失败原因；Toast 可另行提醒。空消息清除提示。"""
        self.failure_label.setText(str(message or ""))
        self.failure_label.setVisible(bool(message))
        set_tone(self.failure_label, "bad" if message else None)

    def _refresh_details(self) -> None:
        record = self._record_at(self.table.currentRow())
        if not hasattr(self, "detail_text"):
            return
        self.detail_load_button.setEnabled(record is not None)
        self.show_details_button.setEnabled(record is not None)
        if record is None:
            self.detail_text.setPlainText("选中记录后可查看谱面、投稿状态与失败原因。")
            return
        fields = (
            ("标题", record.get("title") or record.get("song")),
            ("谱面", record.get("song")),
            ("难度", record.get("difficulty")),
            ("精准度", record.get("accuracy")),
            ("BV 号", record.get("bvid")),
            ("TUF 编号", record.get("tuf_id")),
            ("投稿状态", _status_text(record.get("status"))),
            ("审核状态", review_text(record.get("review_status"))),
            ("审核说明", record.get("review_message")),
            ("失败原因", record.get("last_error") or record.get("error")),
            ("时间", str(record.get("created_at") or "").replace("T", " ")),
        )
        self.detail_text.setPlainText("\n\n".join(f"{label}：{value}" for label, value in fields if value not in (None, "")))

    @staticmethod
    def _set_item_color(item: QTableWidgetItem, color: QColor | None) -> None:
        if color is None:
            item.setData(Qt.ItemDataRole.ForegroundRole, None)
        else:
            item.setForeground(color)

    def _apply_cell_colors(self) -> None:
        """给「审核」「状态」列上主题语义色；未同步 / 正常状态保持默认色。"""

        colors = palette(active_theme())
        success = QColor(colors["success"])
        warning = QColor(colors["warning"])
        danger = QColor(colors["danger"])
        review_colors = {
            "pending": warning,
            "approved": success,
            "declined": danger,
        }
        for row in range(self.table.rowCount()):
            status_item = self.table.item(row, 6)
            if status_item is not None:
                failed = status_item.data(Qt.ItemDataRole.UserRole) == "failed"
                self._set_item_color(status_item, danger if failed else None)
            review_item = self.table.item(row, 7)
            if review_item is not None:
                state = review_item.data(Qt.ItemDataRole.UserRole)
                self._set_item_color(review_item, review_colors.get(state))

    def refresh_theme(self) -> None:
        """主题切换后重新取语义色。"""

        self._apply_cell_colors()
        self._adapt_history_layout()

    # -- 选中 / 右键菜单 ----------------------------------------------------

    def _record_at(self, row: int) -> dict[str, Any] | None:
        if 0 <= row < len(self._filtered_records):
            return self._filtered_records[row]
        return None

    def _selected_id(self) -> str:
        row = self.table.currentRow()
        if row < 0:
            return ""
        item = self.table.item(row, 0)
        return str(item.data(Qt.ItemDataRole.UserRole) or "") if item else ""

    def _load_selected(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            return
        record_id = self._selected_id()
        for item in self._records:
            if item.get("id") == record_id:
                self.loadRequested.emit(item)
                return

    def _delete_selected(self) -> None:
        record_id = self._selected_id()
        if not record_id:
            return
        if QMessageBox.question(self, "删除记录", "确定删除这条历史记录？") == QMessageBox.StandardButton.Yes:
            self.deleteRequested.emit(record_id)

    def _clear(self) -> None:
        if QMessageBox.question(self, "清空历史", "确定清空全部历史记录？此操作不可撤销。") == QMessageBox.StandardButton.Yes:
            self.clearRequested.emit()

    def _copy_bvid(self, bvid: str) -> None:
        if bvid:
            QGuiApplication.clipboard().setText(bvid)

    def _open_bilibili(self, bvid: str) -> None:
        if bvid:
            QDesktopServices.openUrl(QUrl(f"https://www.bilibili.com/video/{bvid}"))

    def _build_row_menu(self, row: int) -> QMenu:
        """构造某一行记录的右键菜单（测试直接调用，不弹出）。"""

        record = self._record_at(row) or {}
        bvid = str(record.get("bvid") or "").strip()
        menu = QMenu(self)
        load_action = menu.addAction("载入到工作台")
        load_action.triggered.connect(lambda: self.loadRequested.emit(record))
        copy_action = menu.addAction("复制 BV 号")
        copy_action.setEnabled(bool(bvid))
        copy_action.triggered.connect(lambda: self._copy_bvid(bvid))
        open_action = menu.addAction("打开 B 站视频页")
        open_action.setEnabled(bool(bvid))
        open_action.triggered.connect(lambda: self._open_bilibili(bvid))
        menu.addSeparator()
        delete_action = menu.addAction("删除记录")
        delete_action.triggered.connect(self._delete_selected)
        return menu

    def _show_context_menu(self, pos: Any) -> None:
        row = self.table.indexAt(pos).row()
        if row < 0:
            return
        self.table.selectRow(row)
        menu = self._build_row_menu(row)
        try:
            menu.exec(self.table.viewport().mapToGlobal(pos))
        finally:
            menu.deleteLater()


def _review_time_text(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return "-"
    text = text.replace("T", " ").replace("Z", "")
    return text[:16]


def _status_counts(
    items: list[dict[str, Any]], raw_counts: Any = None
) -> dict[str, int]:
    counts = {"pending": 0, "approved": 0, "declined": 0}
    if isinstance(raw_counts, dict) and any(key in raw_counts for key in counts):
        for key in counts:
            try:
                counts[key] = int(raw_counts.get(key) or 0)
            except (TypeError, ValueError):
                counts[key] = 0
        return counts
    for item in items:
        status = normalize_review_status(item.get("status"))
        if status in counts:
            counts[status] += 1
    return counts


def _field_name_text(names: Any, limit: int = 12) -> str:
    if not isinstance(names, (list, tuple)) or not names:
        return "-"
    return ", ".join(str(name) for name in names[:limit])


def _diagnostics_text(diagnostics: Any) -> str:
    """只展示字段名，不展示任何字段值。"""

    if not isinstance(diagnostics, list):
        return ""
    for diag in diagnostics:
        if not isinstance(diag, dict):
            continue
        missing = "、".join(str(item) for item in (diag.get("missing") or [])) or "-"
        return (
            f"字段诊断：缺少 {missing}；"
            f"顶层字段：{_field_name_text(diag.get('top'))}；"
            f"pass 字段：{_field_name_text(diag.get('pass'))}；"
            f"level 字段：{_field_name_text(diag.get('level'))}；"
            f"extra 字段：{_field_name_text(diag.get('extra'))}"
        )
    return ""


class TufSubmissionListDialog(QDialog):
    """只读展示 TUF 服务器上当前账号的 pass 投稿，不写任何本地记录。"""

    refreshRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("TUF 投稿记录（只读）")
        self.resize(920, 540)
        self._items: list[dict[str, Any]] = []
        self._urls: list[str] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)
        self.status_label = _label("正在读取 TUF 投稿记录…", "Muted")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            [
                "记录编号",
                "谱面编号",
                "曲名 · 艺术家 · 难度",
                "审核状态",
                "提交时间",
                "视频链接",
            ]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setToolTip("双击行可打开视频；链接列可用「复制链接」")
        self.table.doubleClicked.connect(self._open_row)
        self.table.setVisible(False)
        layout.addWidget(self.table, 1)

        self.footer = _label("", "Muted")
        self.footer.setWordWrap(True)
        layout.addWidget(self.footer)

        buttons = QHBoxLayout()
        self.refresh_button = QPushButton("重新读取")
        self.refresh_button.setToolTip("再次从 TUF 读取投稿列表")
        self.refresh_button.clicked.connect(self.refreshRequested)
        self.copy_button = QPushButton("复制链接")
        self.copy_button.setToolTip("复制选中行的视频链接")
        self.copy_button.clicked.connect(self._copy_link)
        close_button = QPushButton("关闭")
        close_button.clicked.connect(self.reject)
        buttons.addWidget(self.refresh_button)
        buttons.addWidget(self.copy_button)
        buttons.addStretch(1)
        buttons.addWidget(close_button)
        layout.addLayout(buttons)

    def set_loading(self) -> None:
        self.status_label.setText("正在读取 TUF 投稿记录…")
        self.table.setRowCount(0)
        self.table.setVisible(False)
        self.footer.setText("")
        self._items = []
        self._urls = []

    def set_failed(self, message: str) -> None:
        self.status_label.setText(message or "读取 TUF 投稿记录失败")
        self.table.setRowCount(0)
        self.table.setVisible(False)
        self.footer.setText("")

    def set_result(
        self,
        data: dict[str, Any],
        local_ids: set[str] | None = None,
    ) -> None:
        """data 为 TufSubmissionListWorker.finished 的结构。"""

        items = [item for item in (data.get("items") or []) if isinstance(item, dict)]
        failed = int(data.get("failed") or 0)
        message = str(data.get("message") or "")
        if data.get("auth_error") or data.get("retryable"):
            self.set_failed(message or "TUF 未登录，请先登录后再查看投稿记录")
            return

        self._items = items
        self._urls = []
        local_ids = local_ids or set()
        counts = _status_counts(items, data.get("counts"))
        counts_text = (
            f"（待处理 {counts['pending']} / 已通过 {counts['approved']} / "
            f"未通过 {counts['declined']}）"
        )
        diagnostic_text = _diagnostics_text(data.get("diagnostics"))
        if not items:
            self.status_label.setText(message or "TUF 上还没有 pass 投稿记录。")
            self.table.setRowCount(0)
            self.table.setVisible(False)
            footer = f"共 0 条{counts_text}，读取失败 {failed} 条"
            if diagnostic_text:
                footer += f"\n{diagnostic_text}"
            self.footer.setText(footer)
            return

        note = "以下是 TUF 服务器上当前账号的 pass 投稿（只读，不修改本地记录）。"
        if failed:
            note += " 部分页读取失败，列表可能不完整。"
        if message:
            note += f"\n{message}"
        self.status_label.setText(note)

        self.table.setRowCount(0)
        for item in items:
            row = self.table.rowCount()
            self.table.insertRow(row)
            pass_id = str(item.get("pass_id") or "").strip()
            submission_id = str(
                item.get("submission_id") or item.get("id") or ""
            ).strip()
            record_id = pass_id or submission_id or "-"
            local = bool(
                (pass_id and pass_id in local_ids)
                or (submission_id and submission_id in local_ids)
            )
            if local and record_id != "-":
                record_id = f"{record_id}（本地已有）"
            song = str(item.get("song") or item.get("title") or "").strip()
            artist = str(item.get("artist") or "").strip()
            difficulty = str(item.get("difficulty") or "").strip()
            song_text = (
                " · ".join(part for part in (song, artist, difficulty) if part)
                or "-"
            )
            link = str(item.get("video_link") or "").strip()
            if not link:
                bvid = str(item.get("bvid") or "").strip()
                link = f"https://www.bilibili.com/video/{bvid}" if bvid else ""
            self._urls.append(link)
            values = [
                record_id,
                str(item.get("level_id") or "").strip() or "-",
                song_text,
                review_text(item.get("status")) or "未知",
                _review_time_text(item.get("created_at")),
                link or "-",
            ]
            for column, text in enumerate(values):
                cell = QTableWidgetItem(text)
                if column == 0 and submission_id and submission_id != pass_id:
                    cell.setToolTip(f"submission id：{submission_id}")
                if column == 5 and link:
                    cell.setToolTip(link)
                self.table.setItem(row, column, cell)
        self.table.resizeColumnsToContents()
        self.table.setVisible(True)
        total = int(data.get("total") or len(items))
        footer = f"共 {total} 条{counts_text}，读取失败 {failed} 条"
        if diagnostic_text:
            footer += f"\n{diagnostic_text}"
        self.footer.setText(footer)

    def _open_row(self, index: Any) -> None:
        row = index.row() if hasattr(index, "row") else int(index)
        if 0 <= row < len(self._urls) and self._urls[row]:
            QDesktopServices.openUrl(QUrl(self._urls[row]))

    def _copy_link(self) -> None:
        row = self.table.currentRow()
        if not (0 <= row < len(self._urls)) or not self._urls[row]:
            return
        QGuiApplication.clipboard().setText(self._urls[row])
        self.copy_button.setText("已复制")
        QTimer.singleShot(1500, lambda: self.copy_button.setText("复制链接"))
