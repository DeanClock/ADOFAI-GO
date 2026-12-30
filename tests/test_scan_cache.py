import json
import os
import time
import zipfile
from types import SimpleNamespace

import pytest

from adofai_publisher import level_library as library
from adofai_publisher import scan_cache as scan_cache_module
from adofai_publisher.models import LevelInfo
from adofai_publisher.scan_cache import (
    SCAN_CACHE_FORMAT_VERSION,
    SCAN_CACHE_PARSER_VERSION,
    ScanMetadataCache,
    scan_cache_path,
)


def _payload(song="Synthetic Song", angles=(0, 90, 180), actions=None, **settings):
    payload = {
        "angleData": list(angles),
        "settings": {
            "song": song,
            "artist": "Synthetic Artist",
            "author": "Synthetic Charter",
            "difficulty": "Hard",
            "bpm": 120,
            "songDuration": 90000,
            **settings,
        },
    }
    if actions is not None:
        payload["actions"] = actions
    return json.dumps(payload, ensure_ascii=False)


def _write_chart(path, content=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content if content is not None else _payload(), encoding="utf-8")
    return path


def _write_archive(path, members):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as archive:
        for info in members:
            archive.writestr(info, members[info])
    return path


def _fixed_member(name, payload):
    info = zipfile.ZipInfo(name, date_time=(2024, 1, 2, 3, 4, 6))
    info.compress_type = zipfile.ZIP_STORED
    return info, payload


def _write_fixed_archive(path, members):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, payload in members:
            info, content = _fixed_member(name, payload)
            archive.writestr(info, content)
    return path


def _compact_metadata():
    return {
        "song": "Synthetic Song",
        "artist": "Synthetic Artist",
        "author": "Synthetic Charter",
        "difficulty": "Hard",
        "bpm": 120.0,
        "duration_ms": 90000.0,
        "tile_count": 3,
        "midspin_count": 0,
        "auto_tile_count": 0,
        "speed_bpms": [],
    }


def test_scan_reuses_persisted_compact_metadata_without_reparsing(tmp_path, monkeypatch):
    chart = _write_chart(
        tmp_path / "G" / "G12" / "Cache Song" / "level.adofai",
        _payload(
            song="Cache Song",
            angles=(0,) * 8,
            actions=[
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
            ],
        ),
    )
    db = library.LevelLibraryDB(tmp_path / "library.json")
    first = db.scan(tmp_path)

    assert (first.created_count, first.updated_count, first.cached_count) == (1, 0, 0)
    assert first.failed_count == 0
    entry = db.all()[0]
    assert entry["path"] == str(chart)
    assert entry["speed_bpms"] == [90.0, 180.0, 240.0, 270.0]
    expected = {
        "song": entry["song"],
        "artist": entry["artist"],
        "charter": entry["charter"],
        "game_difficulty": entry["game_difficulty"],
        "bpm": entry["bpm"],
        "duration_ms": entry["duration_ms"],
        "tilecount": entry["tilecount"],
        "midspin_count": entry["midspin_count"],
        "auto_tile_count": entry["auto_tile_count"],
        "playable_hits": entry["playable_hits"],
        "speed_bpms": list(entry["speed_bpms"]),
    }
    db.save()

    cache_file = scan_cache_path(db.path)
    raw = json.loads(cache_file.read_text(encoding="utf-8"))
    assert raw["format_version"] == SCAN_CACHE_FORMAT_VERSION
    assert raw["parser_version"] == SCAN_CACHE_PARSER_VERSION
    assert raw["schema_version"] == library.LIBRARY_SCHEMA_VERSION
    records = list(raw["entries"].values())
    assert len(records) == 1
    assert records[0]["identity"] == list(library._copy_snapshot(chart))
    reduced = records[0]["members"]["level.adofai"]["metadata"]
    assert set(reduced) == {
        "song", "artist", "author", "difficulty", "bpm", "duration_ms",
        "tile_count", "midspin_count", "auto_tile_count", "speed_bpms",
    }
    assert "actions" not in reduced
    assert "event_summary" not in reduced
    assert "raw" not in reduced

    def fail_parse(*args, **kwargs):
        raise AssertionError("缓存命中时不应再次解析")

    monkeypatch.setattr(library, "parse_ard", fail_parse)
    monkeypatch.setattr(library, "parse_chart_member", fail_parse)
    reloaded = library.LevelLibraryDB(db.path)
    second = reloaded.scan(tmp_path)

    assert (second.created_count, second.updated_count, second.cached_count) == (0, 1, 1)
    assert second.failed_count == 0
    cached = reloaded.all()[0]
    assert {key: cached[key] for key in expected} == expected
    assert cached["category"] == "G"
    assert cached["band"] == "G12"
    assert cached["collection"] == ""


