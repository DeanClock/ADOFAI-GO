"""应用外壳：侧边栏、切页动画、底部状态行。

这些控件只负责观感与交互，不承载业务逻辑；主题色统一从
``theme.palette(active_theme())`` 读取，换肤时由 MainWindow 统一分发刷新。
"""

from __future__ import annotations

import re
from collections import deque
from typing import Iterable

from PySide6.QtCore import (
    QEasingCurve,
    QPoint,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractButton,
    QButtonGroup,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..config import log_dir
from ..resources import icon_path
from .icons import line_icon
from .interactions import animations_enabled
from .motion import PAGE_MS
from .theme import active_theme, metrics, palette, role_font, theme_bus, tokens


def _navigation_palette() -> dict[str, str]:
    """导航选择与焦点沿用星轨紫，主要操作仍保留全局暖色。"""
    t = tokens()
    return dict(palette(active_theme()), accent=t.selection,
                accent_strong=t.selection, accent_soft=t.selection_soft)


def _qcolor(value: str) -> QColor:
    """palette 里有 QSS 的 ``rgba(...)`` 写法，QColor 不认，需要手动解析。"""
    color = QColor(value)
    if color.isValid():
        return color
    match = re.match(r"rgba?\(([^)]+)\)", str(value))
    if not match:
        return color
    parts = [part.strip() for part in match.group(1).split(",")]
    if len(parts) < 3:
        return color
    try:
        red, green, blue = (int(float(part)) for part in parts[:3])
        alpha = float(parts[3]) if len(parts) > 3 else 1.0
    except ValueError:
        return color
    return QColor(red, green, blue, max(0, min(255, int(round(alpha * 255)))))


_NAV_TOOLTIPS = {
    "home": "Ctrl+0",
    "workspace": "Ctrl+1",
    "preview": "Ctrl+2",
    "history": "Ctrl+3",
    "library": "Ctrl+4",
    "umm": "Ctrl+5",
    "settings": "Ctrl+6",
}


class NavItem(QAbstractButton):
    """自绘导航项：线性图标 + 名称 + 弱化行号。"""

    ICON_SIZE = 18

    def __init__(
        self,
        key: str,
        number: str,
        label: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.key = key
        self.number = number
        self.label = label
        self._compact = False
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumHeight(metrics().nav_item_height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setToolTip(_NAV_TOOLTIPS.get(key, ""))
        self.setAccessibleName(f"{number} {label}")

    def text(self) -> str:  # type: ignore[override]
        """保留 ``"00   首页"`` 形式（既有测试与快捷键提示依赖）。"""
        return f"{self.number}   {self.label}"

    def sizeHint(self) -> QSize:  # type: ignore[override]
        return QSize(36 if self._compact else 188, metrics().nav_item_height)

    def set_compact(self, compact: bool) -> None:
        self._compact = bool(compact)
        shortcut = _NAV_TOOLTIPS.get(self.key, "")
        self.setToolTip(f"{self.label} ({shortcut})" if compact else shortcut)
        self.updateGeometry()
        self.update()

    def enterEvent(self, event) -> None:  # type: ignore[override]
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        super().leaveEvent(event)
        self.update()

    def _siblings(self) -> list["NavItem"]:
        parent = self.parentWidget()
        if parent is None:
            return [self]
        layout = parent.layout()
        if layout is None:
            return [self]
        items = [button for i in range(layout.count())
                 if isinstance(button := layout.itemAt(i).widget(), NavItem)
                 and not button.isHidden() and button.isEnabled()]
        return items or [self]

    def keyPressEvent(self, event) -> None:  # type: ignore[override]
        if event.key() in (Qt.Key.Key_Enter, Qt.Key.Key_Return):
            self.click()
            event.accept()
            return
        if event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            siblings = self._siblings()
            if self in siblings:
                step = -1 if event.key() == Qt.Key.Key_Up else 1
                index = (siblings.index(self) + step) % len(siblings)
                siblings[index].setFocus(Qt.FocusReason.TabFocusReason)
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event) -> None:  # type: ignore[override]
        colors = _navigation_palette()
        rect = self.rect()
        checked = self.isChecked()
        hovered = self.underMouse()
        pressed = self.isDown()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)

        if checked:
            painter.setBrush(_qcolor(colors["accent_soft"]))
        elif pressed:
            painter.setBrush(_qcolor(colors["accent_soft"]))
        elif hovered:
            painter.setBrush(QColor(colors["card_hover"]))
        else:
            painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRectF(rect).adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)

        if checked:
            bar = QRectF(1.5, 8.0, 3.0, max(0.0, rect.height() - 16.0))
            painter.setBrush(QColor(colors["accent"]))
            painter.drawRoundedRect(bar, 1.5, 1.5)

        icon_color = (
            colors["accent"]
            if checked
            else (colors["text"] if hovered else colors["muted"])
        )
        icon = line_icon(
            self.key,
            icon_color,
            size=self.ICON_SIZE,
            dpr=self.devicePixelRatioF(),
        )
        icon_y = (rect.height() - self.ICON_SIZE) // 2
        painter.drawPixmap((rect.width() - self.ICON_SIZE) // 2 if self._compact else 14, icon_y, icon)

        text_color = (
            colors["accent"]
            if checked
            else (colors["text"] if hovered else colors["muted"])
        )
        font = role_font("body", checked)
        painter.setFont(font)
        painter.setPen(QColor(text_color))
        number_space = QFontMetrics(role_font("caption")).horizontalAdvance(self.number) + 24
        text_rect = rect.adjusted(40, 0, -number_space, 0)
        if not self._compact:
            painter.drawText(
                text_rect,
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                painter.fontMetrics().elidedText(self.label, Qt.TextElideMode.ElideRight, max(0, text_rect.width())),
            )

        number_font = role_font("caption")
        painter.setFont(number_font)
        painter.setPen(
            QColor(colors["accent"] if checked else colors["muted"])
        )
        if not self._compact:
            painter.drawText(
                rect.adjusted(0, 0, -12, 0),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                self.number,
            )

        if self.hasFocus():
            pen = QPen(QColor(colors["accent"]), 1.0)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(pen)
            painter.drawRoundedRect(QRectF(rect).adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)
        painter.end()


class SideBar(QWidget):
    """216px 导航，可收为 64px 图标栏；紧凑布局保留全部导航与名称。"""

    navigate = Signal(str)
    compact_changed = Signal(bool)

    def __init__(
        self,
        items: Iterable[tuple[str, str]],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("SideBar")
        self._compact = False
        self.setFixedWidth(metrics().sidebar_width)

        layout = QVBoxLayout(self)
        self._layout = layout
        layout.setContentsMargins(14, 18, 14, 16)
        layout.setSpacing(6)

        logo_row = QHBoxLayout()
        logo_row.setSpacing(10)
        logo = QLabel()
        logo.setObjectName("LogoBadge")
        logo.setFixedSize(32, 32)
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._logo_badge = logo
        self._logo_source = QPixmap(str(icon_path("app-logo.png")))
        if not self._logo_source.isNull():
            logo.setPixmap(
                self._logo_source.scaled(
                    30,
                    30,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        self._brand_text = QWidget()
        name_box = QVBoxLayout(self._brand_text)
        name_box.setContentsMargins(0, 0, 0, 0)
        name_box.setSpacing(0)
        name = QLabel("ADOFAI GO")
        name.setObjectName("AppName")
        version = QLabel(f"v{__version__}")
        version.setObjectName("AppVersion")
        name_box.addWidget(name)
        version_row = QHBoxLayout()
        version_row.setContentsMargins(0, 0, 0, 0)
        version_row.setSpacing(6)
        self._version_row = version_row
        version_row.addWidget(version)
        self._brand_name = name
        self._brand_version = version
        name_box.addLayout(version_row)
        logo_row.addWidget(logo)
        logo_row.addWidget(self._brand_text, 1)
        layout.addLayout(logo_row)
        self.toggle_button = QPushButton("‹")
        self.toggle_button.setObjectName("SidebarToggle")
        self.toggle_button.setFixedSize(24, 24)
        self.toggle_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggle_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.toggle_button.setAccessibleName("收起导航")
        self.toggle_button.setAccessibleDescription("切换侧边栏导航宽度")
        self.toggle_button.setToolTip("收起导航")
        version_row.addWidget(self.toggle_button)
        self.toggle_button.clicked.connect(lambda: self.set_compact(not self._compact))
        self._refresh_toggle_theme()

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        nav_host = QWidget()
        nav_layout = self._nav_layout = QVBoxLayout(nav_host)
        nav_layout.setContentsMargins(0, 0, 0, 0)
        nav_layout.setSpacing(6)
        scroll.setWidget(nav_host)
        layout.addWidget(scroll, 1)

        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons: dict[str, NavItem] = {}
        for index, (key, label) in enumerate(items):
            number = "00" if key == "home" else f"{index:02d}"
            item = NavItem(key, number, label, nav_host)
            item.clicked.connect(lambda _=False, k=key: self.navigate.emit(k))
            self.group.addButton(item)
            self.buttons[key] = item
            nav_layout.addWidget(item)
        first_nav_item = self.buttons.get("home")
        if first_nav_item is not None:
            QWidget.setTabOrder(self.toggle_button, first_nav_item)
        nav_layout.addStretch(1)

        hint = QLabel("本地运行 · 无遥测")
        hint.setObjectName("Faint")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self._hint = hint

    def set_order(self, order):
        """移动已有按钮，保留选中状态以及与 Ctrl+数字对应的编号。"""
        previous = self.toggle_button
        for index, key in enumerate(order):
            button = self.buttons[key]
            self._nav_layout.removeWidget(button)
            self._nav_layout.insertWidget(index, button)
            QWidget.setTabOrder(previous, button)
            previous = button

    def paintEvent(self, event):
        super().paintEvent(event)
        from .stellar_sky import paint_horizon

        paint_horizon(self)

    def is_compact(self) -> bool:
        return self._compact

    def set_compact(self, compact: bool) -> None:
        compact = bool(compact)
        if compact == self._compact:
            return
        self._compact = compact
        self.setFixedWidth(metrics().sidebar_compact_width if compact else metrics().sidebar_width)
        self._layout.setContentsMargins(8 if compact else 14, 18, 8 if compact else 14, 16)
        logo_size = 24 if compact else 32
        self._logo_badge.setFixedSize(logo_size, logo_size)
        if not self._logo_source.isNull():
            icon_size = 22 if compact else 30
            self._logo_badge.setPixmap(
                self._logo_source.scaled(
                    icon_size,
                    icon_size,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        self._brand_name.setVisible(not compact)
        self._brand_version.setVisible(not compact)
        logo_layout = self._layout.itemAt(0).layout()
        if logo_layout is not None:
            logo_layout.setSpacing(0 if compact else 10)
        self._hint.setVisible(not compact)
        self.toggle_button.setText("›" if compact else "‹")
        title = "展开导航" if compact else "收起导航"
        self.toggle_button.setToolTip(title)
        self.toggle_button.setAccessibleName(title)
        for button in self.buttons.values():
            button.set_compact(compact)
        self.compact_changed.emit(compact)

    def set_current(self, key: str) -> None:
        button = self.buttons.get(key)
        if button is not None and not button.isChecked():
            button.setChecked(True)

    def refresh_theme(self) -> None:
        self._refresh_toggle_theme()
        for button in self.buttons.values():
            button.setMinimumHeight(metrics().nav_item_height)
            button.updateGeometry()
            button.update()
        self.update()

    def _refresh_toggle_theme(self) -> None:
        colors = _navigation_palette()
        radius = metrics().radius_control
        self.toggle_button.setStyleSheet(
            "QPushButton#SidebarToggle {"
            f"background: {colors['sidebar']};"
            f"border: 1px solid {colors['border']};"
            f"border-radius: {radius}px;"
            "padding: 0;"
            f"color: {colors['muted']}; font-size: 17px; font-weight: 600;"
            "} QPushButton#SidebarToggle:hover {"
            f"background: {colors['card_hover']};"
            f"border-color: {colors['accent']}; color: {colors['text']};"
            "} QPushButton#SidebarToggle:pressed {"
            f"background: {colors['accent_soft']};"
            f"border-color: {colors['accent_strong']};"
            "} QPushButton#SidebarToggle:focus {"
            f"border: 1px solid {colors['accent']};"
            "}"
        )


class AnimatedStack(QStackedWidget):
    """切页交叉淡出：先同步切页，再用旧页快照覆盖淡出。"""

    DURATION_MS = PAGE_MS

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._overlay: QLabel | None = None
        self._animation: QPropertyAnimation | None = None
        theme_bus().changed.connect(self._appearance_changed)

    def _appearance_changed(self, _theme: str) -> None:
        if not animations_enabled():
            self._finish_overlay()

    def setCurrentIndex(self, index: int) -> None:  # type: ignore[override]
        if (
            index == self.currentIndex()
            or not animations_enabled()
            or not self.isVisible()
        ):
            self._finish_overlay()
            super().setCurrentIndex(index)
            return

        previous = self.currentWidget()
        snapshot: QPixmap | None = None
        if previous is not None and previous.isVisible() and previous.width() > 0:
            snapshot = previous.grab()

        self._finish_overlay()
        super().setCurrentIndex(index)
        if snapshot is None or snapshot.isNull():
            return

        overlay = QLabel(self)
        overlay.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        overlay.setPixmap(snapshot)
        overlay.setGeometry(self.rect())
        effective = QGraphicsOpacityEffect(overlay)
        overlay.setGraphicsEffect(effective)
        effective.setOpacity(1.0)
        overlay.show()
        overlay.raise_()

        animation = QPropertyAnimation(effective, b"opacity", overlay)
        animation.setDuration(self.DURATION_MS)
        animation.setStartValue(1.0)
        animation.setEndValue(0.0)
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        animation.finished.connect(lambda: self._end_overlay(overlay))
        self._overlay = overlay
        self._animation = animation
        animation.start()

    def _end_overlay(self, overlay: QLabel) -> None:
        if self._overlay is overlay:
            self._overlay = None
            self._animation = None
        overlay.deleteLater()

    def _finish_overlay(self) -> None:
        animation = self._animation
        self._animation = None
        if animation is not None:
            animation.stop()
            animation.deleteLater()
        overlay = self._overlay
        self._overlay = None
        if overlay is not None:
            overlay.hide()
            overlay.deleteLater()

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        self._finish_overlay()

    def hideEvent(self, event) -> None:
        self._finish_overlay()
        super().hideEvent(event)


class StatusSpinner(QWidget):
    """16px 小转盘；只有 busy 时 QTimer 才运行。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(16, 16)
        self._angle = 0
        self._busy = False
        self._timer = QTimer(self)
        self._timer.setInterval(50)
        self._timer.timeout.connect(self._tick)
        theme_bus().changed.connect(self._appearance_changed)
        self.hide()

    def _appearance_changed(self, _theme: str) -> None:
        self.set_busy(self._busy)

    def is_spinning(self) -> bool:
        return self._timer.isActive()

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        if busy:
            self.show()
            if animations_enabled() and not self._timer.isActive():
                self._timer.start()
            elif not animations_enabled():
                self._timer.stop()
        else:
            self._timer.stop()
            self.hide()

    def _tick(self) -> None:
        self._angle = (self._angle + 30) % 360
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        colors = palette(active_theme())
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pen = QPen(QColor(colors["accent"]), 2.0)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        rect = QRectF(2.0, 2.0, 12.0, 12.0)
        for offset in (0, 120, 240):
            painter.drawArc(rect, int((self._angle + offset) * 16), 70 * 16)
        painter.end()


class StatusLine(QFrame):
    """底部状态行 + 运行日志面板（替代默认 QStatusBar）。"""

    MAX_LOG_LINES = 200

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("StatusLine")
        self.setMinimumHeight(34)
        self._recent: deque[str] = deque(maxlen=self.MAX_LOG_LINES)
        self._panel: QFrame | None = None
        self._view: QPlainTextEdit | None = None
        self._base_text = "就绪"

        layout = QHBoxLayout(self)
        self._layout = layout
        layout.setContentsMargins(12, 4, 12, 4)
        layout.setSpacing(8)
        self.spinner = StatusSpinner(self)
        self.text_label = QLabel("就绪")
        self.text_label.setObjectName("StatusText")
        self.meta_label = QLabel(f"ADOFAI GO v{__version__}")
        self.meta_label.setObjectName("StatusMeta")
        self.log_button = QPushButton("运行日志▸")
        self.log_button.setObjectName("GhostButton")
        self.log_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.log_button.clicked.connect(self.toggle_log)
        self._compact = False
        layout.addWidget(self.spinner)
        layout.addWidget(self.text_label, 1)
        layout.addWidget(self.meta_label)
        layout.addWidget(self.log_button)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._clear_message)

    def set_compact(self, compact: bool) -> None:
        """工作台显示时收紧状态行；其它页面保持标准尺寸。"""
        compact = bool(compact)
        if compact == self._compact:
            return
        self._compact = compact
        if compact:
            self._layout.setContentsMargins(12, 0, 12, 0)
            self._layout.setAlignment(self.text_label, Qt.AlignmentFlag.AlignTop)
            self.log_button.setStyleSheet("padding: 0px 8px; min-height: 20px;")
            self.log_button.setFixedHeight(20)
            self._update_compact_height()
        else:
            self.setMinimumHeight(34)
            self._layout.setContentsMargins(12, 4, 12, 4)
            self._layout.setAlignment(self.text_label, Qt.AlignmentFlag.AlignVCenter)
            self.log_button.setStyleSheet("")
            self.log_button.setMinimumHeight(0)
            self.log_button.setMaximumHeight(16777215)
        self.updateGeometry()
        if self._panel is not None and self._panel.isVisible():
            QTimer.singleShot(0, self.position_panel)

    def _update_compact_height(self) -> None:
        log_height = max(20, self.log_button.fontMetrics().height() + 2)
        self.log_button.setFixedHeight(log_height)
        content_height = max(
            self.text_label.sizeHint().height(),
            self.meta_label.sizeHint().height(),
            self.spinner.sizeHint().height(),
            log_height,
        )
        # 留出两像素布局余量，同时让大字号状态文字不被裁切。
        self.setMinimumHeight(max(24, content_height + 2))

    # -- 状态文本 ---------------------------------------------------------

    def show_message(self, text: str, timeout: int = 0) -> None:
        value = str(text or "")
        self.text_label.setText(value)
        self.append_log(value)
        if timeout and timeout > 0:
            self._timer.start(int(timeout))
        else:
            self._timer.stop()

    def current_message(self) -> str:
        return self.text_label.text()

    def _clear_message(self) -> None:
        self.text_label.setText(self._base_text)

    def set_busy(self, busy: bool) -> None:
        self.spinner.set_busy(bool(busy))

    def set_meta(self, text: str) -> None:
        self.meta_label.setText(text)

    def refresh_theme(self) -> None:
        self.spinner.update()
        if self._compact:
            self._update_compact_height()
            self.updateGeometry()
        self.update()
        if self._panel is not None:
            self._panel.update()

    # -- 运行日志 ---------------------------------------------------------

    def append_log(self, text: str) -> None:
        value = str(text or "").strip()
        if not value:
            return
        self._recent.append(value)
        if self._view is not None and self._panel is not None and self._panel.isVisible():
            self._view.appendPlainText(value)

    def toggle_log(self) -> None:
        if self._panel is not None and self._panel.isVisible():
            self._panel.hide()
            self.log_button.setText("运行日志▸")
            return
        panel = self._ensure_panel()
        self._fill_log()
        panel.show()
        panel.raise_()
        self.position_panel()
        self.log_button.setText("运行日志▾")

    def position_panel(self) -> None:
        if self._panel is None or not self._panel.isVisible():
            return
        window = self.window()
        if window is None:
            return
        point = self.mapTo(window, QPoint(0, 0))
        x = max(12, window.width() - self._panel.width() - 24)
        y = max(12, point.y() - self._panel.height() - 8)
        self._panel.move(x, y)

    def _ensure_panel(self) -> QFrame:
        if self._panel is not None:
            return self._panel
        panel = QFrame(self.window())
        panel.setObjectName("RunLogPanel")
        panel.resize(560, 280)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(8)
        header = QHBoxLayout()
        title = QLabel("运行日志")
        title.setObjectName("CardTitle")
        close = QPushButton("关闭")
        close.setObjectName("GhostButton")
        close.clicked.connect(self.toggle_log)
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(close)
        layout.addLayout(header)
        view = QPlainTextEdit()
        view.setObjectName("RunLogView")
        view.setReadOnly(True)
        view.setMaximumBlockCount(self.MAX_LOG_LINES)
        view.setPlaceholderText("还没有日志。任务运行时这里会持续输出。")
        layout.addWidget(view, 1)
        self._panel = panel
        self._view = view
        return panel

    def _fill_log(self) -> None:
        if self._view is None:
            return
        lines: list[str] = []
        try:
            path = log_dir() / "app.log"
            if path.is_file():
                with path.open("r", encoding="utf-8", errors="replace") as handle:
                    lines = handle.readlines()[-self.MAX_LOG_LINES :]
        except OSError:
            lines = []
        combined = [line.rstrip("\n") for line in lines] + list(self._recent)
        self._view.setPlainText("\n".join(combined[-self.MAX_LOG_LINES :]))
        self._view.verticalScrollBar().setValue(
            self._view.verticalScrollBar().maximum()
        )


