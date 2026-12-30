import copy
import math
from dataclasses import FrozenInstanceError, fields, is_dataclass

import pytest

from adofai_publisher.ard_parser import ARDProfile, profile_from_chart_data
from adofai_publisher.chart_analyzer import ChartAnalysis, analyze_chart_data
from adofai_publisher.chart_segments import (
    LOCAL_LOAD_BANDS,
    MAX_SEGMENTS,
    REGULAR_SEGMENT_FLOORS,
    ChartSegment,
    analyze_segments,
    local_difficulty,
)


def _chart(
    tiles=32,
    bpm=120,
    actions=None,
    angles=None,
    path_data=None,
):
    data = {"settings": {"bpm": bpm}}
    if path_data is not None:
        data["pathData"] = path_data
    elif angles is not None:
        data["angleData"] = angles
    else:
        data["angleData"] = [0] * tiles
    if actions is not None:
        data["actions"] = actions
    return data


def _segment_with_density(density):
    return ChartSegment(
        start_floor=0,
        end_floor=15,
        bpm_min=120.0,
        bpm_max=120.0,
        density=density,
        hits=16,
        midspins=0,
        speed_changes=0,
        events=(),
    )


def test_standard_120_bpm_has_two_frozen_inclusive_segments():
    segments = analyze_segments(_chart(tiles=32, bpm=120))

    assert isinstance(segments, tuple)
    assert len(segments) == 2
    assert is_dataclass(ChartSegment)
    assert [field.name for field in fields(ChartSegment)] == [
        "start_floor",
        "end_floor",
        "bpm_min",
        "bpm_max",
        "density",
        "hits",
        "midspins",
        "speed_changes",
        "events",
    ]
    for index, segment in enumerate(segments):
        assert isinstance(segment, ChartSegment)
        assert segment.start_floor == index * 16
        assert segment.end_floor == index * 16 + 15
        assert segment.bpm_min == 120.0
        assert segment.bpm_max == 120.0
        assert segment.density == pytest.approx(2.0)
        assert segment.hits == 16
        assert segment.midspins == 0
        assert segment.speed_changes == 0
        assert segment.events == ()

    with pytest.raises(FrozenInstanceError):
        segments[0].hits = 1


@pytest.mark.parametrize(
    ("bpm", "expected_density"),
    [(60, 1.0), (90, 1.5), (120, 2.0), (180, 3.0), (240, 4.0)],
)
def test_known_steady_rhythms_scale_density_linearly(bpm, expected_density):
    (segment,) = analyze_segments(_chart(tiles=16, bpm=bpm))

    assert segment.bpm_min == float(bpm)
    assert segment.bpm_max == float(bpm)
    assert segment.density == pytest.approx(expected_density)
    assert segment.hits == 16


def test_mid_segment_doubling_changes_density_and_carries_into_next_segment():
    actions = [
        {
            "floor": 8,
            "eventType": "SetSpeed",
            "speedType": "Bpm",
            "beatsPerMinute": 240,
        }
    ]
    first, second = analyze_segments(_chart(tiles=32, bpm=120, actions=actions))

    assert first.bpm_min == 120.0
    assert first.bpm_max == 240.0
    assert first.density == pytest.approx(16 / (8 * 0.5 + 8 * 0.25))
    assert first.hits == 16
    assert first.speed_changes == 1
    assert first.events == (("SetSpeed", 1),)

    assert second.bpm_min == second.bpm_max == 240.0
    assert second.density == pytest.approx(4.0)
    assert second.speed_changes == 0
    assert second.events == ()


def test_doubling_at_floor_zero_applies_to_first_tile_only():
    actions = [
        {
            "floor": 0,
            "eventType": "SetSpeed",
            "speedType": "Multiplier",
            "bpmMultiplier": 2,
        }
    ]
    (segment,) = analyze_segments(_chart(tiles=16, bpm=120, actions=actions))

    assert segment.bpm_min == segment.bpm_max == 240.0
    assert segment.density == pytest.approx(4.0)
    assert segment.speed_changes == 1