def test_force_rescan_ignores_cache_and_refreshes_it(tmp_path, monkeypatch):
    chart = _write_chart(tmp_path / "P" / "P1" / "Force" / "level.adofai")
    db = library.LevelLibraryDB(tmp_path / "library.json")
    db.scan(tmp_path)
    db.save()

    calls = []
    original_ard = library.parse_ard
    original_member = library.parse_chart_member

    def tracked_ard(*args, **kwargs):
        calls.append(("ard", args[0]))
        return original_ard(*args, **kwargs)

    def tracked_member(*args, **kwargs):
        calls.append(("member", args[1] if len(args) > 1 else kwargs.get("member", "")))
        return original_member(*args, **kwargs)

    monkeypatch.setattr(library, "parse_ard", tracked_ard)
    monkeypatch.setattr(library, "parse_chart_member", tracked_member)
    reloaded = library.LevelLibraryDB(db.path)
    forced = reloaded.scan(tmp_path, force_rescan=True)

    assert forced.cached_count == 0
    assert (forced.created_count, forced.updated_count) == (0, 1)
    assert calls == [("member", "level.adofai")]
    assert reloaded.all()[0]["path"] == str(chart)

    calls.clear()
    cached = reloaded.scan(tmp_path)
    assert cached.cached_count == 1
    assert cached.updated_count == 1
    assert calls == []


def test_cache_identity_requires_all_five_nanosecond_fields(tmp_path):
    cache = ScanMetadataCache(tmp_path / "cache.json", schema_version=library.LIBRARY_SCHEMA_VERSION)
    identity = (11, 22, 333, 4444444444, 5555555555)
    cache.store("synthetic-source", identity, "level.adofai", _compact_metadata())

    hit = cache.lookup("synthetic-source", identity, "level.adofai")
    assert hit is not None
    assert hit[0] == "level.adofai"
    assert hit[1] == _compact_metadata()

    for index in range(len(identity)):
        changed = list(identity)
        changed[index] += 1
        assert cache.lookup("synthetic-source", tuple(changed), "level.adofai") is None
    assert cache.lookup("other-source", identity, "level.adofai") is None
    assert cache.lookup("synthetic-source", identity, "other.adofai") is None


def test_changed_file_size_time_and_identity_invalidate_cache(tmp_path):
    folder = tmp_path / "Unranked" / "Changing"
    chart = _write_chart(folder / "level.adofai", _payload(song="Song AAA"))
    db = library.LevelLibraryDB(tmp_path / "library.json")
    db.scan(tmp_path)
    db.save()
    original_stat = chart.stat()

    chart.write_text(_payload(song="Song BBB Changed"), encoding="utf-8")
    assert chart.stat().st_size != original_stat.st_size
    reloaded = library.LevelLibraryDB(db.path)
    changed = reloaded.scan(tmp_path)
    assert changed.cached_count == 0
    assert changed.updated_count == 1
    assert reloaded.all()[0]["song"] == "Song BBB Changed"
    assert reloaded.scan(tmp_path).cached_count == 1

    current_stat = chart.stat()
    os.utime(chart, ns=(current_stat.st_atime_ns, current_stat.st_mtime_ns + 2_000_000))
    touched = reloaded.scan(tmp_path)
    assert touched.cached_count == 0
    assert touched.updated_count == 1
    assert reloaded.all()[0]["song"] == "Song BBB Changed"
    assert reloaded.scan(tmp_path).cached_count == 1

    replacement = tmp_path / "replacement.adofai"
    time.sleep(0.03)
    replacement.write_text(_payload(song="Song CCC Changed"), encoding="utf-8")
    os.utime(replacement, ns=(current_stat.st_atime_ns, current_stat.st_mtime_ns + 2_000_000))
    os.replace(replacement, chart)
    assert chart.stat().st_size == current_stat.st_size
    assert chart.stat().st_mtime_ns == current_stat.st_mtime_ns + 2_000_000
    replaced = reloaded.scan(tmp_path)
    assert replaced.cached_count == 0
    assert replaced.updated_count == 1
    assert replaced.failed_count == 0
    assert reloaded.all()[0]["song"] == "Song CCC Changed"


