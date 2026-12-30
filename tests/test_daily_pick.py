from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path

import pytest

from adofai_publisher import daily_pick


DAY = "2026-12-27"


def _token(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _set_day(monkeypatch: pytest.MonkeyPatch, day: str) -> None:
    class FixedDate(date):
        @classmethod
        def today(cls) -> date:
            return cls.fromisoformat(day)

    monkeypatch.setattr(daily_pick, "date", FixedDate)


def _write_state(
    path: Path,
    day: str,
    counts: dict[str, int],
    last_key: str | None = None,
) -> None:
    path.write_text(
        json.dumps({"date": day, "counts": counts, "last_key": last_key}),
        encoding="utf-8",
    )


def _choose_first(population, weights, k):
    return [population[0]]


def test_lazy_load_and_reject_empty(tmp_path, monkeypatch):
    path = tmp_path / "nested" / "daily_pick.json"
    reads = []
    original_read = Path.read_text

    def tracked_read(self, *args, **kwargs):
        reads.append(self)
        return original_read(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", tracked_read)
    picker = daily_pick.DailyPick(path)
    assert reads == []
    with pytest.raises(ValueError):
        picker.pick([])
    assert reads == []
    assert not path.exists()
    assert picker.pick(["alpha"]) == 0
    assert len(reads) == 1
    assert path.is_file()


def test_persists_only_anonymous_state_across_restart(tmp_path, monkeypatch):
    _set_day(monkeypatch, DAY)
    calls = []

    def choose_first(population, weights, k):
        calls.append((list(population), list(weights)))
        return [population[0]]

    monkeypatch.setattr(daily_pick.random, "choices", choose_first)
    path = tmp_path / "daily_pick.json"
    first = daily_pick.DailyPick(path)
    assert first.pick(["song/path-a", "song/path-b"]) == 0
    raw = path.read_text(encoding="utf-8")
    assert json.loads(raw) == {
        "date": DAY,
        "counts": {_token("song/path-a"): 1},
        "last_key": _token("song/path-a"),
    }
    assert "song/path-a" not in raw
    assert "song/path-b" not in raw

    restarted = daily_pick.DailyPick(path)
    assert restarted.pick(["song/path-a", "song/path-b"]) == 1
    assert calls[-1] == ([1], [1.0])
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "date": DAY,
        "counts": {
            _token("song/path-a"): 1,
            _token("song/path-b"): 1,
        },
        "last_key": _token("song/path-b"),
    }


def test_weights_follow_capped_counts(tmp_path, monkeypatch):
    _set_day(monkeypatch, DAY)
    keys = ["fresh", "once", "twice", "capped-12", "capped-13"]
    _write_state(
        path := tmp_path / "daily_pick.json",
        DAY,
        {
            _token(keys[1]): 1,
            _token(keys[2]): 2,
            _token(keys[3]): 12,
            _token(keys[4]): 13,
        },
    )
    captured = {}

    def capture(population, weights, k):
        captured["population"] = list(population)
        captured["weights"] = list(weights)
        return [population[0]]

    monkeypatch.setattr(daily_pick.random, "choices", capture)
    picker = daily_pick.DailyPick(path)
    assert picker.pick(keys) == 0
    assert captured["population"] == [0, 1, 2, 3, 4]
    assert captured["weights"] == pytest.approx(
        [1.0, 0.35, 0.35**2, 0.35**12, 0.35**12]
    )


def test_last_key_excluded_except_only_candidate(tmp_path, monkeypatch):
    _set_day(monkeypatch, DAY)
    path = tmp_path / "daily_pick.json"
    _write_state(path, DAY, {_token("alpha"): 3}, _token("alpha"))
    calls = []

    def capture(population, weights, k):
        calls.append((list(population), list(weights)))
        return [population[0]]

    monkeypatch.setattr(daily_pick.random, "choices", capture)
    picker = daily_pick.DailyPick(path)
    assert picker.pick(["alpha", "beta", "gamma"]) == 1
    assert calls[-1] == ([1, 2], [1.0, 1.0])
    assert picker.pick(["alpha"]) == 0
    assert calls[-1][0] == [0]
    assert calls[-1][1] == pytest.approx([0.35**3])
    assert picker.pick(["alpha"]) == 0
    assert calls[-1][0] == [0]
    assert calls[-1][1] == pytest.approx([0.35**4])
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["counts"][_token("alpha")] == 5
    assert saved["last_key"] == _token("alpha")


def test_local_date_change_resets_counts_and_last(tmp_path, monkeypatch):
    clock = {"day": DAY}

    class MovingDate(date):
        @classmethod
        def today(cls) -> date:
            return cls.fromisoformat(clock["day"])

    monkeypatch.setattr(daily_pick, "date", MovingDate)
    calls = []

    def capture(population, weights, k):
        calls.append((list(population), list(weights)))
        return [population[0]]

    monkeypatch.setattr(daily_pick.random, "choices", capture)
    path = tmp_path / "daily_pick.json"
    picker = daily_pick.DailyPick(path)
    assert picker.pick(["alpha", "beta"]) == 0
    assert picker.pick(["alpha", "beta"]) == 1

    clock["day"] = "2026-12-28"
    assert picker.pick(["alpha", "beta"]) == 0
    assert calls[-1] == ([0, 1], [1.0, 1.0])
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "date": "2026-12-28",
        "counts": {_token("alpha"): 1},
        "last_key": _token("alpha"),
    }

    restarted = daily_pick.DailyPick(path)
    assert restarted.pick(["alpha", "beta"]) == 1
    assert calls[-1] == ([1], [1.0])