def test_multiplier_bpm_and_legacy_speed_chain_reuses_existing_semantics():
    actions = [
        {
            "floor": 0,
            "eventType": "SetSpeed",
            "speedType": "Multiplier",
            "bpmMultiplier": 2,
        },
        {
            "floor": 4,
            "eventType": "SetSpeed",
            "speedType": "Bpm",
            "beatsPerMinute": 360,
            "bpmMultiplier": 0.5,
        },
        {"floor": 8, "eventType": "SetSpeed", "speed": 1.5},
        {
            "floor": 12,
            "eventType": "SetSpeed",
            "speedType": "Multiplier",
            "bpmMultiplier": 0.5,
        },
    ]
    (segment,) = analyze_segments(_chart(tiles=16, bpm=120, actions=actions))

    expected_seconds = 4 * (60 / 240) + 4 * (60 / 360) + 4 * (60 / 180) + 4 * (60 / 90)
    assert segment.bpm_min == 90.0
    assert segment.bpm_max == 360.0
    assert segment.density == pytest.approx(16 / expected_seconds)
    assert segment.speed_changes == 4
    assert segment.events == (("SetSpeed", 4),)


def test_low_multiplier_keeps_existing_one_percent_duration_floor():
    actions = [
        {
            "floor": 0,
            "eventType": "SetSpeed",
            "speedType": "Multiplier",
            "bpmMultiplier": 0.001,
        }
    ]
    (segment,) = analyze_segments(_chart(tiles=16, bpm=120, actions=actions))

    assert segment.bpm_min == segment.bpm_max == pytest.approx(0.12)
    assert segment.density == pytest.approx(16 / 800)
    assert segment.speed_changes == 1


def test_same_floor_order_invalid_values_and_no_op_changes():
    actions = [
        {
            "floor": 4,
            "eventType": "SetSpeed",
            "speedType": "Bpm",
            "beatsPerMinute": 700,
        },
        {
            "floor": 4,
            "eventType": "SetSpeed",
            "speedType": "Bpm",
            "beatsPerMinute": 300,
        },
        {
            "floor": 4,
            "eventType": "SetSpeed",
            "speedType": "Bpm",
            "beatsPerMinute": 0,
        },
        {
            "floor": 8,
            "eventType": "SetSpeed",
            "speedType": "Multiplier",
            "bpmMultiplier": 2,
        },
        {
            "floor": 10,
            "eventType": "SetSpeed",
            "speedType": "Multiplier",
            "bpmMultiplier": 1,
        },
        {"floor": 12, "eventType": "SetSpeed", "speed": 0.5},
    ]
    (segment,) = analyze_segments(_chart(tiles=16, bpm=120, actions=actions))

    expected_seconds = (
        4 * 0.5 + 4 * (60 / 300) + 2 * (60 / 600) + 2 * (60 / 600) + 4 * 1.0
    )
    assert segment.bpm_min == 60.0
    assert segment.bpm_max == 700.0
    assert segment.density == pytest.approx(16 / expected_seconds)
    assert segment.speed_changes == 4
    assert segment.events == (("SetSpeed", 6),)


def test_event_floor_boundaries_are_inclusive_and_out_of_range_events_are_ignored():
    actions = [
        {"floor": 15, "eventType": "SetSpeed", "speed": 2},
        {"floor": 16, "eventType": "Twirl"},
        {
            "floor": 16,
            "eventType": "SetSpeed",
            "speedType": "Bpm",
            "beatsPerMinute": 60,
        },
        {"floor": 32, "eventType": "Twirl"},
    ]
    first, second = analyze_segments(_chart(tiles=32, bpm=120, actions=actions))

    assert first.start_floor == 0
    assert first.end_floor == 15
    assert first.bpm_min == 120.0
    assert first.bpm_max == 240.0
    assert first.density == pytest.approx(16 / (15 * 0.5 + 0.25))
    assert first.speed_changes == 1
    assert first.events == (("SetSpeed", 1),)

    assert second.start_floor == 16
    assert second.end_floor == 31
    assert second.bpm_min == second.bpm_max == 60.0
    assert second.density == pytest.approx(1.0)
    assert second.speed_changes == 1
    assert second.events == (("SetSpeed", 1), ("Twirl", 1))


