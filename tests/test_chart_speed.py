import pytest

from adofai_publisher.ard_parser import ARDProfile, profile_from_chart_data
from adofai_publisher.chart_analyzer import analyze_chart_data


def _payload(base_bpm=120, tiles=8, actions=None):
    return {
        "settings": {"bpm": base_bpm, "song": "Synthetic Speed"},
        "angleData": [0] * tiles,
        "actions": list(actions or ()),
    }


def test_profile_speed_bpms_orders_changes_dedupes_and_excludes_base():
    actions = [
        {"floor": 3, "eventType": "SetSpeed", "speed": 2},
        {
            "floor": 1,
            "eventType": "SetSpeed",
            "speedType": "Bpm",
            "beatsPerMinute": 90,
            "bpmMultiplier": 2,
        },
        {
            "floor": 1,
            "eventType": "SetSpeed",
            "speedType": "Multiplier",
            "bpmMultiplier": 2,
            "beatsPerMinute": 150,
        },
        {"floor": 4, "eventType": "SetSpeed", "speed": 1.5},
        {
            "floor": 2,
            "eventType": "SetSpeed",
            "speedType": "Bpm",
            "beatsPerMinute": 120,
            "bpmMultiplier": 3,
        },
        {
            "floor": 5,
            "eventType": "SetSpeed",
            "speedType": "Multiplier",
            "bpmMultiplier": 1.5,
            "beatsPerMinute": 999,
        },
    ]
    profile = profile_from_chart_data(_payload(actions=actions))

    assert profile.speed_bpms == [90.0, 180.0, 240.0, 270.0]
    assert "speed_bpms" not in profile.to_dict()
    restored = ARDProfile(**profile.to_dict())
    assert restored.speed_bpms == []


@pytest.mark.parametrize(
    ("action", "effective_bpm", "speed_factor"),
    [
        ({"speedType": "Bpm", "beatsPerMinute": 180}, 180.0, 1.5),
        (
            {"speedType": "Bpm", "beatsPerMinute": 180, "bpmMultiplier": 2},
            180.0,
            1.5,
        ),
        ({"speedType": "Multiplier", "bpmMultiplier": 1.5}, 180.0, 1.5),
        (
            {
                "speedType": "Multiplier",
                "bpmMultiplier": 1.5,
                "beatsPerMinute": 999,
            },
            180.0,
            1.5,
        ),
        ({"beatsPerMinute": 180}, 180.0, 1.5),
        ({"bpmMultiplier": 1.5}, 180.0, 1.5),
        ({"speedType": "", "beatsPerMinute": 180}, 180.0, 1.5),
        ({"speedType": None, "bpmMultiplier": 1.5}, 180.0, 1.5),
        ({"speedType": "Bpm", "beatsPerMinute": "150"}, 150.0, 1.25),
        ({"speed": "2"}, 240.0, 2.0),
    ],
)
def test_speed_type_and_missing_type_compatibility_resolve_effective_bpm(
    action, effective_bpm, speed_factor
):
    payload = _payload(tiles=1, actions=[{"floor": 0, "eventType": "SetSpeed", **action}])
    profile = profile_from_chart_data(payload)
    analysis = analyze_chart_data(payload)

    assert profile.speed_bpms == [effective_bpm]
    assert analysis.ok
    assert analysis.speed_max == pytest.approx(speed_factor)
    assert analysis.chart_duration_ms == pytest.approx(60_000 / effective_bpm)
    assert analysis.hits_per_second == pytest.approx(effective_bpm / 60)


def test_effective_bpm_equal_to_base_is_not_a_changed_speed():
    payload = _payload(
        tiles=2,
        actions=[
            {
                "floor": 0,
                "eventType": "SetSpeed",
                "speedType": "Bpm",
                "beatsPerMinute": 120,
                "bpmMultiplier": 3,
            }
        ],
    )
    profile = profile_from_chart_data(payload)
    analysis = analyze_chart_data(payload)

    assert profile.speed_bpms == []
    assert analysis.speed_min == analysis.speed_max == 1
    assert analysis.chart_duration_ms == 1000


def test_low_multiplier_keeps_existing_one_percent_duration_floor():
    payload = _payload(
        tiles=2,
        actions=[
            {
                "floor": 0,
                "eventType": "SetSpeed",
                "speedType": "Multiplier",
                "bpmMultiplier": 0.001,
            }
        ],
    )
    profile = profile_from_chart_data(payload)
    analysis = analyze_chart_data(payload)

    assert profile.speed_bpms == pytest.approx([0.12])
    assert analysis.speed_min == pytest.approx(0.001)
    assert analysis.speed_max == 1
    assert analysis.chart_duration_ms == pytest.approx(100_000)
    assert analysis.hits_per_second == pytest.approx(0.02)


