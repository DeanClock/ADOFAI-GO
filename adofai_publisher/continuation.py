"""纯逻辑的首页续办条目投影；不访问文件、网络或持久化。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
import hashlib
import json
from typing import Any

from .download_tasks import (
    ACTIVE_STATUSES,
    STATUS_CANCELLED,
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_LABELS,
    STATUS_PENDING,
    DownloadTask,
)
from .models import Draft
from .publish_progress import publish_progress
from .submission_status import is_tuf_submitted, needs_bvid
from .tuf_review import normalize_review_status


@dataclass(frozen=True)
class ContinuationItem:
    """首页续办列表的一行。只保存来源 ID，不持有投稿记录或任务对象。"""

    kind: str
    key: str
    title: str
    status: str
    detail: str
    record_id: str = ""
    task_id: str = ""
    download_status: str = ""


_CONTINUABLE_RECORD_STATUSES = frozenset({"draft", "failed", "bili_uploaded"})
_DOWNLOAD_STATUSES = frozenset(
    {
        STATUS_PENDING,
        *ACTIVE_STATUSES,
        STATUS_FAILED,
        STATUS_CANCELLED,
    }
)


def _text(value: Any) -> str:
    return str(value or "").strip()


def _level_values(draft: Draft) -> tuple[Any, ...]:
    level = draft.level
    if level is None:
        return (None, "", "", "", "", None, None, None, 0, None, "")
    return (
        level.tuf_id,
        _text(level.song),
        _text(level.artist),
        _text(level.charter),
        _text(level.difficulty),
        level.bpm,
        level.duration_ms,
        level.tilecount,
        level.auto_tile_count,
        level.base_score,
        _text(level.video_link),
    )


def _freeze(value: Any) -> Any:
    """将常见的草稿值变成可比较、稳定的纯 Python 结构。"""
    if isinstance(value, dict):
        return tuple(sorted((str(key), _freeze(item)) for key, item in value.items()))
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    if isinstance(value, set):
        return tuple(sorted(_freeze(item) for item in value))
    return value


def _draft_signature(draft: Draft) -> tuple[Any, ...]:
    return (
        _text(draft.video_path),
        _text(draft.cover_path),
        _text(draft.cover_path_43),
        _text(draft.title),
        _text(draft.description),
        tuple(_text(tag) for tag in draft.tags),
        _text(draft.bvid),
        _text(draft.tuf_record_id),
        _level_values(draft),
        _freeze(draft.judgements),
        draft.speed,
        _text(draft.feeling_rating),
        _text(draft.chart_path),
        _text(draft.partition),
        _text(draft.creative_declaration),
        _text(draft.review_status),
        _text(draft.review_checked_at),
        _text(draft.review_message),
        _text(draft.review_assignee),
        _freeze(draft.review_flags),
        _freeze(draft.review_judgements),
        bool(draft.is_no_hold_tap),
        bool(draft.is_12k),
        bool(draft.is_16k),
        bool(draft.x_perfect),
    )


def _record_signature(record: dict[str, Any]) -> tuple[Any, ...]:
    level = (
        record.get("tuf_id"),
        _text(record.get("song")),
        _text(record.get("artist")),
        _text(record.get("charter")),
        _text(record.get("difficulty")),
        record.get("bpm"),
        record.get("duration_ms"),
        record.get("tilecount"),
        record.get("auto_tile_count", 0),
        record.get("base_score"),
        _text(record.get("level_video_link")),
    )
    return (
        _text(record.get("video_path")),
        _text(record.get("cover_path")),
        _text(record.get("cover_path_43")),
        _text(record.get("title")),
        _text(record.get("description")),
        tuple(_text(tag) for tag in record.get("tags", ()) or ()),
        _text(record.get("bvid")),
        _text(record.get("tuf_record_id")),
        level,
        _freeze(record.get("judgements") or {}),
        record.get("speed", 1.0),
        _text(record.get("feeling_rating")),
        _text(record.get("chart_path")),
        _text(record.get("partition") or "单机游戏"),
        _text(record.get("creative_declaration") or "内容无需标注"),
        _text(record.get("review_status")),
        _text(record.get("review_checked_at")),
        _text(record.get("review_message")),
        _text(record.get("review_assignee")),
        _freeze(record.get("review_flags")),
        _freeze(record.get("review_judgements") or {}),
        bool(record.get("is_no_hold_tap", False)),
        bool(record.get("is_12k", False)),
        bool(record.get("is_16k", False)),
        bool(record.get("x_perfect", False)),
    )


def _has_non_tuf_identity(draft: Draft) -> bool:
    """TUF 谱面编号本身不够用于判定两份草稿是同一条记录。"""
    return bool(
        _text(draft.video_path)
        or _text(draft.title)
        or _text(draft.description)
        or _text(draft.bvid)
        or _text(draft.tuf_record_id)
        or _text(draft.level.song if draft.level else "")
    )


def _draft_from_record(record: dict[str, Any]) -> Draft:
    return Draft(
        title=_text(record.get("title")),
        bvid=_text(record.get("bvid")),
        tuf_record_id=_text(record.get("tuf_record_id")),
        review_status=_text(record.get("review_status")),
        status=_text(record.get("status")) or "draft",
    )


def _record_status_label(status: str, review_status: Any, bvid: str) -> str:
    if needs_bvid(status, bvid):
        return "已投稿，待补 BV"
    if status == "draft":
        return "草稿"
    if status == "failed":
        return "失败"
    if status == "bili_uploaded":
        return "已上传 B 站"
    if status == "submitted":
        review = normalize_review_status(review_status)
        return {
            "pending": "待审核",
            "approved": "已通过",
            "declined": "未通过",
            "unknown": "已投稿·待核对",
        }[review]
    return status or "未知状态"


def _record_detail(record: dict[str, Any], progress_detail: str) -> str:
    status = _text(record.get("status"))
    if status in {"draft", "failed"} and not _text(record.get("bvid")):
        return "先核对 B 站稿件管理，再决定是否重试投稿。"
    return progress_detail


def _draft_is_nonempty(draft: Draft) -> bool:
    level = draft.level
    return bool(
        _text(draft.video_path)
        or _text(draft.cover_path)
        or _text(draft.cover_path_43)
        or _text(draft.title)
        or _text(draft.description)
        or draft.tags
        or _text(draft.bvid)
        or _text(draft.tuf_record_id)
        or _text(draft.feeling_rating)
        or _text(draft.chart_path)
        or (level and (level.tuf_id or _text(level.song) or _text(level.video_link)))
        or any(int(value or 0) for value in draft.judgements.values())
    )


def _draft_item(draft: Draft, current_history_id: str, publish_mode: str) -> ContinuationItem | None:
    if not _draft_is_nonempty(draft):
        return None
    record_like = {
        "status": draft.status,
        "review_status": draft.review_status,
        "bvid": draft.bvid,
    }
    mode = "bili_only" if draft.status == "bili_only" else publish_mode
    progress = publish_progress(draft, mode)
    if progress.done:
        return None
    status = _record_status_label(draft.status, draft.review_status, draft.bvid)
    detail = _record_detail(record_like, progress.detail)
    record_id = _text(current_history_id)
    return ContinuationItem(
        kind="draft",
        key=(f"submission:{record_id}" if record_id else
             "draft:" + hashlib.sha256(json.dumps(
                 asdict(draft), ensure_ascii=False, sort_keys=True,
                 separators=(",", ":"), default=str,
             ).encode("utf-8")).hexdigest()),
        title=_text(draft.title) or _text(draft.level.song if draft.level else "") or "当前投稿草稿",
        status=status,
        detail=detail,
        record_id=record_id,
    )


def _record_timestamp(record: dict[str, Any]) -> str:
    return max(
        _text(record.get("updated_at")),
        _text(record.get("created_at")),
    )


def _download_timestamp(task: DownloadTask) -> str:
    return max(
        _text(task.finished_at),
        _text(task.started_at),
        _text(task.created_at),
    )


def build_continuations(
    draft: Draft | None,
    records: list[dict[str, Any]],
    download_tasks: list[DownloadTask],
    *,
    current_history_id: str = "",
    publish_mode: str = "dual",
    dismissed_keys: list[str] | tuple[str, ...] = (),
) -> list[ContinuationItem]:
    """从现有内存状态生成续办行，不读取路径或触发任何操作。

    当前非空草稿放在首位；其余投稿与下载条目按最近更新时间降序排列。
    已结束的仅 B 站投稿、审核通过记录和已完成下载不出现在列表。
    """
    current_item = _draft_item(draft, current_history_id, publish_mode) if isinstance(draft, Draft) else None
    current_sig = _draft_signature(draft) if isinstance(draft, Draft) and _has_non_tuf_identity(draft) else None
    current_id = _text(current_history_id)
    # 自动恢复的当前草稿可能尚未绑定历史 ID；仍与完全相同的历史行共用身份。
    if current_item is not None and not current_id and current_sig is not None:
        for record in records or ():
            if isinstance(record, dict) and _text(record.get("id")) and current_sig == _record_signature(record):
                current_item = replace(current_item, key=f"submission:{_text(record.get('id'))}")
                break

    candidates: list[tuple[str, int, ContinuationItem]] = []
    seen_record_ids: set[str] = set()
    for index, record in enumerate(records or ()):
        if not isinstance(record, dict):
            continue
        record_id = _text(record.get("id"))
        if not record_id or (current_item is not None and record_id == current_id):
            continue
        status = _text(record.get("status"))
        record_draft = _draft_from_record(record)

        if status == "submitted":
            if not is_tuf_submitted(record):
                continue
            progress = publish_progress(record_draft, "dual")
            if progress.done:
                continue
        elif status in _CONTINUABLE_RECORD_STATUSES or needs_bvid(status, record_draft.bvid):
            progress = publish_progress(record_draft, "dual")
            if progress.done:
                continue
        else:
            continue

        if current_sig is not None and _has_non_tuf_identity(record_draft):
            if current_sig == _record_signature(record):
                continue

        if record_id in seen_record_ids:
            continue
        seen_record_ids.add(record_id)
        title = _text(record.get("title")) or _text(record.get("song")) or "未命名投稿"
        item = ContinuationItem(
            kind="submission",
            key=f"submission:{record_id}",
            title=title,
            status=_record_status_label(status, record.get("review_status"), record_draft.bvid),
            detail=_record_detail(record, progress.detail),
            record_id=record_id,
        )
        candidates.append((_record_timestamp(record), index, item))

    for index, task in enumerate(download_tasks or ()):
        if not isinstance(task, DownloadTask) or not task.task_id:
            continue
        if task.status not in _DOWNLOAD_STATUSES or task.status == STATUS_COMPLETED:
            continue
        status = STATUS_LABELS.get(task.status, task.status)
        if task.status == STATUS_FAILED:
            detail = "打开下载任务中心，检查失败原因后再决定是否重试。"
        elif task.status == STATUS_CANCELLED:
            detail = "下载已取消；打开下载任务中心后可选择是否重试。"
        elif task.status == STATUS_PENDING:
            detail = "打开下载任务中心后，可明确选择继续下载。"
        else:
            detail = "查看下载任务中心中的当前进度。"
        item = ContinuationItem(
            kind="download",
            key=f"download:{task.task_id}",
            title=task.title,
            status=status,
            detail=detail,
            task_id=task.task_id,
            download_status=task.status,
        )
        candidates.append((_download_timestamp(task), len(records or ()) + index, item))

    candidates.sort(key=lambda value: (value[0], -value[1]), reverse=True)
    other_items = [item for _timestamp, _index, item in candidates]
    dismissed = set(dismissed_keys)
    return [item for item in ([current_item] if current_item is not None else []) + other_items
            if item.key not in dismissed or (item.kind == "download" and
               item.download_status in {*ACTIVE_STATUSES, STATUS_PENDING})]