def test_midspins_auto_tiles_and_overlap_are_counted_per_segment():
    angles = [0] * 32
    angles[1] = 999
    angles[15] = "999"
    angles[16] = 999.0
    angles[31] = "999"
    actions = [
        {"floor": 2, "eventType": "AutoPlayTiles", "enabled": True, "active": False},
        {"floor": 4, "eventType": "AutoPlayTiles", "enabled": True},
        {"floor": 6, "eventType": "AutoPlayTiles", "enabled": True},
        {"floor": 8, "eventType": "AutoPlayTiles", "enabled": "false"},
        {"floor": 12, "eventType": "AutoPlayTiles", "enabled": True},
        {"floor": 20, "eventType": "AutoPlayTiles", "enabled": False},
        {"floor": 28, "eventType": "AutoPlayTiles", "enabled": 1},
    ]
    first, second = analyze_segments(_chart(angles=angles, bpm=120, actions=actions))

    assert first.midspins == 2
    assert first.hits == 7
    assert first.density == pytest.approx(7 / 8)
    assert first.events == (("AutoPlayTiles", 5),)

    assert second.midspins == 2
    assert second.hits == 8
    assert second.density == pytest.approx(8 / 8)
    assert second.events == (("AutoPlayTiles", 2),)
    assert first.hits + second.hits == 15


def test_inactive_auto_tile_close_is_ignored_and_open_end_clips_to_last_tile():
    actions = [
        {"floor": 0, "eventType": "AutoPlayTiles", "enabled": True},
        {"floor": 4, "eventType": "AutoPlayTiles", "enabled": False, "active": "false"},
        {"floor": 8, "eventType": "AutoPlayTiles", "enabled": False},
        {"floor": 24, "eventType": "AutoPlayTiles", "enabled": True},
    ]
    first, second = analyze_segments(_chart(tiles=32, bpm=120, actions=actions))

    assert first.hits == 8
    assert first.density == pytest.approx(1.0)
    assert first.events == (("AutoPlayTiles", 3),)
    assert second.hits == 8
    assert second.density == pytest.approx(1.0)
    assert second.events == (("AutoPlayTiles", 1),)


def test_segment_with_no_playable_hits_has_zero_density_not_missing_data():
    angles = [999] * 8 + [0] * 8
    actions = [
        {"floor": 8, "eventType": "AutoPlayTiles", "enabled": True},
    ]
    (segment,) = analyze_segments(_chart(angles=angles, bpm=120, actions=actions))

    assert segment.midspins == 8
    assert segment.hits == 0
    assert segment.density == 0.0
    assert local_difficulty((segment,)) == "本地按键负荷：很低（峰值 0.00 次/秒）"


def test_legacy_path_data_uses_stripped_character_count_and_bang_midspins():
    chars = ["R"] * 18
    for index in (1, 4, 7, 10, 13, 16):
        chars[index] = "!"
    path_data = "  " + "".join(chars) + "  "
    data = _chart(bpm=120, path_data=path_data)
    data["angleData"] = []

    first, second = analyze_segments(data)

    assert (first.start_floor, first.end_floor) == (0, 15)
    assert first.midspins == 5
    assert first.hits == 11
    assert first.density == pytest.approx(11 / 8)
    assert (second.start_floor, second.end_floor) == (16, 17)
    assert second.midspins == 1
    assert second.hits == 1
    assert second.density == pytest.approx(1.0)


def test_events_are_grouped_sorted_and_bad_or_out_of_range_actions_are_skipped():
    actions = [
        {"eventType": "Twirl"},
        {"floor": "1", "type": "Twirl"},
        {"floor": 2, "eventType": "Twirl"},
        {"floor": 3, "eventType": "Flash"},
        {"floor": 4, "type": "Flash"},
        {"floor": 5, "eventType": "SetSpeed", "speed": 1},
        {"floor": 6, "eventType": "MoveCamera"},
        {"floor": 7, "type": "Custom"},
        {"floor": 8, "eventType": "", "type": ""},
        {"floor": "bad", "eventType": "Twirl"},
        "not-a-dict",
        {"floor": -1, "eventType": "Twirl"},
        {"floor": 32, "eventType": "Twirl"},
        {"floor": float("nan"), "eventType": "Twirl"},
        {"floor": 16, "eventType": "Twirl"},
        {
            "floor": 16,
            "eventType": "SetSpeed",
            "speedType": "Bpm",
            "beatsPerMinute": 240,
        },
    ]
    first, second = analyze_segments(_chart(tiles=32, bpm=120, actions=actions))

    assert first.events == (
        ("Twirl", 3),
        ("Flash", 2),
        ("Custom", 1),
        ("MoveCamera", 1),
        ("SetSpeed", 1),
        ("Unspecified", 1),
    )
    assert first.speed_changes == 0
    assert first.bpm_min == first.bpm_max == 120.0
    assert second.events == (("SetSpeed", 1), ("Twirl", 1))
    assert second.speed_changes == 1
    assert second.bpm_min == second.bpm_max == 240.0


