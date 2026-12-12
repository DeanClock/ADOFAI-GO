import pytest

from adofai_publisher.compliance import check_draft
from adofai_publisher.models import Draft, LevelInfo, empty_judgements
from adofai_publisher.preflight import (
    PreflightItem,
    build_preflight,
    preflight_counts,
)


def _valid_draft(tmp_path) -> Draft:
    video = tmp_path / "clear.mp4"
    video.write_bytes(b"synthetic")
    judgements = empty_judgements()
    judgements["perfect"] = 100
    return Draft(
        video_path=str(video),
        level=LevelInfo(tuf_id=17776, song="Beneath the Vortex", tilecount=100),
        judgements=judgements,
        feeling_rating="G12",
        title="【冰与火之舞】Beneath the Vortex 通关",
        description="谱面信息与成绩",
        tags=["冰与火之舞", "ADOFAI"],
    )


def _items(draft, *, mode="dual", bili=True, tuf=True, tuf_error=""):
    issues = check_draft(draft, check_video_file=True, publish_mode=mode)
    return build_preflight(
        draft,
        issues,
        publish_mode=mode,
        bili_login=bili,
        tuf_login=tuf,
        tuf_error=tuf_error,
    )


def _by_key(items):
    return {item.key: item for item in items}


def test_valid_dual_draft_has_six_ready_items(tmp_path):
    draft = _valid_draft(tmp_path)
    items = _items(draft)

    assert [item.key for item in items] == [
        "video", "cover", "level", "performance", "copy", "login",
    ]
    assert [item.state for item in items] == ["ok"] * 6
    assert preflight_counts(items) == (0, 0, 6)
    assert "clear.mp4" in _by_key(items)["video"].detail
    assert "Beneath the Vortex" in _by_key(items)["level"].detail
    assert "TUF 17776" in _by_key(items)["level"].detail


def test_empty_draft_exposes_blockers_and_targets():
    items = _by_key(_items(Draft(), bili=None, tuf=None))

    assert items["video"].state == "error"
    assert items["video"].target == "video"
    assert items["level"].state == "error"
    assert items["level"].target == "level"
    assert items["performance"].state == "error"
    assert items["performance"].target == "performance:feeling"
    assert items["copy"].state == "error"
    assert items["copy"].target == "copy:title"
    assert items["login"].state == "warn"
    assert items["login"].target == "login"
    assert items["login"].action == "检查登录"
    assert items["cover"].state == "ok"
    assert "自动生成" in items["cover"].detail


def test_bili_only_skips_tuf_rows_and_tuf_login(tmp_path):
    draft = _valid_draft(tmp_path)
    items = _by_key(_items(draft, mode="bili_only", bili=True, tuf=False))

    assert set(items) == {"video", "cover", "copy", "login"}
    assert items["login"].state == "ok"
    assert "TUF" not in items["login"].detail


def test_login_unknown_failed_and_tuf_error_details():
    draft = Draft()
    unknown = _by_key(_items(draft, bili=None, tuf=None))
    assert unknown["login"].state == "warn"
    assert "尚未检查 B 站" in unknown["login"].detail

    bili_missing = _by_key(_items(draft, bili=False, tuf=False))
    assert bili_missing["login"].state == "error"
    assert "B 站未登录" in bili_missing["login"].detail
    assert bili_missing["login"].action == "重新登录"

    tuf_unknown = _by_key(_items(draft, bili=True, tuf=None))
    assert tuf_unknown["login"].state == "warn"
    assert "TUF 登录态尚未检查" in tuf_unknown["login"].detail

    tuf_missing = _by_key(
        _items(draft, bili=True, tuf=False, tuf_error="TUF 会话检查失败\n请重试")
    )
    assert tuf_missing["login"].state == "error"
    assert "TUF 未登录" in tuf_missing["login"].detail
    assert "TUF 会话检查失败 请重试" in tuf_missing["login"].detail


def test_cover_is_optional_but_invalid_path_is_warning(tmp_path):
    draft = _valid_draft(tmp_path)
    optional = _by_key(_items(draft))
    assert optional["cover"].state == "ok"
    assert optional["cover"].target == ""

    draft.cover_path = str(tmp_path / "missing-cover.png")
    invalid = _by_key(_items(draft))
    assert invalid["cover"].state == "warn"
    assert invalid["cover"].target == "cover"
    assert "16:9" in invalid["cover"].detail


def test_copy_group_reports_warning_without_duplicate_text(tmp_path):
    draft = _valid_draft(tmp_path)
    draft.description = ""
    draft.tags = []
    item = _by_key(_items(draft))["copy"]

    assert item.state == "warn"
    assert item.target == "copy:description"
    assert "简介为空" in item.detail
    assert "标签" in item.detail
    assert item.detail.count("简介为空") == 1


def test_copy_target_tracks_the_first_missing_field(tmp_path):
    draft = _valid_draft(tmp_path)
    draft.tags = []
    item = _by_key(_items(draft))["copy"]
    assert item.state == "warn"
    assert item.target == "copy:tags"


def test_counts_ignore_info():
    items = [
        PreflightItem("a", "A", "error", ""),
        PreflightItem("b", "B", "warn", ""),
        PreflightItem("c", "C", "ok", ""),
        PreflightItem("d", "D", "info", ""),
    ]
    assert preflight_counts(items) == (1, 1, 1)
    assert sum(preflight_counts(items)) == 3
    assert len(items) == 4


def test_unknown_state_is_rejected():
    with pytest.raises(ValueError, match="未知检查状态"):
        PreflightItem("a", "A", "bad", "")
