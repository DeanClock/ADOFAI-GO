"""从草稿推导当前投稿进度与下一步，不新增持久化格式。"""

from __future__ import annotations

from dataclasses import dataclass

from .models import Draft
from .tuf_review import normalize_review_status


@dataclass(frozen=True)
class PublishProgress:
    next_action: str
    detail: str
    step: str
    done: bool = False


def publish_progress(draft: Draft, publish_mode: str = "dual") -> PublishProgress:
    bvid = str(draft.bvid or "").strip()
    record_id = str(draft.tuf_record_id or "").strip()
    review = normalize_review_status(str(draft.review_status or "")) if draft.review_status else ""
    dual = publish_mode != "bili_only"

    if not bvid:
        return PublishProgress(
            "上传到 B 站",
            "B 站投稿还没有完成；拿到 BV 号后才能继续。",
            "B 站投稿",
        )
    if not dual:
        return PublishProgress(
            "已完成",
            "仅 B 站模式：B 站已投稿，本次不提交 TUF。",
            "仅 B 站投稿",
            done=True,
        )
    if not record_id:
        return PublishProgress(
            "提交 TUF 记录",
            "已拿到 BV 号，下一步把成绩与视频提交到 TUF。",
            "TUF 提交",
        )
    if review == "approved":
        return PublishProgress(
            "已完成",
            "TUF 审核已通过；如需修改可载入记录后重新投稿。",
            "TUF 审核",
            done=True,
        )
    if review == "declined":
        return PublishProgress(
            "查看审核结果",
            "TUF 审核未通过；请核对审核说明后修改并重新投稿。",
            "TUF 审核",
        )
    if review == "pending":
        return PublishProgress(
            "等待 TUF 审核",
            "记录已提交；稍后点「刷新审核状态」查看结果。",
            "TUF 审核",
        )
    return PublishProgress(
        "刷新审核状态",
        "TUF 记录已提交；同步一次审核状态以确认下一步。",
        "TUF 审核",
    )