@pytest.mark.parametrize("data", [None, [], "chart", 123])
def test_non_object_input_returns_empty_tuple(data):
    assert analyze_segments(data) == ()


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"settings": {"bpm": 120}},
        {"settings": {"bpm": 120}, "angleData": []},
        {"settings": {"bpm": 120}, "angleData": "not-a-list", "pathData": "   "},
        {"settings": {"bpm": 120}, "pathData": 123},
    ],
)
def test_missing_or_unusable_floor_data_returns_empty_tuple(data):
    assert analyze_segments(data) == ()


@pytest.mark.parametrize(
    "bpm",
    [0, -1, None, "bad", float("nan"), float("inf"), True],
)
def test_invalid_base_bpm_keeps_counts_but_nulls_speed_numbers(bpm):
    actions = [
        {"floor": 0, "eventType": "Twirl"},
        {"floor": 0, "eventType": "SetSpeed", "speed": 2},
    ]
    first, second = analyze_segments(_chart(tiles=20, bpm=bpm, actions=actions))

    assert first.hits == 16
    assert first.midspins == 0
    assert first.bpm_min is None
    assert first.bpm_max is None
    assert first.density is None
    assert first.speed_changes == 0
    assert first.events == (("SetSpeed", 1), ("Twirl", 1))
    assert second.hits == 4
    assert second.bpm_min is None
    assert second.bpm_max is None
    assert second.density is None
    assert second.speed_changes == 0
    assert second.events == ()


def test_invalid_speed_events_are_raw_events_but_not_effective_changes():
    invalid_actions = [
        {"speedType": "Bpm", "beatsPerMinute": float("nan")},
        {"speedType": "Multiplier", "bpmMultiplier": float("inf")},
        {"speedType": "Bpm", "beatsPerMinute": -60},
        {"speedType": "Multiplier", "bpmMultiplier": 0},
        {"speedType": "Unknown", "beatsPerMinute": 360},
        {"speed": 1e308},
        {"beatsPerMinute": 180, "bpmMultiplier": 2},
        {"speed": "bad"},
    ]
    actions = [
        {"floor": 1, "eventType": "SetSpeed", **action}
        for action in invalid_actions
    ]
    actions.append({"floor": 1, "eventType": "Twirl", "type": "SetSpeed", "speed": 8})
    (segment,) = analyze_segments(_chart(tiles=16, bpm=120, actions=actions))

    assert segment.bpm_min == segment.bpm_max == 120.0
    assert segment.density == pytest.approx(2.0)
    assert segment.speed_changes == 0
    assert segment.events == (("SetSpeed", 8), ("Twirl", 1))


def test_malformed_angle_entries_follow_parser_midspin_rules():
    angles = [0, 999, "999", 999.0, "bad", None, True, 180]
    (segment,) = analyze_segments(_chart(angles=angles, bpm=120))

    assert segment.start_floor == 0
    assert segment.end_floor == 7
    assert segment.midspins == 3
    assert segment.hits == 5
    assert segment.density == pytest.approx(5 / 4)


@pytest.mark.parametrize("actions", [None, {}, (), "SetSpeed"])
def test_non_action_collections_do_not_create_events(actions):
    data = _chart(tiles=16, bpm=120)
    data["actions"] = actions

    (segment,) = analyze_segments(data)

    assert segment.hits == 16
    assert segment.density == pytest.approx(2.0)
    assert segment.speed_changes == 0
    assert segment.events == ()


