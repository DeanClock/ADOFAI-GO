from __future__ import annotations

import math
from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass
from typing import Any, Iterable

from .ard_parser import (
    ARDProfile,
    AUTOPLAY_TILES_EVENT,
    LEGACY_MIDSPIN_CHAR,
    MIDSPIN_ANGLE,
    _angle_value,
    _event_active,
    _event_enabled,
    _event_floor as _parser_event_floor,
    profile_from_chart_data,
)
from .chart_speed import (
    _collect_events,
    _duration_rate,
    _event_floor as _speed_event_floor,
    _event_kind,
    _positive_finite,
    _resolve_effective_bpm,
    _same_value,
)

MAX_SEGMENTS = 120
REGULAR_SEGMENT_FLOORS = 16

LOCAL_LOAD_BANDS: tuple[tuple[float, str], ...] = (
    (2.5, "很低"),
    (4.0, "较低"),
    (6.0, "中等"),
    (8.0, "较高"),
    (12.0, "高"),
    (math.inf, "极高"),
)


@dataclass(frozen=True)
class ChartSegment:
    """一段连续地板及其按键负荷估计。

    ``start_floor`` 与 ``end_floor`` 是 ``angleData`` / ``pathData`` 的 0 基
    地板索引，两端都包含。``hits`` 是可打格数，已扣除中旋格与生效的自动砖，
    同一格同时属于两者时只扣除一次。``density`` 是该段可打格数除以估算时长。
    """

    start_floor: int
    end_floor: int
    bpm_min: float | None
    bpm_max: float | None
    density: float | None
    hits: int
    midspins: int
    speed_changes: int
    events: tuple[tuple[str, int], ...]


def _segment_bounds(tile_count: int) -> list[tuple[int, int]]:
    if tile_count <= REGULAR_SEGMENT_FLOORS * MAX_SEGMENTS:
        return [
            (start, min(start + REGULAR_SEGMENT_FLOORS, tile_count) - 1)
            for start in range(0, tile_count, REGULAR_SEGMENT_FLOORS)
        ]

    base_size, extra = divmod(tile_count, MAX_SEGMENTS)
    bounds: list[tuple[int, int]] = []
    start = 0
    for index in range(MAX_SEGMENTS):
        size = base_size + (1 if index < extra else 0)
        bounds.append((start, start + size - 1))
        start += size
    return bounds


def _midspin_flags(data: dict[str, Any], tile_count: int) -> bytearray:
    flags = bytearray(tile_count)
    angles = data.get("angleData")
    if isinstance(angles, list) and angles:
        for index, item in enumerate(angles[:tile_count]):
            try:
                value = _angle_value(item)
            except (TypeError, ValueError, OverflowError):
                value = None
            if value is not None and value == MIDSPIN_ANGLE:
                flags[index] = 1
        return flags

    path_data = data.get("pathData")
    if isinstance(path_data, str):
        for index, char in enumerate(path_data.strip()[:tile_count]):
            if char == LEGACY_MIDSPIN_CHAR:
                flags[index] = 1
    return flags


def _auto_tile_flags(actions: list[Any] | tuple[Any, ...] | None, tile_count: int) -> bytearray:
    flags = bytearray(tile_count)
    if actions is None:
        return flags

    events: list[tuple[int, bool]] = []
    for action in actions:
        if not isinstance(action, dict):
            continue
        if _event_kind(action) != AUTOPLAY_TILES_EVENT or not _event_active(action):
            continue
        floor = _parser_event_floor(action)
        if floor is None:
            continue
        events.append((floor, _event_enabled(action)))
    events.sort(key=lambda item: item[0])

    def mark(start: int, stop: int) -> None:
        left = max(start, 0)
        right = min(stop, tile_count)
        if right > left:
            flags[left:right] = b"\x01" * (right - left)

    open_at: int | None = None
    for floor, enabled in events:
        if enabled:
            if open_at is None:
                open_at = floor
        elif open_at is not None:
            mark(open_at, floor)
            open_at = None
    if open_at is not None:
        mark(open_at, tile_count)
    return flags


def _safe_tile_count(profile: ARDProfile) -> int:
    value = getattr(profile, "tile_count", 0)
    if isinstance(value, bool):
        return 0
    try:
        tile_count = int(value or 0)
    except (TypeError, ValueError, OverflowError):
        return 0
    return max(tile_count, 0)