def test_failed_parse_is_retried_and_retry_scan_bypasses_cache(tmp_path, monkeypatch):
    folder = tmp_path / "Unranked" / "Broken"
    chart = _write_chart(folder / "level.adofai", "{broken")
    db = library.LevelLibraryDB(tmp_path / "library.json")
    calls = []
    original_ard = library.parse_ard
    original_member = library.parse_chart_member

    def tracked_ard(*args, **kwargs):
        calls.append("ard")
        return original_ard(*args, **kwargs)

    def tracked_member(*args, **kwargs):
        calls.append("member")
        return original_member(*args, **kwargs)

    monkeypatch.setattr(library, "parse_ard", tracked_ard)
    monkeypatch.setattr(library, "parse_chart_member", tracked_member)
    first = db.scan(tmp_path)
    assert (first.failed_count, first.cached_count) == (1, 0)
    assert calls == ["ard"]
    assert not scan_cache_path(db.path).exists()

    second = db.scan(tmp_path)
    assert (second.failed_count, second.cached_count) == (1, 0)
    assert calls == ["ard", "member"]
    assert not scan_cache_path(db.path).exists()

    chart.write_text(_payload(song="Fixed Song", angles=(0, 90)), encoding="utf-8")
    calls.clear()
    retried = db.scan(tmp_path, retry_paths=[str(chart)])
    assert (retried.failed_count, retried.cached_count, retried.updated_count) == (0, 0, 1)
    assert calls == ["member"]
    assert db.all()[0]["parse_error"] == ""
    assert db.all()[0]["song"] == "Fixed Song"

    assert db.scan(tmp_path).cached_count == 1
    calls.clear()
    retry_again = db.scan(tmp_path, retry_paths=[str(chart)])
    assert retry_again.cached_count == 0
    assert calls == ["member"]
    assert retry_again.updated_count == 1


def test_archive_cache_matches_actual_member_and_never_crosses_variants(tmp_path, monkeypatch):
    archive = tmp_path / "Unranked" / "Variants.zip"
    _write_archive(
        archive,
        {
            "level.adofai": _payload(song="Full Song", angles=(0, 90)),
            "level nerf.adofai": _payload(song="Nerf Song", angles=(0,)),
        },
    )
    db = library.LevelLibraryDB(tmp_path / "library.json")
    first = db.scan(tmp_path)
    assert (first.created_count, first.cached_count) == (1, 0)
    entry = db.all()[0]
    assert (entry["variant"], entry["song"], entry["tilecount"]) == ("level.adofai", "Full Song", 2)
    db.save()

    calls = []
    original_member = library.parse_chart_member

    def tracked_member(*args, **kwargs):
        calls.append((args[1] if len(args) > 1 else kwargs.get("member", "")))
        return original_member(*args, **kwargs)

    monkeypatch.setattr(
        library,
        "parse_chart_member",
        tracked_member,
    )
    reloaded = library.LevelLibraryDB(db.path)
    second = reloaded.scan(tmp_path)
    assert (second.cached_count, second.updated_count) == (1, 1)
    assert calls == []
    assert reloaded.all()[0]["variant"] == "level.adofai"

    key = reloaded.all()[0]["key"]
    reloaded.set_variant(key, "level nerf.adofai")
    calls.clear()
    third = reloaded.scan(tmp_path)
    assert third.cached_count == 0
    assert calls == ["level nerf.adofai"]
    assert reloaded.get(key)["variant"] == "level nerf.adofai"
    assert reloaded.get(key)["song"] == "Nerf Song"
    assert reloaded.get(key)["tilecount"] == 1

    calls.clear()
    fourth = reloaded.scan(tmp_path)
    assert fourth.cached_count == 1
    assert calls == []
    assert reloaded.get(key)["variant"] == "level nerf.adofai"


