from adofai_publisher.continuation import build_continuations
from adofai_publisher.download_tasks import (
    STATUS_CANCELLED,
    STATUS_CANCELLING,
    STATUS_COMPLETED,
    STATUS_DOWNLOADING,
    STATUS_EXTRACTING,
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_RUNNING,
    DownloadTask,
)
from adofai_publisher.models import Draft, LevelInfo
from adofai_publisher.wizard_state import draft_to_record


def _draft(**values):
    return Draft(**values)


def _record(record_id, *, status="draft", **values):
    created_at = values.pop("created_at", "2026-12-01T12:00:00")
    updated_at = values.pop("updated_at", "")
    draft = _draft(status=status, **values)
    record = draft_to_record(draft, "100%")
    record.update({"id": record_id, "created_at": created_at, "updated_at": updated_at})
    return record


def _task(task_id, status, *, title=None, **values):
    task = DownloadTask(
        level=LevelInfo(tuf_id=100, song=title or task_id, difficulty="G3"),
        task_id=task_id,
        status=status,
        **values,
    )
    return task


def test_empty_sources_produce_no_continuations():
    assert build_continuations(Draft(), [], []) == []


def test_current_nonempty_draft_is_first_and_has_only_a_source_id():
    draft = _draft(title="当前草稿", video_path="synthetic.mp4")
    same_history_record = _record(
        "history-1", title="当前草稿", video_path="synthetic.mp4"
    )
    separate_record = _record("history-2", title="旧草稿", video_path="old.mp4")
    download = _task("download-1", STATUS_PENDING)

    items = build_continuations(
        draft,
        [same_history_record, separate_record],
        [download],
        current_history_id="history-1",
    )

    assert [item.kind for item in items] == ["draft", "download", "submission"]
    assert items[0].title == "当前草稿"
    assert items[0].record_id == "history-1"
    assert items[0].task_id == ""
    assert "核对 B 站稿件管理" in items[0].detail
    assert items[1].task_id == "download-1"
    assert items[1].record_id == ""
    assert items[2].record_id == "history-2"
    assert items[2].task_id == ""


def test_current_draft_and_history_dedupe_by_full_signature_without_id():
    draft = _draft(
        title="同一投稿",
        video_path="synthetic.mp4",
        description="合成简介",
        tags=["合成标签"],
        level=LevelInfo(tuf_id=123, song="合成谱面", difficulty="G4"),
    )
    exact_record = _record(
        "exact",
        title="同一投稿",
        video_path="synthetic.mp4",
        description="合成简介",
        tags=["合成标签"],
        level=draft.level,
    )
    same_tuf_only = _record(
        "same-tuf-only",
        level=LevelInfo(tuf_id=123),
    )

    items = build_continuations(draft, [exact_record, same_tuf_only], [])

    assert [item.record_id for item in items] == ["", "same-tuf-only"]


def test_unfinished_submission_states_and_neutral_no_bvid_guidance():
    records = [
        _record("draft", status="draft", title="无 BV 草稿"),
        _record("failed", status="failed", title="失败且无 BV"),
        _record("bili", status="bili_uploaded", title="已上 B 站", bvid="BV1synthetic"),
        _record(
            "pending-review",
            status="submitted",
            title="待审核",
            bvid="BV2synthetic",
            tuf_record_id="12345",
            review_status="pending",
        ),
        _record(
            "unknown-review",
            status="submitted",
            title="未知审核状态",
            bvid="BV3synthetic",
            tuf_record_id="12346",
            review_status="unknown-from-server",
        ),
        _record(
            "declined-review",
            status="submitted",
            title="未通过",
            bvid="BV4synthetic",
            tuf_record_id="12347",
            review_status="declined",
        ),
        _record(
            "approved-review",
            status="submitted",
            title="已通过",
            bvid="BV5synthetic",
            tuf_record_id="12348",
            review_status="approved",
        ),
        _record("bili-only", status="bili_only", title="仅 B 站", bvid="BV6synthetic"),
        _record("unknown-status", status="unexpected", title="未知状态"),
    ]

    items = build_continuations(None, records, [])
    by_id = {item.record_id: item for item in items}

    assert set(by_id) == {
        "draft",
        "failed",
        "bili",
        "pending-review",
        "unknown-review",
        "declined-review",
    }
    assert "核对 B 站稿件管理" in by_id["draft"].detail
    assert "核对 B 站稿件管理" in by_id["failed"].detail
    assert by_id["bili"].detail.startswith("已拿到 BV 号")
    assert by_id["pending-review"].status == "待审核"
    assert "同步一次审核状态" in by_id["unknown-review"].detail
    assert "未通过" in by_id["declined-review"].status


