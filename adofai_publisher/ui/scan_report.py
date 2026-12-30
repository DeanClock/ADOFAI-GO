from __future__ import annotations

from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFrame,
    QGridLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .dialog_layout import DialogActionLayout, DialogLayoutController
from .theme import active_theme, metrics, palette, theme_bus


_COUNT_CARDS = (
    ("created", "新增"),
    ("updated", "更新"),
    ("skipped", "跳过"),
    ("failed", "失败"),
    ("extracted", "解压"),
)


def _as_count(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return 0


def _as_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    return "" if value is None else str(value)


class _RetryDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index):
        if not index.flags() & Qt.ItemFlag.ItemIsUserCheckable:
            super().paint(painter, option, index)
            return
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        style = opt.widget.style()
        # 与 Qt 默认点击区域一致，单独绘制勾选框，避免系统勾号与行底色混用。
        box = style.subElementRect(QStyle.SE_ItemViewItemCheckIndicator, opt, opt.widget)
        opt.features &= ~QStyleOptionViewItem.HasCheckIndicator
        style.drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)
        selected = opt.state & QStyle.State_Selected
        ink = opt.palette.highlightedText() if selected else opt.palette.text()
        # 勾号与框底用主题的正文和底色配对，避免用中间亮度的高亮紫绘制细线。
        paper = max((opt.palette.text(), opt.palette.base()),
                    key=lambda brush: abs(brush.color().lightness() - ink.color().lightness()))
        checked = opt.checkState == Qt.Checked
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.translate(box.topLeft())
        painter.scale(box.width() / 16, box.height() / 16)
        painter.setPen(QPen(ink, 1.6))
        painter.setBrush(ink if checked else paper)
        painter.drawRoundedRect(QRectF(0.8, 0.8, 14.4, 14.4), 3, 3)
        if checked:
            painter.setPen(QPen(paper, 2.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.drawPolyline(QPolygonF([QPointF(3.5, 8), QPointF(7, 11.5), QPointF(12.5, 4.5)]))
        painter.restore()


class _PathDelegate(QStyledItemDelegate):
    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        option.textElideMode = Qt.TextElideMode.ElideLeft


class _MetricCard(QFrame):
    def __init__(self, title: str, value: str) -> None:
        super().__init__()
        m = metrics()
        self.setObjectName("StatCard")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(0)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(m.space_12, m.space_8, m.space_12, m.space_8)
        layout.setSpacing(0)
        self.value_label = QLabel(value)
        self.value_label.setObjectName("StatValue")
        self.value_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.label = QLabel(title)
        self.label.setObjectName("StatLabel")
        self.label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.value_label)
        layout.addWidget(self.label)


class ScanReportDialog(QDialog):
    retryRequested = Signal(list)
    locateRequested = Signal(str)

    def __init__(self, payload: dict[str, Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        raw = payload if isinstance(payload, dict) else {}
        self._palette = palette(active_theme())
        self.extract_archives = bool(raw.get("extract_archives"))
        self.cached = _as_count(raw.get("cached"))
        self.force_rescan = bool(raw.get("force_rescan"))
        self.is_retry_report = "retry_count" in raw or "retained_count" in raw
        self.retry_count = _as_count(raw.get("retry_count"))
        self.retained_count = _as_count(raw.get("retained_count"))
        self.counts = {
            "created": _as_count(raw.get("created", raw.get("count", 0))),
            "updated": _as_count(raw.get("updated")),
            "skipped": _as_count(raw.get("skipped")),
            "failed": _as_count(raw.get("failed")),
            "extracted": _as_count(raw.get("extracted")),
        }
        self.issues = self._normalize_issues(raw.get("issues"))
        self._metric_columns = 0

        self.setObjectName("ScanReportDialog")
        self.setWindowTitle("本次重试报告" if self.is_retry_report else "导入报告")
        self.resize(960, 680 if self.issues else 430)
        self._build_ui()
        theme_bus().changed.connect(self.refresh_theme)

    @staticmethod
    def _normalize_issues(raw_issues: Any) -> list[dict[str, Any]]:
        if not isinstance(raw_issues, list):
            return []
        issues: list[dict[str, Any]] = []
        for raw in raw_issues:
            if not isinstance(raw, dict):
                continue
            kind = _as_text(raw.get("kind"))
            issues.append(
                {
                    "path": _as_text(raw.get("path")),
                    "kind": kind,
                    "reason": _as_text(raw.get("reason")),
                    "retryable": bool(raw.get("retryable")) and "跳过" not in kind,
                }
            )
        return issues

    def _hint_text(self) -> str:
        if self.is_retry_report:
            return f"仅统计本次重试的 {self.retry_count} 项。"
        note = "已忽略缓存，强制重新扫描。" if self.force_rescan else (
            f"已复用 {self.cached} 份未变更的谱面信息。" if self.cached else ""
        )
        if self.counts["failed"]:
            return note + "解析失败的谱面仍会显示在库中，可能同时计入新增或更新。"
        return note or "扫描已完成。"

    def _build_ui(self) -> None:
        m = metrics()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(m.space_16, m.space_16, m.space_16, m.space_16)
        outer.setSpacing(m.space_12)
        self.overview = QVBoxLayout()
        outer.addLayout(self.overview)

        self.title_label = QLabel("本次重试报告" if self.is_retry_report else "导入报告")
        self.title_label.setObjectName("PageTitle")
        self.overview.addWidget(self.title_label)

        self.hint = QLabel(self._hint_text())
        self.hint.setObjectName("Faint")
        self.hint.setWordWrap(True)
        self.hint.setTextFormat(Qt.TextFormat.PlainText)
        self.overview.addWidget(self.hint)

        self.retained_label = QLabel(
            f"列表保留其他问题 {self.retained_count} 项"
            if self.is_retry_report else ""
        )
        self.retained_label.setObjectName("ChipWarn")
        self.retained_label.setWordWrap(True)
        self.retained_label.setTextFormat(Qt.TextFormat.PlainText)
        self.retained_label.setVisible(self.is_retry_report)
        self.overview.addWidget(self.retained_label)

        self.metrics_host = QWidget(self)
        self._metrics_grid = QGridLayout(self.metrics_host)
        self._metrics_grid.setContentsMargins(0, 0, 0, 0)
        self._metrics_grid.setHorizontalSpacing(m.space_8)
        self._metrics_grid.setVerticalSpacing(m.space_8)
        self.metric_cards: list[_MetricCard] = []
        self.metric_labels: dict[str, QLabel] = {}
        self.count_labels: dict[str, QLabel] = {}
        for key, title in _COUNT_CARDS:
            if key == "extracted" and not self.extract_archives:
                title = "解压（未开启）"
            card = _MetricCard(title, str(self.counts[key]))
            if key == "extracted":
                note = "本次扫描已开启自动解压" if self.extract_archives else "本次扫描未开启自动解压"
                card.setToolTip(note)
                card.label.setToolTip(note)
                card.value_label.setToolTip(note)
            self.metric_cards.append(card)
            self.metric_labels[key] = card.label
            self.count_labels[key] = card.value_label
        self.extract_label = self.metric_labels["extracted"]
        self.overview.addWidget(self.metrics_host)

        self.table = QTableWidget(0, 5)
        self.table.setObjectName("ScanIssueTable")
        self.table.setAccessibleName("扫描问题列表")
        self.table.setHorizontalHeaderLabels(["选择", "路径", "类型", "原因", "状态"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        self.table.setItemDelegateForColumn(0, _RetryDelegate(self.table))
        self.table.setItemDelegateForColumn(1, _PathDelegate(self.table))
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setHighlightSections(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setColumnWidth(0, max(44, self.table.fontMetrics().horizontalAdvance("选择") + 24))
        outer.addWidget(self.table, 1)

        self.empty_label = QLabel(
            "本次重试没有需要处理的问题。" if self.is_retry_report
            else "本次扫描没有需要处理的问题。"
        )
        self.empty_label.setObjectName("ChartEmpty")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setWordWrap(True)
        outer.addWidget(self.empty_label, 1)

        self.selection_label = QLabel("")
        self.selection_label.setObjectName("Faint")
        self.selection_label.setWordWrap(True)
        outer.addWidget(self.selection_label)

        actions = DialogActionLayout()
        self.locate_button = QPushButton("定位")
        self.locate_button.setObjectName("GhostButton")
        self.locate_button.setToolTip("打开当前项所在目录")
        self.locate_button.clicked.connect(self._locate_current)
        self.retry_button = QPushButton("重试")
        self.retry_button.setObjectName("PrimaryButton")
        self.retry_button.setToolTip("仅重试已勾选的失败项")
        self.retry_button.clicked.connect(self._retry_selected)
        self.close_button = QPushButton("关闭")
        self.close_button.setObjectName("GhostButton")
        self.close_button.clicked.connect(self.reject)
        for button in (self.locate_button, self.retry_button, self.close_button):
            button.setAutoDefault(False)
            actions.addWidget(button)
        outer.addLayout(actions)

        self._fill_table()
        self.table.itemChanged.connect(self._update_actions)
        self.table.currentCellChanged.connect(self._update_actions)
        self._reflow_metrics()
        self._update_actions()
        self._dialog_layout = DialogLayoutController(
            self,
            tables=(self.table,),
            on_reflow=self._reflow_metrics,
        )

    def _fill_table(self) -> None:
        self.table.setUpdatesEnabled(False)
        self.table.blockSignals(True)
        try:
            self.table.setRowCount(len(self.issues))
            for row, issue in enumerate(self.issues):
                retryable = issue["retryable"]
                check = QTableWidgetItem("" if retryable else "—")
                flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                if retryable:
                    flags |= Qt.ItemFlag.ItemIsUserCheckable
                    check.setCheckState(Qt.CheckState.Unchecked)
                    check.setToolTip("勾选后可重试")
                else:
                    check.setToolTip("此项不可重试")
                check.setFlags(flags)
                check.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                check.setData(Qt.ItemDataRole.UserRole, issue["path"])
                self.table.setItem(row, 0, check)

                path = QTableWidgetItem(issue["path"])
                path.setToolTip(issue["path"])
                self.table.setItem(row, 1, path)

                kind = QTableWidgetItem(issue["kind"])
                kind.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                kind.setToolTip(issue["kind"])
                self.table.setItem(row, 2, kind)

                reason = QTableWidgetItem(issue["reason"])
                reason.setToolTip(issue["reason"])
                self.table.setItem(row, 3, reason)

                status = QTableWidgetItem("可重试" if retryable else "不可重试")
                status.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                tone = self._tone_for(issue)
                status.setForeground(QColor(self._palette[tone]))
                status.setToolTip(
                    "失败项可勾选后重试" if retryable else self._unavailable_tip(issue)
                )
                self.table.setItem(row, 4, status)
            has_issues = bool(self.issues)
            self.table.setVisible(has_issues)
            self.empty_label.setVisible(not has_issues)
            if has_issues:
                self.table.setCurrentCell(0, 1)
        finally:
            self.table.blockSignals(False)
            self.table.setUpdatesEnabled(True)

    @staticmethod
    def _tone_for(issue: dict[str, Any]) -> str:
        if issue["retryable"]:
            return "danger"
        if "跳过" in issue["kind"]:
            return "faint"
        return "muted"

    @staticmethod
    def _unavailable_tip(issue: dict[str, Any]) -> str:
        if "跳过" in issue["kind"]:
            return "跳过项不可重试"
        return "此项本次不可重试"

    def _checked_paths(self) -> list[str]:
        paths: dict[str, None] = {}
        for row, issue in enumerate(self.issues):
            if not issue["retryable"]:
                continue
            item = self.table.item(row, 0)
            if item is None or item.checkState() != Qt.CheckState.Checked:
                continue
            path = issue["path"]
            paths[path] = None
        return list(paths)

    def _update_actions(self, *_args: object) -> None:
        paths = self._checked_paths()
        self.retry_button.setEnabled(bool(paths))
        if paths:
            self.selection_label.setText(f"仅重试已勾选的 {len(paths)} 项")
        else:
            self.selection_label.setText("勾选失败项后可重试，悬停查看完整路径和原因。")
        self.selection_label.setVisible(bool(self.issues))
        row = self.table.currentRow()
        self.locate_button.setEnabled(0 <= row < len(self.issues))

    def _retry_selected(self) -> None:
        paths = self._checked_paths()
        if not paths:
            return
        self.retryRequested.emit(paths)
        self.accept()

    def _locate_current(self) -> None:
        row = self.table.currentRow()
        if 0 <= row < len(self.issues):
            self.locateRequested.emit(self.issues[row]["path"])

    def _reflow_metrics(self) -> None:
        m = metrics()
        needed = []
        for card in self.metric_cards:
            natural = max(
                card.value_label.sizeHint().width(),
                card.label.sizeHint().width(),
            )
            needed.append(max(m.space_32 * 2, natural + 2 * m.space_12))
        available = max(1, self.width() - 2 * m.space_16)
        widest = max(needed)
        columns = len(self.metric_cards)
        while columns > 1 and columns * widest + (columns - 1) * m.space_8 > available:
            columns -= 1
        if columns == self._metric_columns:
            return
        # 大字号下统计卡片可能占三行，收紧行距给问题列表留出空间。
        compact = columns <= 2
        self.overview.setSpacing(m.space_4 if compact else m.space_12)
        self._metrics_grid.setVerticalSpacing(m.space_4 if compact else m.space_8)
        pad = m.space_4 if compact else m.space_8
        for card in self.metric_cards:
            card.layout().setContentsMargins(m.space_12, pad, m.space_12, pad)
            self._metrics_grid.removeWidget(card)
        for column in range(len(self.metric_cards)):
            self._metrics_grid.setColumnStretch(column, 1 if column < columns else 0)
        for index, card in enumerate(self.metric_cards):
            self._metrics_grid.addWidget(card, index // columns, index % columns)
        self._metric_columns = columns
        self._metrics_grid.invalidate()

    def refresh_theme(self, _theme: str | None = None) -> None:
        self._palette = palette(active_theme())
        for row, issue in enumerate(self.issues):
            status = self.table.item(row, 4)
            if status is not None:
                status.setForeground(QColor(self._palette[self._tone_for(issue)]))
        self.table.viewport().update()