def test_speed_events_keep_existing_active_ignored_rule():
    actions = [
        {
            "floor": 0,
            "eventType": "SetSpeed",
            "speed": 2,
            "active": False,
        }
    ]
    (segment,) = analyze_segments(_chart(tiles=16, bpm=120, actions=actions))

    assert segment.bpm_min == segment.bpm_max == 240.0
    assert segment.density == pytest.approx(4.0)
    assert segment.speed_changes == 1


@pytest.mark.parametrize("bpm", [1e-310, 1e308])
def test_extreme_but_valid_bpm_never_raises_or_returns_nonfinite_density(bpm):
    (segment,) = analyze_segments(_chart(tiles=16, bpm=bpm))

    assert segment.bpm_min == segment.bpm_max == bpm
    if segment.density is not None:
        assert math.isfinite(segment.density)
        assert segment.density >= 0


def test_reuses_existing_speed_analyzer_and_does_not_mutate_input(monkeypatch):
    from adofai_publisher import ard_parser

    payload = _chart(
        tiles=32,
        bpm=120,
        actions=[
            {"floor": 8, "eventType": "SetSpeed", "speed": 2},
            {"floor": 20, "eventType": "Twirl"},
        ],
    )
    snapshot = copy.deepcopy(payload)
    calls = []
    original = ard_parser.analyze_speed_events

    def counted(actions, base_bpm, tile_count):
        calls.append((actions, base_bpm, tile_count))
        return original(actions, base_bpm, tile_count)

    monkeypatch.setattr(ard_parser, "analyze_speed_events", counted)
    segments = analyze_segments(payload)

    assert payload == snapshot
    assert len(segments) == 2
    assert len(calls) == 1
    assert calls[0][1:] == (120, 32)


def test_preparsed_profile_skips_reparse_and_speed_reanalysis(monkeypatch):
    from adofai_publisher import ard_parser, chart_segments

    payload = _chart(
        tiles=32,
        bpm=120,
        actions=[
            {"floor": 8, "eventType": "SetSpeed", "speed": 2},
            {"floor": 20, "eventType": "Twirl"},
        ],
    )
    calls = []
    original = ard_parser.analyze_speed_events

    def counted(actions, base_bpm, tile_count):
        calls.append((actions, base_bpm, tile_count))
        return original(actions, base_bpm, tile_count)

    monkeypatch.setattr(ard_parser, "analyze_speed_events", counted)
    parsed_profile = profile_from_chart_data(payload)
    assert len(calls) == 1
    calls.clear()

    def forbidden(*args, **kwargs):
        raise AssertionError("传入 profile 时不应重复解析")

    monkeypatch.setattr(chart_segments, "profile_from_chart_data", forbidden)
    first, second = analyze_segments(payload, profile=parsed_profile)

    assert calls == []
    assert first.bpm_min == 120.0
    assert first.bpm_max == 240.0
    assert first.density == pytest.approx(16 / 6)
    assert first.speed_changes == 1
    assert first.events == (("SetSpeed", 1),)
    assert second.bpm_min == second.bpm_max == 240.0
    assert second.density == pytest.approx(4.0)
    assert second.events == (("Twirl", 1),)


def test_provided_profile_supplies_tile_count_and_base_bpm():
    data = _chart(tiles=32, bpm=120)
    supplied = ARDProfile(tile_count=32, bpm=240)

    first, second = analyze_segments(data, profile=supplied)

    assert (first.start_floor, first.end_floor) == (0, 15)
    assert (second.start_floor, second.end_floor) == (16, 31)
    assert first.bpm_min == first.bpm_max == 240.0
    assert second.bpm_min == second.bpm_max == 240.0
    assert first.density == second.density == pytest.approx(4.0)


@pytest.mark.parametrize(
    "invalid_profile",
    [
        ARDProfile(),
        ARDProfile(tile_count=-1, bpm=120),
        ARDProfile(tile_count=float("nan"), bpm=120),
        ARDProfile(tile_count=float("inf"), bpm=120),
        ARDProfile(tile_count="bad", bpm=120),
        ARDProfile(tile_count=True, bpm=120),
    ],
)
def test_invalid_profile_counts_return_empty_without_raising(invalid_profile):
    assert analyze_segments(_chart(tiles=16, bpm=120), profile=invalid_profile) == ()