def test_failed_submission_with_bvid_uses_existing_progress_guidance():
    record = _record(
        "failed-with-bv",
        status="failed",
        title="B 站已确认",
        bvid="BV1synthetic",
    )

    [item] = build_continuations(None, [record], [])

    assert item.detail.startswith("已拿到 BV 号")
    assert "核对 B 站稿件管理" not in item.detail


def test_current_bili_only_submission_is_not_a_continuation():
    draft = _draft(
        status="bili_only",
        bvid="BV1synthetic",
        title="已完成仅 B 站投稿",
    )

    assert build_continuations(draft, [], []) == []


def test_download_entries_cover_resumable_and_active_states_but_not_completed():
    statuses = (
        STATUS_PENDING,
        STATUS_RUNNING,
        STATUS_DOWNLOADING,
        STATUS_EXTRACTING,
        STATUS_CANCELLING,
        STATUS_FAILED,
        STATUS_CANCELLED,
        STATUS_COMPLETED,
    )
    tasks = [_task(f"task-{status}", status, created_at="2026-12-01T12:00:00") for status in statuses]

    items = build_continuations(None, [], tasks)

    assert {item.task_id for item in items} == {f"task-{status}" for status in statuses[:-1]}
    assert all(item.kind == "download" and item.record_id == "" for item in items)
    failed = next(item for item in items if item.task_id == f"task-{STATUS_FAILED}")
    cancelled = next(item for item in items if item.task_id == f"task-{STATUS_CANCELLED}")
    pending = next(item for item in items if item.task_id == f"task-{STATUS_PENDING}")
    assert "再决定是否重试" in failed.detail
    assert "可选择是否重试" in cancelled.detail
    assert "明确选择继续下载" in pending.detail


def test_other_entries_are_sorted_by_timestamp_after_current_draft():
    current = _draft(title="当前", video_path="current.mp4")
    old_record = _record(
        "old", title="旧投稿", video_path="old.mp4", created_at="2026-11-01T00:00:00"
    )
    newer_task = _task("newer", STATUS_PENDING, created_at="2026-12-10T00:00:00")

    items = build_continuations(current, [old_record], [newer_task])

    assert [item.kind for item in items] == ["draft", "download", "submission"]



def test_dismissed_record_identity_survives_current_draft_loading():
    draft = Draft(title="合成已保存草稿", video_path="synthetic.mp4")
    record = _record("saved", title=draft.title, video_path=draft.video_path)
    [history] = build_continuations(None, [record], [])
    for history_id in ("", "saved"):
        assert build_continuations(draft, [record], [], current_history_id=history_id,
                                   dismissed_keys=[history.key]) == []


def test_unsaved_draft_fingerprint_is_stable_and_new_content_is_not_hidden():
    draft = Draft(title="第一份草稿", chart_path="synthetic.adofai")
    [first] = build_continuations(draft, [], [])
    assert first.key != "draft:current"
    assert build_continuations(Draft(title=draft.title, chart_path=draft.chart_path), [], [],
                               dismissed_keys=[first.key]) == []
    assert build_continuations(Draft(title="第二份草稿"), [], [], dismissed_keys=[first.key])
    assert build_continuations(Draft(title=draft.title, chart_path="other.adofai"), [], [],
                               dismissed_keys=[first.key])


def test_dismissal_never_hides_pending_or_active_download():
    for status in (STATUS_PENDING, STATUS_RUNNING, STATUS_DOWNLOADING, STATUS_EXTRACTING, STATUS_CANCELLING):
        assert build_continuations(None, [], [_task("safe", status)], dismissed_keys=["download:safe"])
    assert build_continuations(None, [], [_task("safe", STATUS_CANCELLED)], dismissed_keys=["download:safe"]) == []
