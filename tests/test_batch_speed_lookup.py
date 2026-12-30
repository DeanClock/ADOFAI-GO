import json

import pytest

from adofai_publisher import workers
from adofai_publisher.batch_match import classify_candidates
from adofai_publisher.chart_analyzer import analyze_chart
from adofai_publisher.level_library import LevelLibraryDB
from adofai_publisher.models import LevelInfo


def _entry(**extra):
    return dict(key="a", song="Synthetic", name="Synthetic", bpm=120, tilecount=4,
                midspin_count=0, auto_tile_count=0, playable_hits=4,
                numeric_ready=True, **extra)


def _hit(num, bpm, auto=0):
    return LevelInfo.from_tuf(dict(id=num, song="Synthetic", bpm=bpm, tilecount=4,
                                   midspinCount=0, autoTileCount=auto))


def _run(monkeypatch, entry, replies):
    calls = []

    class Fake:
        def search(self, query, **kwargs):
            calls.append(query)
            result = replies.get(query, [])
            if isinstance(result, Exception):
                raise result
            return result

    monkeypatch.setattr(workers, "LevelLookup", Fake)
    job = workers.BatchLevelLookupWorker([entry])
    rows = []
    job.progress.connect(lambda k, data: rows.append([LevelInfo.from_dict(d) for d in data]))
    job.run()
    assert job.outcome == {"kind": "finished", "count": 1}
    assert len(rows) == 1
    return calls, rows[0], job.row_meta["a"]


def test_scan_speed_bpms_update_and_clear(tmp_path):
    root = tmp_path / "charts"
    root.mkdir()
    chart = root / "level.adofai"
    data = dict(settings=dict(song="Synthetic", bpm=120), angleData=[0]*4,
                actions=[dict(eventType="SetSpeed", floor=2, speedType="Multiplier", bpmMultiplier=2)])
    db = LevelLibraryDB(tmp_path / "db.json")
    for expected in ([240], []):
        chart.write_text(json.dumps(data), encoding="utf-8")
        db.scan(root)
        db.save()
        db = LevelLibraryDB(db.path)
        assert db.all()[0].get("speed_bpms", []) == expected
        data["actions"] = []


def test_speed_hit_survives_unrelated_candidates_without_auto_check(monkeypatch):
    entry = _entry(speed_bpms=[120, 240, 240.00001, None, -1, True])
    calls, levels, meta = _run(monkeypatch, entry, {
        "bpm=120, tilecount=4": [_hit(i, 120, 1) for i in range(1, 11)],
        "bpm=240, tilecount=4": [_hit(20, 240), _hit(20, 240)],
    })
    assert calls.count("bpm=240, tilecount=4") == 1
    assert sum(level.tuf_id == 20 for level in levels) == 1
    assert "变速" in meta["sources"]["20"] and not meta["error"]
    match = classify_candidates(entry, levels)
    assert match.candidates[0].level.tuf_id == 20
    assert not match.auto_check and match.selected is None


def test_speed_evidence_follows_active_variant_and_binding(tmp_path):
    root = tmp_path / "charts"
    folder = root / "Synthetic"
    folder.mkdir(parents=True)
    chart = folder / "level.adofai"
    speed = folder / "extra.adofai"
    data = dict(settings=dict(song="Synthetic", bpm=120), angleData=[0]*120, actions=[])
    chart.write_text(json.dumps(data), encoding="utf-8")
    data["actions"] = [
        dict(floor=80, eventType="SetSpeed", speedType="Multiplier",
             beatsPerMinute=100, bpmMultiplier=0.75),
        dict(floor=40, eventType="SetSpeed", speedType="Bpm",
             beatsPerMinute=240, bpmMultiplier=3),
    ]
    speed.write_text(json.dumps(data), encoding="utf-8")
    analysis = analyze_chart(speed)
    assert analysis.chart_duration_ms == pytest.approx(130000 / 3)
    assert analysis.hits_per_second == pytest.approx(360 / 130)
    assert (analysis.speed_min, analysis.speed_max) == (1, 2)
    db = LevelLibraryDB(tmp_path / "db.json")
    db.scan(root)
    original, = [dict(row) for row in db.all()]
    assert not original.get("speed_bpms")
    alternate = dict(db.set_variant(original["key"], "extra.adofai"))
    assert alternate["speed_bpms"] == [240, 180]
    bound = db.bind_tuf(alternate["key"], _hit(7, 240))
    db.scan(root)
    unbound = db.unbind_tuf(bound["key"])
    assert unbound["speed_bpms"] == [240, 180]
    assert db.set_variant(unbound["key"], "level.adofai")["speed_bpms"] == []
    assert not db._merged_entry(original, alternate).get("speed_bpms")


def test_speed_budget_and_base_priority(monkeypatch):
    entry = _entry(speed_bpms=list(range(121, 185)))
    calls, _, _ = _run(monkeypatch, entry, {})
    assert "bpm=184, tilecount=4" in calls
    assert len(calls) <= 6
    calls, levels, meta = _run(monkeypatch, entry, {"bpm=120, tilecount=4": [_hit(1, 120)]})
    assert calls == ["bpm=120, tilecount=4"]
    assert classify_candidates(entry, levels).auto_check
    assert "物量" in meta["sources"]["1"]


def test_unrepresentable_candidate_bpm_cannot_be_selected():
    match = classify_candidates(_entry(), [_hit(1, 1e307)])
    assert not match.auto_check
    assert match.candidates[0].check.missing == ("BPM",)


def test_retry_does_not_override_explicit_opt_out():
    from PySide6.QtWidgets import QApplication
    from adofai_publisher.ui.batch_bind import BatchBindDialog

    app = QApplication.instance() or QApplication([])
    dialog = BatchBindDialog([_entry()])
    try:
        hit = _hit(3, 120).to_dict()
        dialog.set_row_results("a", [hit], {"error": "网络异常"})
        dialog._select_candidate(0, None)
        dialog.retry_button.click()
        dialog.set_row_results("a", [hit])
        dialog.set_search_finished(1)
        assert dialog.selected_bindings() == []
        assert "不绑定" in dialog.table.item(0, 3).text()
    finally:
        dialog.close()
        dialog.deleteLater()
        app.processEvents()


@pytest.mark.parametrize("partial", [False, True])
def test_failure_is_not_empty_and_keeps_partial_hits(monkeypatch, partial):
    replies = {"bpm=120, tilecount=4": RuntimeError("sensitive")}
    if partial:
        replies["bpm=120"] = [_hit(1, 120)]
    _, levels, meta = _run(monkeypatch, _entry(), replies)
    assert bool(levels) is partial
    assert meta["error"] and "sensitive" not in meta["error"]
    assert not _run(monkeypatch, _entry(), {})[2]["error"]