def test_non_profile_object_falls_back_to_normal_parsing():
    (segment,) = analyze_segments(_chart(tiles=16, bpm=120), profile="invalid")

    assert segment.hits == 16
    assert segment.density == pytest.approx(2.0)


@pytest.mark.parametrize("data", [None, [], "chart", 123])
def test_invalid_data_returns_empty_even_with_valid_profile(data):
    supplied = ARDProfile(tile_count=16, bpm=120)
    assert analyze_segments(data, profile=supplied) == ()


@pytest.mark.parametrize(
    "bpm",
    [
        1e-310,
        1e308,
        float("nan"),
        float("inf"),
        float("-inf"),
        -1,
        0,
        "bad",
        10**400,
        True,
        None,
    ],
)
def test_invalid_or_extreme_profile_bpm_never_raises(bpm):
    data = _chart(tiles=16, bpm=120)
    supplied = ARDProfile(tile_count=16, bpm=bpm)

    (segment,) = analyze_segments(data, profile=supplied)

    if bpm in (1e-310, 1e308):
        assert segment.bpm_min == segment.bpm_max == bpm
        if segment.density is not None:
            assert math.isfinite(segment.density)
    else:
        assert segment.bpm_min is None
        assert segment.bpm_max is None
        assert segment.density is None
    assert segment.hits == 16


@pytest.mark.parametrize(
    "floor",
    [float("nan"), float("inf"), float("-inf"), "1e309", "nan", "bad"],
)
def test_invalid_auto_tile_floor_never_raises_with_or_without_profile(floor):
    actions = [
        {"floor": floor, "eventType": "AutoPlayTiles", "enabled": True},
        {"floor": 8, "eventType": "AutoPlayTiles", "enabled": False},
    ]
    data = _chart(tiles=16, bpm=120, actions=actions)
    supplied = ARDProfile(tile_count=16, bpm=120)

    for profile in (None, supplied):
        (segment,) = analyze_segments(data, profile=profile)
        assert segment.hits == 16
        assert segment.density == pytest.approx(2.0)
        assert segment.speed_changes == 0


@pytest.mark.parametrize(
    "payload",
    [
        {"settings": {"bpm": 1e-310}, "angleData": [0] * 16},
        {"settings": {"bpm": 1e308}, "angleData": [0] * 16},
        {"settings": {"bpm": float("nan")}, "angleData": [0] * 16},
        {"settings": {"bpm": float("inf")}, "angleData": [0] * 16},
        {"settings": {"bpm": 10**400}, "angleData": [0] * 16},
        {
            "settings": {"bpm": 120},
            "angleData": [0, float("nan"), float("inf"), "bad"] + [0] * 12,
            "actions": [
                {"floor": 1, "eventType": "SetSpeed", "speed": float("nan")},
                {
                    "floor": 1,
                    "eventType": "SetSpeed",
                    "speedType": "Multiplier",
                    "bpmMultiplier": 1e308,
                },
                {
                    "floor": 1,
                    "eventType": "SetSpeed",
                    "speedType": "Bpm",
                    "beatsPerMinute": 10**400,
                },
                {"floor": 1, "eventType": "SetSpeed", "speed": float("inf")},
            ],
        },
    ],
)
def test_existing_chart_analyzer_handles_invalid_and_extreme_payloads(payload):
    analysis = analyze_chart_data(payload)

    assert isinstance(analysis, ChartAnalysis)
    assert analysis.ok
    assert analysis.tile_count == 16


@pytest.mark.parametrize("payload", [None, [], "chart", 123])
def test_existing_chart_analyzer_rejects_non_object_without_raising(payload):
    analysis = analyze_chart_data(payload)

    assert isinstance(analysis, ChartAnalysis)
    assert not analysis.ok
    assert analysis.error


