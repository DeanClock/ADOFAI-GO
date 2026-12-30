from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Iterable

MAX_SPEED_BPMS = 64
_SAME_VALUE_REL_TOL = 1e-12


@dataclass(frozen=True)
class SpeedAnalysis:
    speed_bpms: tuple[float, ...] = ()
    speed_min: float = 1.0
    speed_max: float = 1.0
    chart_duration_ms: float | None = None
    hits_per_second: float | None = None


def _positive_finite(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    return number


def _safe_multiply(left: float, right: float) -> float | None:
    product = left * right
    if not math.isfinite(product) or product <= 0:
        return None
    return product


def _same_value(left: float, right: float) -> bool:
    return math.isclose(left, right, rel_tol=_SAME_VALUE_REL_TOL, abs_tol=0.0)


def _event_kind(action: dict[str, Any]) -> str:
    return str(action.get("eventType") or action.get("type") or "")


def _event_floor(action: dict[str, Any]) -> int | None:
    try:
        return int(action.get("floor") or 0)
    except (TypeError, ValueError, OverflowError):
        return None


def _resolve_effective_bpm(
    action: dict[str, Any], base_bpm: float, current_bpm: float
) -> float | None:
    speed_type = action.get("speedType")
    if speed_type == "Bpm":
        return _positive_finite(action.get("beatsPerMinute"))
    if speed_type == "Multiplier":
        multiplier = _positive_finite(action.get("bpmMultiplier"))
        if multiplier is None:
            return None
        return _safe_multiply(current_bpm, multiplier)
    if speed_type not in (None, ""):
        return None

    has_bpm = "beatsPerMinute" in action
    has_multiplier = "bpmMultiplier" in action
    if has_bpm and has_multiplier:
        return None
    if has_bpm:
        return _positive_finite(action.get("beatsPerMinute"))
    if has_multiplier:
        multiplier = _positive_finite(action.get("bpmMultiplier"))
        if multiplier is None:
            return None
        return _safe_multiply(current_bpm, multiplier)

    legacy_multiplier = _positive_finite(action.get("speed"))
    if legacy_multiplier is None:
        return None
    return _safe_multiply(base_bpm, legacy_multiplier)


def _duration_rate(base_bpm: float, speed_factor: float) -> float | None:
    return _safe_multiply(base_bpm, max(speed_factor, 0.01))


def _collect_events(
    actions: Iterable[Any], tile_count: int
) -> list[tuple[int, dict[str, Any]]]:
    events: list[tuple[int, dict[str, Any]]] = []
    for action in actions:
        if not isinstance(action, dict) or _event_kind(action) != "SetSpeed":
            continue
        floor = _event_floor(action)
        if floor is None or floor < 0 or floor >= tile_count:
            continue
        events.append((floor, action))
    events.sort(key=lambda item: item[0])
    return events


def analyze_speed_events(
    actions: Any,
    base_bpm: Any,
    tile_count: Any,
) -> SpeedAnalysis:
    """按格序汇总 SetSpeed 事件，同时给出有效 BPM 列表与时长口径。"""
    base = _positive_finite(base_bpm)
    try:
        tiles = int(tile_count or 0)
    except (TypeError, ValueError, OverflowError):
        tiles = 0
    if base is None or tiles <= 0:
        return SpeedAnalysis()

    events: list[tuple[int, dict[str, Any]]] = []
    if isinstance(actions, (list, tuple)):
        events = _collect_events(actions, tiles)

    speed_bpms: list[float] = []
    speed_min = 1.0
    speed_max = 1.0
    current_bpm = base
    rate = base
    total_seconds = 0.0
    cursor = 0

    for floor, action in events:
        if floor > cursor:
            total_seconds += (floor - cursor) * (60.0 / rate)
            cursor = floor
        effective_bpm = _resolve_effective_bpm(action, base, current_bpm)
        if effective_bpm is None:
            continue
        factor = effective_bpm / base
        if not math.isfinite(factor) or factor <= 0:
            continue
        next_rate = _duration_rate(base, factor)
        if next_rate is None:
            continue
        current_bpm = effective_bpm
        rate = next_rate
        speed_min = min(speed_min, factor)
        speed_max = max(speed_max, factor)
        if _same_value(effective_bpm, base) or len(speed_bpms) >= MAX_SPEED_BPMS:
            continue
        if not any(_same_value(effective_bpm, seen) for seen in speed_bpms):
            speed_bpms.append(float(effective_bpm))

    if cursor < tiles:
        total_seconds += (tiles - cursor) * (60.0 / rate)

    duration_ms = _positive_finite(total_seconds * 1000.0)
    hits_per_second = _positive_finite(tiles / total_seconds) if duration_ms else None
    return SpeedAnalysis(
        speed_bpms=tuple(speed_bpms),
        speed_min=speed_min,
        speed_max=speed_max,
        chart_duration_ms=duration_ms,
        hits_per_second=hits_per_second,
    )
