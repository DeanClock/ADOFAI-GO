"""弹窗的内容滚动、操作换行和按实际字号测宽。"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QSize, Qt, QTimer
from PySide6.QtWidgets import (
    QBoxLayout, QDialog, QFrame, QLayout, QPushButton, QScrollArea, QSizePolicy, QTableWidget,
    QVBoxLayout, QWidget,
)

from .theme import metrics


class DialogActionLayout(QLayout):
    """按控件实际 sizeHint 顺序换行，保持完整按钮文字。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._items = []
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._arrange(QRect(0, 0, width, 0), False)

    def minimumSize(self):
        result = QSize()
        for item in self._items:
            if not item.isEmpty():
                result = result.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return result + QSize(margins.left() + margins.right(), margins.top() + margins.bottom())

    def sizeHint(self):
        return self.minimumSize()

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._arrange(rect, True)

    def _arrange(self, rect, apply):
        margins = self.contentsMargins()
        area = rect.adjusted(margins.left(), margins.top(), -margins.right(), -margins.bottom())
        spacing = metrics().space_8
        x, y, height = area.x(), area.y(), 0
        for item in self._items:
            if item.isEmpty():
                continue
            hint = item.sizeHint().expandedTo(item.minimumSize())
            if x + hint.width() > area.right() + 1 and height:
                x, y, height = area.x(), y + height + spacing, 0
            if apply:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x += hint.width() + spacing
            height = max(height, hint.height())
        return y + height - rect.y() + margins.bottom()


def scrollable_dialog_body(outer: QVBoxLayout) -> tuple[QScrollArea, QVBoxLayout]:
    """给长表单提供独立正文滚动；调用方把确认/关闭按钮留在 outer。"""
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    content = QWidget()
    content.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    body = QVBoxLayout(content)
    body.setContentsMargins(0, 0, metrics().space_8, 0)
    body.setSpacing(metrics().space_12)
    area.setWidget(content)
    outer.addWidget(area, 1)
    return area, body


class DialogLayoutController(QObject):
    """用真实控件宽度重排表单行，主题/字号/数据改变时重新计算。"""

    def __init__(self, dialog: QWidget, *rows: QBoxLayout,
                 tables: tuple[QTableWidget, ...] = (),
                 on_reflow: Callable[[], None] | None = None) -> None:
        super().__init__(dialog)
        self._dialog = dialog
        self._rows = rows
        self._tables = tables
        self._on_reflow = on_reflow
        self._pending = False
        self._updating = False
        self._initial_fit = False
        dialog.installEventFilter(self)
        self._schedule()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Show and not self._initial_fit:
            self._initial_fit = True
            self._fit_initial_size()
        if event.type() in (QEvent.Type.Resize, QEvent.Type.FontChange,
                            QEvent.Type.StyleChange, QEvent.Type.LayoutRequest,
                            QEvent.Type.Show):
            self._schedule()
        return False

    def _fit_initial_size(self):
        if not isinstance(self._dialog, QDialog):
            return
        screen = self._dialog.screen()
        if screen is None:
            return
        # 只约束初次打开；用户之后主动放大窗口仍然有效。
        bounds = screen.availableGeometry().size()
        owner = self._dialog.parentWidget()
        if owner is not None and owner.isVisible():
            bounds = bounds.boundedTo(owner.window().size())
        frame_extra = self._dialog.frameGeometry().size() - self._dialog.size()
        available = bounds - frame_extra
        self._dialog.resize(self._dialog.size().boundedTo(available))

    def _schedule(self):
        if not self._pending and not self._updating:
            self._pending = True
            QTimer.singleShot(0, self, self.update)

    def update(self):
        self._pending = False
        self._updating = True
        try:
            root = self._dialog.layout()
            if root is not None and isinstance(self._dialog, QDialog):
                m = metrics()
                margins = root.contentsMargins()
                if (margins.left(), margins.top(), margins.right(), margins.bottom()) != (m.space_16,) * 4:
                    root.setContentsMargins(m.space_16, m.space_16, m.space_16, m.space_16)
                if root.spacing() != m.space_12:
                    root.setSpacing(m.space_12)
            if self._on_reflow is not None:
                self._on_reflow()
            for row in self._rows:
                visible = [row.itemAt(index) for index in range(row.count())
                           if not row.itemAt(index).isEmpty()]
                required = sum(item.sizeHint().width() for item in visible)
                required += max(0, len(visible) - 1) * max(0, row.spacing())
                available = row.contentsRect().width()
                available = min(available, self._dialog.contentsRect().width() - 2 * metrics().space_16)
                if available <= 0:
                    available = self._dialog.contentsRect().width() - 2 * metrics().space_16
                direction = (QBoxLayout.Direction.TopToBottom if required > available
                             else QBoxLayout.Direction.LeftToRight)
                if row.direction() != direction:
                    row.setDirection(direction)
            for table in self._tables:
                button = table.findChild(QPushButton)
                height = max(table.fontMetrics().height() + 2 * metrics().space_8,
                             button.sizeHint().height() + metrics().space_8 if button else 0)
                if table.verticalHeader().defaultSectionSize() != height:
                    table.verticalHeader().setDefaultSectionSize(height)
        finally:
            self._updating = False