@pytest.mark.parametrize("failure", ["malformed", "unreadable"])
def test_read_failure_falls_back_to_memory(tmp_path, monkeypatch, failure):
    _set_day(monkeypatch, DAY)
    monkeypatch.setattr(daily_pick.random, "choices", _choose_first)
    path = tmp_path / "daily_pick.json"
    if failure == "malformed":
        path.write_text("{broken", encoding="utf-8")
    else:
        path.write_text("synthetic previous state", encoding="utf-8")

        def deny_read(self, *args, **kwargs):
            raise PermissionError("synthetic read failure")

        monkeypatch.setattr(Path, "read_text", deny_read)

    picker = daily_pick.DailyPick(path)
    assert picker.pick(["alpha", "beta"]) == 0
    saved = json.loads(path.read_bytes().decode("utf-8"))
    assert saved == {
        "date": DAY,
        "counts": {_token("alpha"): 1},
        "last_key": _token("alpha"),
    }


@pytest.mark.parametrize("failure", ["open", "short_write", "commit"])
def test_write_failure_keeps_memory_state_and_old_file(
    tmp_path, monkeypatch, failure
):
    _set_day(monkeypatch, DAY)
    monkeypatch.setattr(daily_pick.random, "choices", _choose_first)
    path = tmp_path / "daily_pick.json"
    picker = daily_pick.DailyPick(path)
    assert picker.pick(["alpha", "beta"]) == 0
    original = path.read_bytes()
    cancelled = []

    class FailingSave:
        def __init__(self, target):
            self.target = target

        def open(self, mode):
            return failure != "open"

        def write(self, payload):
            return len(payload) - 1 if failure == "short_write" else len(payload)

        def commit(self):
            return failure != "commit"

        def cancelWriting(self):
            cancelled.append(self.target)

    monkeypatch.setattr(daily_pick, "QSaveFile", FailingSave)
    assert picker.pick(["alpha", "beta"]) == 1
    assert path.read_bytes() == original
    if failure != "open":
        assert len(cancelled) == 1

    captured = []

    def capture(population, weights, k):
        captured.append((list(population), list(weights)))
        return [population[0]]

    monkeypatch.setattr(daily_pick.random, "choices", capture)
    assert picker.pick(["alpha", "beta"]) == 0
    assert captured[-1][0] == [0]
    assert captured[-1][1] == pytest.approx([0.35])
    assert path.read_bytes() == original