@pytest.mark.parametrize(
    "tile_count",
    [1, 15, 16, 17, 31, 32, 1919, 1920, 1921, 2000, 10000],
)
def test_segment_coverage_regular_size_and_large_chart_adaptation(tile_count):
    segments = analyze_segments(_chart(tiles=tile_count, bpm=120))

    expected_count = (
        math.ceil(tile_count / REGULAR_SEGMENT_FLOORS)
        if tile_count <= REGULAR_SEGMENT_FLOORS * MAX_SEGMENTS
        else MAX_SEGMENTS
    )
    assert len(segments) == expected_count
    assert len(segments) <= MAX_SEGMENTS
    assert segments[0].start_floor == 0
    assert segments[-1].end_floor == tile_count - 1

    lengths = []
    for index, segment in enumerate(segments):
        assert segment.start_floor <= segment.end_floor
        if index:
            assert segment.start_floor == segments[index - 1].end_floor + 1
        lengths.append(segment.end_floor - segment.start_floor + 1)
        assert segment.bpm_min == segment.bpm_max == 120.0
        assert segment.density == pytest.approx(2.0)
        assert segment.hits == lengths[-1]
        assert segment.events == ()

    assert sum(lengths) == tile_count
    assert sum(segment.hits for segment in segments) == tile_count
    if tile_count <= REGULAR_SEGMENT_FLOORS * MAX_SEGMENTS:
        assert lengths[:-1] == [REGULAR_SEGMENT_FLOORS] * (len(lengths) - 1)
        assert 1 <= lengths[-1] <= REGULAR_SEGMENT_FLOORS
    else:
        assert len(lengths) == MAX_SEGMENTS
        assert max(lengths) - min(lengths) <= 1
        assert min(lengths) >= REGULAR_SEGMENT_FLOORS


def test_large_chart_event_floor_maps_to_adaptive_segment_boundary():
    actions = [
        {
            "floor": 16,
            "eventType": "SetSpeed",
            "speedType": "Bpm",
            "beatsPerMinute": 240,
        },
        {"floor": 17, "eventType": "Twirl"},
    ]
    segments = analyze_segments(_chart(tiles=2000, bpm=120, actions=actions))
    first, second = segments[:2]

    assert (first.start_floor, first.end_floor) == (0, 16)
    assert first.bpm_min == 120.0
    assert first.bpm_max == 240.0
    assert first.density == pytest.approx(17 / (16 * 0.5 + 0.25))
    assert first.speed_changes == 1
    assert first.events == (("SetSpeed", 1),)

    assert (second.start_floor, second.end_floor) == (17, 33)
    assert second.bpm_min == second.bpm_max == 240.0
    assert second.density == pytest.approx(4.0)
    assert second.speed_changes == 0
    assert second.events == (("Twirl", 1),)


def test_local_difficulty_handles_empty_and_invalid_densities():
    assert local_difficulty(()) == "本地按键负荷：无法评估"
    assert local_difficulty(None) == "本地按键负荷：无法评估"
    invalid = [
        _segment_with_density(None),
        _segment_with_density(float("nan")),
        _segment_with_density(float("inf")),
        _segment_with_density(-0.1),
        _segment_with_density(True),
        _segment_with_density("bad"),
    ]
    assert local_difficulty(invalid) == "本地按键负荷：无法评估"


@pytest.mark.parametrize(
    ("density", "expected_label"),
    [
        (0.0, "很低"),
        (2.499, "很低"),
        (2.5, "较低"),
        (3.999, "较低"),
        (4.0, "中等"),
        (5.999, "中等"),
        (6.0, "较高"),
        (7.999, "较高"),
        (8.0, "高"),
        (11.999, "高"),
        (12.0, "极高"),
        (100.0, "极高"),
    ],
)
def test_local_difficulty_band_boundaries_are_peak_density_only(density, expected_label):
    result = local_difficulty([_segment_with_density(density)])

    assert result == f"本地按键负荷：{expected_label}（峰值 {density:.2f} 次/秒）"
    assert "官方" not in result
    assert "TUF" not in result
    assert "难度" not in result
    assert "等级" not in result


def test_local_difficulty_uses_peak_valid_segment_density_and_accepts_generator():
    segments = (
        _segment_with_density(density)
        for density in (1.0, None, float("nan"), 8.5, 2.0)
    )
    result = local_difficulty(segments)

    assert result == "本地按键负荷：高（峰值 8.50 次/秒）"
    assert [label for _, label in LOCAL_LOAD_BANDS] == [
        "很低",
        "较低",
        "中等",
        "较高",
        "高",
        "极高",
    ]