def test_replaced_archive_with_same_size_and_mtime_is_not_reused(tmp_path):
    root = tmp_path / "levels"
    archive = _write_fixed_archive(
        root / "Unranked" / "Same Size.zip",
        [("level.adofai", _payload(song="Zip Song AAA", angles=(0, 90)))],
    )
    db = library.LevelLibraryDB(tmp_path / "library.json")
    db.scan(root)
    db.save()
    old_stat = archive.stat()
    old_song = db.all()[0]["song"]

    replacement = tmp_path / "replacement.zip"
    _write_fixed_archive(
        replacement,
        [("level.adofai", _payload(song="Zip Song BBB", angles=(0, 90)))],
    )
    assert replacement.stat().st_size == old_stat.st_size
    os.utime(replacement, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
    time.sleep(0.03)
    os.replace(replacement, archive)
    assert archive.stat().st_size == old_stat.st_size
    assert archive.stat().st_mtime_ns == old_stat.st_mtime_ns

    reloaded = library.LevelLibraryDB(db.path)
    changed = reloaded.scan(root)
    assert changed.cached_count == 0
    assert changed.updated_count == 1
    assert reloaded.all()[0]["song"] != old_song
    assert reloaded.all()[0]["song"] == "Zip Song BBB"


@pytest.mark.parametrize("field", ["parser_version", "format_version"])
def test_cache_version_mismatch_invalidates_entries(tmp_path, monkeypatch, field):
    chart = _write_chart(tmp_path / "Unranked" / "Versioned" / "level.adofai")
    db = library.LevelLibraryDB(tmp_path / "library.json")
    db.scan(tmp_path)
    db.save()
    cache_file = scan_cache_path(db.path)
    raw = json.loads(cache_file.read_text(encoding="utf-8"))
    raw[field] += 1
    cache_file.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")

    calls = []
    original_member = library.parse_chart_member

    def tracked_member(*args, **kwargs):
        calls.append(args[1] if len(args) > 1 else kwargs.get("member", ""))
        return original_member(*args, **kwargs)

    monkeypatch.setattr(library, "parse_chart_member", tracked_member)
    reloaded = library.LevelLibraryDB(db.path)
    result = reloaded.scan(tmp_path)
    assert result.cached_count == 0
    assert result.updated_count == 1
    assert calls == ["level.adofai"]
    rewritten = json.loads(cache_file.read_text(encoding="utf-8"))
    assert rewritten["format_version"] == SCAN_CACHE_FORMAT_VERSION
    assert rewritten["parser_version"] == SCAN_CACHE_PARSER_VERSION
    assert reloaded.all()[0]["path"] == str(chart)


def test_corrupt_cache_is_ignored_without_breaking_scan(tmp_path):
    _write_chart(tmp_path / "Unranked" / "Corrupt" / "level.adofai")
    db = library.LevelLibraryDB(tmp_path / "library.json")
    db.scan(tmp_path)
    db.save()
    cache_file = scan_cache_path(db.path)
    cache_file.write_text("{not json", encoding="utf-8")

    reloaded = library.LevelLibraryDB(db.path)
    result = reloaded.scan(tmp_path)
    assert result.cached_count == 0
    assert result.updated_count == 1
    assert result.failed_count == 0
    assert cache_file.read_text(encoding="utf-8") == "{not json"


def test_auto_extract_preparation_bypasses_cached_archive_metadata(tmp_path, monkeypatch):
    root = tmp_path / "levels"
    archive = _write_fixed_archive(
        root / "Unranked" / "Extracted.zip",
        [("level.adofai", _payload(song="Original Zip", angles=(0, 90)))],
    )
    prepared_main = _write_chart(
        tmp_path / "prepared" / "level.adofai",
        _payload(song="Extracted Song", angles=(0, 90, 180)),
    )
    db = library.LevelLibraryDB(tmp_path / "library.json")
    first = db.scan(root)
    assert (first.created_count, first.cached_count) == (1, 0)
    assert db.all()[0]["song"] == "Original Zip"

    calls = []
    original_ard = library.parse_ard

    def tracked_ard(*args, **kwargs):
        calls.append(args[0])
        return original_ard(*args, **kwargs)

    monkeypatch.setattr(library, "parse_ard", tracked_ard)
    prepared = SimpleNamespace(main_path=prepared_main, member="level.adofai")
    result = db.scan(root, archive_prepare=lambda _archive: prepared)
    assert result.cached_count == 0
    assert calls == [str(prepared_main)]
    assert result.updated_count == 1
    assert db.get("file:" + str(archive).lower())["song"] == "Extracted Song"
    raw = json.loads(scan_cache_path(db.path).read_text(encoding="utf-8"))
    assert raw["entries"] == {}


def test_auto_extract_mode_still_caches_regular_charts(tmp_path, monkeypatch):
    root = tmp_path / "levels"
    _write_chart(root / "P" / "P1" / "Regular" / "level.adofai")
    db = library.LevelLibraryDB(tmp_path / "library.json")
    prepared_calls = []

    def prepare(_archive):
        prepared_calls.append(1)
        raise AssertionError("没有压缩包时不应调用自动解压")

    first = db.scan(root, archive_prepare=prepare)
    assert (first.created_count, first.cached_count) == (1, 0)
    assert prepared_calls == []

    def fail_parse(*args, **kwargs):
        raise AssertionError("自动解压模式下普通谱面也应复用缓存")

    monkeypatch.setattr(library, "parse_ard", fail_parse)
    monkeypatch.setattr(library, "parse_chart_member", fail_parse)
    second = db.scan(root, archive_prepare=prepare)
    assert (second.updated_count, second.cached_count) == (1, 1)
    assert prepared_calls == []


def test_existing_non_cache_file_is_never_overwritten(tmp_path):
    _write_chart(tmp_path / "Unranked" / "Keep" / "level.adofai")
    library_path = tmp_path / "library.json"
    cache_file = scan_cache_path(library_path)
    sentinel = b"user-owned file, not a scan cache"
    cache_file.write_bytes(sentinel)

    db = library.LevelLibraryDB(library_path)
    result = db.scan(tmp_path)
    assert (result.created_count, result.failed_count) == (1, 0)
    assert cache_file.read_bytes() == sentinel


def test_cache_write_respects_size_limit(tmp_path, monkeypatch):
    _write_chart(tmp_path / "Unranked" / "Oversize" / "level.adofai")
    library_path = tmp_path / "library.json"
    cache_file = scan_cache_path(library_path)
    monkeypatch.setattr(scan_cache_module, "MAX_SCAN_CACHE_BYTES", 128)

    db = library.LevelLibraryDB(library_path)
    result = db.scan(tmp_path)
    assert (result.created_count, result.failed_count) == (1, 0)
    assert not cache_file.exists()


@pytest.mark.parametrize(
    "metadata_patch",
    [
        '{"bpm": 1e1000000, "duration_ms": 90000.0, "tile_count": 3, '
        '"midspin_count": 0, "auto_tile_count": 0, "speed_bpms": [], '
        '"song": "Corrupt", "artist": "Artist", "author": "Charter", '
        '"difficulty": "Hard"}',
        '{"bpm": 120.0, "duration_ms": 90000.0, "tile_count": 3, '
        '"midspin_count": 0, "auto_tile_count": 0, '
        '"speed_bpms": [1e1000000], "song": "Corrupt", "artist": "Artist", '
        '"author": "Charter", "difficulty": "Hard"}',
    ],
)
def test_corrupt_numeric_cache_entries_do_not_block_scan(tmp_path, metadata_patch):
    _write_chart(tmp_path / "Unranked" / "Numbers" / "level.adofai")
    library_path = tmp_path / "library.json"
    cache_file = scan_cache_path(library_path)
    expected_key = library._normalize_location(
        tmp_path / "Unranked" / "Numbers" / "level.adofai"
    )
    cache_file.write_text(
        '{"format_version":1,"parser_version":1,"schema_version":'
        + str(library.LIBRARY_SCHEMA_VERSION)
        + ',"entries":{"corrupt":{"identity":[1,2,3,4,5],"members":'
        + '{"level.adofai":{"default":false,"metadata":'
        + metadata_patch
        + "}}}}}",
        encoding="utf-8",
    )

    db = library.LevelLibraryDB(library_path)
    result = db.scan(tmp_path)
    assert result.cached_count == 0
    assert (result.created_count, result.updated_count) == (1, 0)
    assert result.failed_count == 0
    rewritten = json.loads(cache_file.read_text(encoding="utf-8"))
    assert "corrupt" not in rewritten["entries"]
    assert expected_key in rewritten["entries"]


def test_corrupt_huge_integer_cache_is_preserved_and_skipped(tmp_path):
    _write_chart(tmp_path / "Unranked" / "Huge" / "level.adofai")
    library_path = tmp_path / "library.json"
    cache_file = scan_cache_path(library_path)
    corrupt = (
        '{"format_version":1,"parser_version":1,"schema_version":'
        + str(library.LIBRARY_SCHEMA_VERSION)
        + ',"entries":{"broken":{"identity":[1,2,3,4,'
        + ("9" * 5000)
        + ']}}}'
    ).encode("utf-8")
    cache_file.write_bytes(corrupt)

    db = library.LevelLibraryDB(library_path)
    result = db.scan(tmp_path)
    assert (result.created_count, result.failed_count, result.cached_count) == (1, 0, 0)
    assert cache_file.read_bytes() == corrupt


def test_cached_rescan_preserves_bound_personal_data_and_path_derivation(tmp_path, monkeypatch):
    folder = tmp_path / "P" / "P10" / "Song (12345)"
    chart = _write_chart(
        folder / "level.adofai",
        _payload(song="Local Song", angles=(0, 90, 999, 0), bpm=180, songDuration=90000),
    )
    db = library.LevelLibraryDB(tmp_path / "library.json")
    first = db.scan(folder)
    assert (first.created_count, first.cached_count) == (1, 0)
    entry = db.all()[0]
    key = db.bind_tuf(
        entry["key"],
        LevelInfo(
            tuf_id=12345,
            song="TUF Song",
            artist="TUF Artist",
            charter="TUF Charter",
            difficulty="P10",
            base_score=12.5,
            tags=[{"id": 1, "name": "tech"}],
            likes=99,
        ),
    )["key"]
    db.save()
    db.edit_personal([key], "star")
    db.edit_personal([], "create", "合成收藏夹")
    db.edit_personal([key], "add", "合成收藏夹")
    db.edit_personal([key], "note", "合成备注")

    def fail_parse(*args, **kwargs):
        raise AssertionError("缓存命中时不应再次解析")

    monkeypatch.setattr(library, "parse_ard", fail_parse)
    monkeypatch.setattr(library, "parse_chart_member", fail_parse)
    db.scan(tmp_path)

    kept = db.get(key)
    assert kept is not None
    assert kept["path"] == str(chart)
    assert kept["folder"] == str(folder)
    assert kept["tuf_bound"] is True
    assert (kept["tuf_id"], kept["song"], kept["artist"], kept["charter"]) == (
        12345, "TUF Song", "TUF Artist", "TUF Charter",
    )
    assert (kept["base_score"], kept["likes"], kept["tags"]) == (
        12.5, 99, [{"id": 1, "name": "tech"}],
    )
    assert (kept["tilecount"], kept["midspin_count"], kept["playable_hits"]) == (4, 1, 3)
    assert kept["bpm"] == 180
    assert kept["duration_ms"] == 90000
    assert (kept["category"], kept["band"]) == ("P", "P10")
    assert kept["starred"] is True
    assert kept["favorite_folders"] == ["合成收藏夹"]
    assert kept["personal_note"] == "合成备注"


def test_scan_cache_write_failure_does_not_fail_scan(tmp_path):
    _write_chart(tmp_path / "Unranked" / "Write Failure" / "level.adofai")
    cache_file = tmp_path / "library.json.scan-cache.json"
    cache_file.mkdir()
    db = library.LevelLibraryDB(tmp_path / "library.json")
    result = db.scan(tmp_path)
    assert result.created_count == 1
    assert result.failed_count == 0
    assert result.cached_count == 0
