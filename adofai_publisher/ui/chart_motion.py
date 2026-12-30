"""谱面卡片的悬停、按压与选中过渡。

只监听已绑定的列表视图，不拦截任何输入事件。每个视图共用一个按需启动的
定时器，全部过渡结束后立即停表；关闭动效时直接落到目标状态。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from PySide6.QtCore import (
    QElapsedTimer,
    QEvent,
    QModelIndex,
    QObject,
    QPoint,
    QTimer,
    Qt,
)
from PySide6.QtWidgets import QAbstractItemView

from .interactions import animations_enabled
from .motion import HOVER_MS, PRESS_MS, SELECT_MS

_PROPERTIES = ("hover", "press", "select")
_DURATIONS = {"hover": HOVER_MS, "press": PRESS_MS, "select": SELECT_MS}


def _ease_out_cubic(progress: float) -> float:
    value = min(1.0, max(0.0, progress))
    return 1.0 - (1.0 - value) ** 3


@dataclass(frozen=True, slots=True)
class CardVisual:
    hover: float = 0.0
    press: float = 0.0
    select: float = 0.0

    @property
    def selected(self) -> float:
        return self.select


@dataclass(slots=True)
class _Tween:
    start: float
    end: float
    started: int
    duration: int


@dataclass(slots=True)
class _CardState:
    hover: float = 0.0
    press: float = 0.0
    select: float = 0.0
    tweens: dict[str, _Tween] = field(default_factory=dict)

    def value(self, name: str) -> float:
        return float(getattr(self, name))

    def set_value(self, name: str, value: float) -> None:
        setattr(self, name, float(value))


class CardMotion(QObject):
    """为单个列表视图维护卡片过渡进度。"""

    def __init__(self, view: QAbstractItemView) -> None:
        super().__init__(view)
        self._view = view
        self._viewport = view.viewport()
        self._states: dict[int, _CardState] = {}
        self._hovered: int | None = None
        self._pressed: int | None = None
        self._press_inside = False
        self._mouse_down = False
        self._clock = QElapsedTimer()
        self._clock.start()
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._advance)

        self._viewport.setMouseTracking(True)
        self._viewport.installEventFilter(self)
        view.installEventFilter(self)
        model = view.model()
        if model is not None:
            model.modelAboutToBeReset.connect(self._drop_states)
            model.layoutChanged.connect(self._drop_states)
            model.rowsAboutToBeRemoved.connect(self._drop_states)
        selection = view.selectionModel()
        if selection is not None:
            selection.selectionChanged.connect(self._on_selection_changed)
        scrollbar = view.verticalScrollBar()
        if scrollbar is not None:
            scrollbar.valueChanged.connect(self._on_scroll)

    @property
    def timer_active(self) -> bool:
        return self._timer.isActive()

    @property
    def view(self) -> QAbstractItemView:
        return self._view

    def dispose(self) -> None:
        self._timer.stop()
        self._viewport.removeEventFilter(self)
        self._view.removeEventFilter(self)
        self._states.clear()

    def visuals(self, index: QModelIndex) -> CardVisual:
        if not index.isValid():
            return CardVisual()
        if not animations_enabled():
            self._snap_all(repaint=True)
            self._timer.stop()
        row = index.row()
        state = self._states.get(row)
        if state is None:
            targets = self._targets(row)
            return CardVisual(
                hover=targets["hover"],
                press=targets["press"],
                select=targets["select"],
            )
        return CardVisual(
            hover=state.hover,
            press=state.press,
            select=state.select,
        )

    def _now(self) -> int:
        return int(self._clock.elapsed())

    def _targets(self, row: int) -> dict[str, float]:
        model = self._view.model()
        selection = self._view.selectionModel()
        valid = (
            model is not None
            and selection is not None
            and 0 <= row < model.rowCount()
        )
        selected = bool(valid and selection.isSelected(model.index(row, 0)))
        return {
            "hover": 1.0 if row == self._hovered else 0.0,
            "press": 1.0 if row == self._pressed and self._press_inside else 0.0,
            "select": 1.0 if selected else 0.0,
        }

    def _is_transient(self, row: int) -> bool:
        return row == self._hovered or (
            row == self._pressed and self._press_inside
        )

    def _sample(self, state: _CardState, now: int) -> None:
        for name, tween in tuple(state.tweens.items()):
            if tween.duration <= 0:
                progress = 1.0
            else:
                progress = min(1.0, max(0.0, (now - tween.started) / tween.duration))
            eased = _ease_out_cubic(progress)
            state.set_value(name, tween.start + (tween.end - tween.start) * eased)
            if progress >= 1.0:
                state.tweens.pop(name, None)

    def _sync(self, row: int, *, animate: bool = True, selection_changed: bool = False) -> None:
        model = self._view.model()
        if model is None or not 0 <= row < model.rowCount():
            return
        targets = self._targets(row)
        state = self._states.get(row)
        if state is None:
            if not selection_changed and not any(targets.values()):
                return
            # 静止行不常驻状态。指针进入时沿用选中值，仅选区变化才从旧值过渡。
            state = _CardState(select=1.0 - targets["select"] if selection_changed else targets["select"])
            self._states[row] = state
        if not animations_enabled() or not self._view.isVisible():
            self._snap_all(repaint=True)
            return
        if not animate:
            state.tweens.clear()
            for name in _PROPERTIES:
                state.set_value(name, targets[name])
            if not self._is_transient(row):
                self._states.pop(row, None)
            self._paint_row(row)
            self._update_timer()
            return

        now = self._now()
        self._sample(state, now)
        for name in _PROPERTIES:
            target = targets[name]
            tween = state.tweens.get(name)
            if tween is not None and abs(tween.end - target) < 1e-9:
                continue
            current = state.value(name)
            if abs(current - target) < 1e-9:
                state.tweens.pop(name, None)
                state.set_value(name, target)
            else:
                state.tweens[name] = _Tween(
                    current, target, now, _DURATIONS[name]
                )
        if not state.tweens and not self._is_transient(row):
            self._states.pop(row, None)
        self._paint_row(row)
        self._update_timer()

    def _snap_all(self, *, repaint: bool) -> None:
        rows = set(self._states)
        for row in list(self._states):
            targets = self._targets(row)
            state = self._states[row]
            state.tweens.clear()
            for name in _PROPERTIES:
                state.set_value(name, targets[name])
            if not self._is_transient(row):
                self._states.pop(row, None)
        self._timer.stop()
        if repaint:
            for row in rows:
                self._paint_row(row)

    def _advance(self, now_ms: int | None = None) -> None:
        if not animations_enabled() or not self._view.isVisible():
            self._snap_all(repaint=True)
            return
        now = self._now() if now_ms is None else int(now_ms)
        changed: list[int] = []
        for row, state in list(self._states.items()):
            if not state.tweens:
                continue
            self._sample(state, now)
            changed.append(row)
            if not state.tweens and not self._is_transient(row):
                self._states.pop(row, None)
        for row in changed:
            self._paint_row(row)
        self._update_timer()

    def _update_timer(self) -> None:
        running = any(state.tweens for state in self._states.values())
        if running and animations_enabled() and self._view.isVisible():
            if not self._timer.isActive():
                self._timer.start()
        else:
            self._timer.stop()

    def _paint_row(self, row: int) -> None:
        model = self._view.model()
        if model is None or not 0 <= row < model.rowCount():
            return
        rect = self._view.visualRect(model.index(row, 0))
        if rect.isValid():
            self._viewport.update(rect)

    def _row_at(self, pos) -> int | None:
        index = self._view.indexAt(pos)
        return index.row() if index.isValid() else None

    def _set_hover(self, row: int | None) -> None:
        if row == self._hovered:
            return
        previous = self._hovered
        self._hovered = row
        if previous is not None:
            self._sync(previous)
        if row is not None:
            self._sync(row)

    def _visible_bounds(self) -> tuple[int, int] | None:
        model = self._view.model()
        if model is None or model.rowCount() <= 0:
            return None
        viewport = self._viewport.rect()
        x = viewport.center().x()
        top = self._view.indexAt(QPoint(x, viewport.top()))
        bottom = self._view.indexAt(QPoint(x, max(viewport.top(), viewport.bottom() - 1)))
        if top.isValid() and bottom.isValid():
            return min(top.row(), bottom.row()), max(top.row(), bottom.row())
        if top.isValid():
            return top.row(), model.rowCount() - 1
        if bottom.isValid():
            return 0, bottom.row()
        return None

    def _on_selection_changed(self, selected, deselected) -> None:
        rows = set()
        bounds = self._visible_bounds()
        if bounds is not None:
            low, high = bounds
            for selection in (selected, deselected):
                for span in selection:
                    start = max(low, span.top())
                    end = min(high, span.bottom())
                    if start <= end:
                        rows.update(range(start, end + 1))
        for row in sorted(rows):
            self._sync(row, selection_changed=True)

    def _on_scroll(self, _value: int) -> None:
        rows: set[int] = set()
        if self._hovered is not None:
            rows.add(self._hovered)
            self._hovered = None
        if self._pressed is not None:
            rows.add(self._pressed)
        self._pressed = None
        self._press_inside = False
        self._mouse_down = False
        for row in rows:
            self._sync(row, animate=False)

    def _drop_states(self, *_args) -> None:
        self._timer.stop()
        self._states.clear()
        self._hovered = None
        self._pressed = None
        self._press_inside = False
        self._mouse_down = False

    def eventFilter(self, watched, event) -> bool:  # type: ignore[override]
        kind = event.type()
        if kind == QEvent.Type.Hide:
            # Qt 销毁视图时也会发送 Hide，不能再从这里访问模型或请求重绘。
            self._drop_states()
            return False
        if watched is self._viewport:
            if kind == QEvent.Type.MouseMove:
                pos = event.position().toPoint()
                row = self._row_at(pos)
                self._set_hover(row)
                if self._mouse_down:
                    inside = row is not None and row == self._pressed
                    if inside != self._press_inside:
                        self._press_inside = inside
                        if self._pressed is not None:
                            self._sync(self._pressed)
            elif kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                row = self._row_at(event.position().toPoint())
                self._set_hover(row)
                self._pressed = row
                self._press_inside = row is not None
                self._mouse_down = row is not None
                if row is not None:
                    self._sync(row)
            elif kind == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
                previous = self._pressed
                self._pressed = None
                self._press_inside = False
                self._mouse_down = False
                if previous is not None:
                    self._sync(previous)
                self._set_hover(self._row_at(event.position().toPoint()))
            elif kind == QEvent.Type.Leave:
                self._set_hover(None)
                if self._mouse_down and self._press_inside:
                    self._press_inside = False
                    if self._pressed is not None:
                        self._sync(self._pressed)
        elif watched is self._view and kind == QEvent.Type.FocusOut:
            self._drop_states()
        return False