def test_multiplier_chains_on_current_bpm_while_legacy_speed_uses_base():
    payload = _payload(
        tiles=5,
        actions=[
            {
                "floor": 0,
                "eventType": "SetSpeed",
                "speedType": "Bpm",
                "beatsPerMinute": 240,
                "bpmMultiplier": 0.5,
            },
            {
                "floor": 1,
                "eventType": "SetSpeed",
                "speedType": "Multiplier",
                "bpmMultiplier": 2,
                "beatsPerMinute": 100,
            },
            {
                "floor": 2,
                "eventType": "SetSpeed",
                "bpmMultiplier": 0.5,
            },
            {"floor": 3, "eventType": "SetSpeed", "speed": 1.5},
            {
                "floor": 4,
                "eventType": "SetSpeed",
                "beatsPerMinute": 360,
            },
        ],
    )
    profile = profile_from_chart_data(payload)
    analysis = analyze_chart_data(payload)

    assert profile.speed_bpms == [240.0, 480.0, 180.0, 360.0]
    assert analysis.speed_min == 1
    assert analysis.speed_max == 4
    assert analysis.chart_duration_ms == pytest.approx(
        sum(60_000 / bpm for bpm in (240, 480, 240, 180, 360))
    )
    assert analysis.hits_per_second == pytest.approx(5 / 1.125)


def test_legacy_speed_is_relative_to_base_even_after_previous_change():
    payload = _payload(
        tiles=2,
        actions=[
            {"floor": 0, "eventType": "SetSpeed", "speed": 2},
            {"floor": 1, "eventType": "SetSpeed", "speed": 0.5},
        ],
    )
    profile = profile_from_chart_data(payload)
    analysis = analyze_chart_data(payload)

    assert profile.speed_bpms == [240.0, 60.0]
    assert analysis.speed_min == 0.5
    assert analysis.speed_max == 2
    assert analysis.chart_duration_ms == pytest.approx(1250)


def test_floor_sort_is_stable_and_same_floor_order_updates_timing():
    payload = _payload(
        tiles=3,
        actions=[
            {
                "floor": 2,
                "eventType": "SetSpeed",
                "speedType": "Bpm",
                "beatsPerMinute": 300,
            },
            {
                "floor": 0,
                "eventType": "SetSpeed",
                "speedType": "Bpm",
                "beatsPerMinute": 180,
            },
            {
                "floor": 0,
                "eventType": "SetSpeed",
                "speedType": "Bpm",
                "beatsPerMinute": 240,
            },
            {
                "floor": 1,
                "eventType": "SetSpeed",
                "speedType": "Bpm",
                "beatsPerMinute": 180,
            },
        ],
    )
    profile = profile_from_chart_data(payload)
    analysis = analyze_chart_data(payload)

    assert profile.speed_bpms == [180.0, 240.0, 300.0]
    assert analysis.speed_min == 1
    assert analysis.speed_max == 2.5
    assert analysis.chart_duration_ms == pytest.approx(250 + 1000 / 3 + 200)