def analyze_segments(
    data: dict[str, Any],
    *,
    profile: ARDProfile | None = None,
) -> tuple[ChartSegment, ...]:
    """把内存中的 ADOFAI 谱面 JSON 切成最多 120 个连续地板分段。

    常规谱面每 16 格一段，末段可以不足 16 格。超过 1920 格时，把全部地板
    均衡分给 120 段，使大图仍保有相近的局部分辨率且分段数不继续增长。
    没有可靠地板数据时返回空元组。缺少有效基础 BPM 时仍返回物量与事件，
    ``bpm_min``、``bpm_max`` 与 ``density`` 为 ``None``。

    速度语义复用 ``chart_speed``：按地板顺序处理指定 BPM、倍率链与旧版
    ``speed``，无效或溢出事件不改变速度状态。``bpm_min`` / ``bpm_max`` 是
    该段内实际应用的以及段内有效变速事件解析出的有效 BPM。``speed_changes``
    只统计使有效 BPM 真正发生变化的事件，同一地板按输入顺序依次处理。

    中旋按 ``angleData`` 的 999 或旧版 ``pathData`` 的 ``!`` 识别。
    ``AutoPlayTiles`` 沿用 ``ard_parser`` 的生效与开关规则，其半开区间
    ``[S, E)`` 落在实际存在的 0 基格上，只开不关时裁剪到最后一格。
    ``events`` 汇总各段内带有效地板索引的原始事件，名称取 ``eventType``
    或 ``type``，缺省为 ``Unspecified``，按次数降序、名称升序排列。

    ``density`` 是简化的可打每秒估计，不是官方难度或 TUF 等级。它不模拟
    轨道角度、方向反转、同时按键与手部分配、停顿、条件事件、游戏判定窗口
    或玩家技巧，只适合在相同口径下比较谱面内部的相对按键负荷。

    ``profile`` 可传入已经由 ``ard_parser`` 解析好的 ``ARDProfile``。此时直接
    使用其中的地板数与基础 BPM，不再调用 ``profile_from_chart_data``，避免
    重复解析。``data`` 仍需提供逐格角度与动作，供分段物量和事件统计使用。
    """
    if not isinstance(data, dict):
        return ()

    if profile is None or not isinstance(profile, ARDProfile):
        try:
            profile = profile_from_chart_data(data)
        except (TypeError, ValueError, OverflowError):
            try:
                profile = profile_from_chart_data({**data, "actions": []})
            except (TypeError, ValueError, OverflowError):
                return ()

    tile_count = _safe_tile_count(profile)
    if tile_count <= 0:
        return ()

    bounds = _segment_bounds(tile_count)
    starts = [start for start, _ in bounds]
    raw_actions = data.get("actions")
    actions = raw_actions if isinstance(raw_actions, (list, tuple)) else None

    midspins = _midspin_flags(data, tile_count)
    auto_tiles = _auto_tile_flags(actions, tile_count)

    event_counts: list[Counter[str]] = [Counter() for _ in bounds]
    if actions is not None:
        for action in actions:
            if not isinstance(action, dict):
                continue
            floor = _speed_event_floor(action)
            if floor is None or floor < 0 or floor >= tile_count:
                continue
            segment_index = bisect_right(starts, floor) - 1
            kind = _event_kind(action) or "Unspecified"
            event_counts[segment_index][kind] += 1

    base_bpm = _positive_finite(profile.bpm)
    speed_events = (
        _collect_events(actions, tile_count)
        if base_bpm is not None and actions is not None
        else []
    )
    current_bpm = base_bpm
    rate = base_bpm
    event_index = 0
    result: list[ChartSegment] = []

    for segment_index, (start, end) in enumerate(bounds):
        hits = 0
        midspin_count = 0
        for floor in range(start, end + 1):
            is_midspin = bool(midspins[floor])
            if is_midspin:
                midspin_count += 1
            if not is_midspin and not auto_tiles[floor]:
                hits += 1

        bpm_min: float | None = None
        bpm_max: float | None = None
        speed_changes = 0
        duration_seconds = 0.0

        if base_bpm is not None and current_bpm is not None and rate is not None:
            for floor in range(start, end + 1):
                while event_index < len(speed_events) and speed_events[event_index][0] == floor:
                    action = speed_events[event_index][1]
                    event_index += 1
                    effective_bpm = _resolve_effective_bpm(action, base_bpm, current_bpm)
                    if effective_bpm is None:
                        continue
                    factor = effective_bpm / base_bpm
                    if not math.isfinite(factor) or factor <= 0:
                        continue
                    next_rate = _duration_rate(base_bpm, factor)
                    if next_rate is None:
                        continue
                    if not _same_value(effective_bpm, current_bpm):
                        speed_changes += 1
                    current_bpm = effective_bpm
                    rate = next_rate
                    bpm_min = effective_bpm if bpm_min is None else min(bpm_min, effective_bpm)
                    bpm_max = effective_bpm if bpm_max is None else max(bpm_max, effective_bpm)

                bpm_min = current_bpm if bpm_min is None else min(bpm_min, current_bpm)
                bpm_max = current_bpm if bpm_max is None else max(bpm_max, current_bpm)
                duration_seconds += 60.0 / rate

        density: float | None = None
        if base_bpm is not None and math.isfinite(duration_seconds) and duration_seconds > 0:
            value = hits / duration_seconds
            if math.isfinite(value):
                density = float(value)

        events = tuple(
            sorted(event_counts[segment_index].items(), key=lambda item: (-item[1], item[0]))
        )
        result.append(
            ChartSegment(
                start_floor=start,
                end_floor=end,
                bpm_min=bpm_min,
                bpm_max=bpm_max,
                density=density,
                hits=hits,
                midspins=midspin_count,
                speed_changes=speed_changes,
                events=events,
            )
        )
    return tuple(result)


def local_difficulty(segments: Iterable[ChartSegment] | None) -> str:
    """仅按有效分段密度的峰值给出本地按键负荷分级。

    这不是官方难度等级，也不读取或推测 TUF 等级。空输入或没有有限、非负的
    有效密度时返回“无法评估”。分级阈值见 ``LOCAL_LOAD_BANDS``，返回文本
    同时给出采用的峰值，便于解释结果。
    """
    peak: float | None = None
    if segments is not None:
        for segment in segments:
            density = getattr(segment, "density", None)
            if density is None or isinstance(density, bool):
                continue
            try:
                value = float(density)
            except (TypeError, ValueError, OverflowError):
                continue
            if not math.isfinite(value) or value < 0:
                continue
            if value == 0.0:
                value = 0.0
            if peak is None or value > peak:
                peak = value

    if peak is None:
        return "本地按键负荷：无法评估"

    label = LOCAL_LOAD_BANDS[-1][1]
    for upper, name in LOCAL_LOAD_BANDS:
        if peak < upper:
            label = name
            break
    return f"本地按键负荷：{label}（峰值 {peak:.2f} 次/秒）"