def test_invalid_nonfinite_overflow_and_untyped_values_are_ignored():
    invalid_actions = [
        {
            "eventType": "SetSpeed",
            "speedType": "Bpm",
            "beatsPerMinute": float("nan"),
            "bpmMultiplier": 2,
        },
        {
            "eventType": "SetSpeed",
            "speedType": "Multiplier",
            "bpmMultiplier": float("inf"),
            "beatsPerMinute": 90,
        },
        {
            "eventType": "SetSpeed",
            "speedType": "Bpm",
            "beatsPerMinute": -60,
            "bpmMultiplier": 2,
        },
        {
            "eventType": "SetSpeed",
            "speedType": "Multiplier",
            "bpmMultiplier": 0,
            "beatsPerMinute": 180,
        },
        {
            "eventType": "SetSpeed",
            "speedType": "Bpm",
            "beatsPerMinute": None,
            "bpmMultiplier": 2,
        },
        {
            "eventType": "SetSpeed",
            "speedType": "Multiplier",
            "bpmMultiplier": "bad",
            "beatsPerMinute": 180,
        },
        {
            "eventType": "SetSpeed",
            "speedType": "Unknown",
            "beatsPerMinute": 360,
            "bpmMultiplier": 2,
        },
        {
            "eventType": "SetSpeed",
            "speedType": "Speed",
            "speed": 2,
        },
        {
            "eventType": "SetSpeed",
            "beatsPerMinute": 180,
            "bpmMultiplier": 2,
        },
        {"eventType": "SetSpeed", "beatsPerMinute": 0},
        {"eventType": "SetSpeed", "bpmMultiplier": -1},
        {"eventType": "SetSpeed", "bpmMultiplier": 1e308},
        {"eventType": "SetSpeed", "speed": float("inf")},
        {"eventType": "SetSpeed", "speed": 1e308},
        {"eventType": "SetSpeed", "speed": True},
        {"eventType": "SetSpeed", "speed": "nan"},
        {"eventType": "SetSpeed", "Bpm": 360},
        {"eventType": "SetSpeed", "Multiplier": 2},
        {
            "eventType": "Twirl",
            "type": "SetSpeed",
            "speedType": "Bpm",
            "beatsPerMinute": 360,
        },
        {"speedType": "Bpm", "beatsPerMinute": 360},
        {
            "floor": float("nan"),
            "eventType": "SetSpeed",
            "speedType": "Bpm",
            "beatsPerMinute": 360,
        },
        {
            "floor": float("inf"),
            "eventType": "SetSpeed",
            "speedType": "Bpm",
            "beatsPerMinute": 360,
        },
        {
            "floor": "1.0",
            "eventType": "SetSpeed",
            "speedType": "Bpm",
            "beatsPerMinute": 360,
        },
    ]
    actions = [
        {
            "floor": 0,
            "eventType": "SetSpeed",
            "speedType": "Bpm",
            "beatsPerMinute": 180,
            "bpmMultiplier": 99,
        }
    ]
    actions.extend({"floor": 1, **action} for action in invalid_actions)
    actions.append(
        {
            "floor": 2,
            "eventType": "",
            "type": "SetSpeed",
            "speedType": "Bpm",
            "beatsPerMinute": 240,
        }
    )
    payload = _payload(tiles=4, actions=actions)

    profile = profile_from_chart_data(payload)
    analysis = analyze_chart_data(payload)

    assert profile.speed_bpms == [180.0, 240.0]
    assert analysis.speed_min == 1
    assert analysis.speed_max == 2
    assert analysis.chart_duration_ms == pytest.approx(60_000 / 180 * 2 + 60_000 / 240 * 2)


@pytest.mark.parametrize("base_bpm", [0, -1, None, "bad", float("nan"), float("inf")])
def test_invalid_base_bpm_yields_no_speed_bpms_or_duration(base_bpm):
    payload = _payload(
        base_bpm=base_bpm,
        tiles=3,
        actions=[
            {
                "floor": 0,
                "eventType": "SetSpeed",
                "speedType": "Bpm",
                "beatsPerMinute": 180,
            }
        ],
    )
    profile = profile_from_chart_data(payload)
    analysis = analyze_chart_data(payload)

    assert profile.speed_bpms == []
    assert analysis.chart_duration_ms is None
    assert analysis.speed_min == analysis.speed_max == 1


@pytest.mark.parametrize("base", [1e-310, 10**400, float("inf")])
def test_unrepresentable_bpm_never_breaks_duration_display(base):
    analysis = analyze_chart_data(_payload(base_bpm=base))
    assert analysis.chart_duration_text == "-"
    assert analysis.density_text == "-"


def test_speed_bpms_caps_first_64_unique_changed_values():
    actions = [
        {
            "floor": floor,
            "eventType": "SetSpeed",
            "speedType": "Bpm",
            "beatsPerMinute": 130 + floor,
        }
        for floor in reversed(range(80))
    ]
    payload = _payload(tiles=80, actions=actions)
    profile = profile_from_chart_data(payload)
    analysis = analyze_chart_data(payload)

    assert profile.speed_bpms == [float(value) for value in range(130, 194)]
    assert len(profile.speed_bpms) == 64
    assert analysis.speed_max == pytest.approx(209 / 120)
    expected_ms = sum(60_000 / (130 + floor) for floor in range(80))
    assert analysis.chart_duration_ms == pytest.approx(expected_ms)


def test_analyzer_reuses_speed_events_parsed_with_profile(monkeypatch):
    from adofai_publisher import ard_parser, chart_analyzer

    calls = []
    fallback_calls = []
    original = ard_parser.analyze_speed_events
    fallback = chart_analyzer.analyze_speed_events

    def counted(*args, **kwargs):
        calls.append(args)
        return original(*args, **kwargs)

    def counted_fallback(*args, **kwargs):
        fallback_calls.append(args)
        return fallback(*args, **kwargs)

    monkeypatch.setattr(ard_parser, "analyze_speed_events", counted)
    monkeypatch.setattr(chart_analyzer, "analyze_speed_events", counted_fallback)
    payload = _payload(
        tiles=2,
        actions=[
            {
                "floor": 0,
                "eventType": "SetSpeed",
                "speedType": "Bpm",
                "beatsPerMinute": 180,
            }
        ],
    )

    analysis = analyze_chart_data(payload)

    assert analysis.chart_duration_ms == pytest.approx(2 * 1000 / 3)
    assert len(calls) == 1
    assert fallback_calls == []
