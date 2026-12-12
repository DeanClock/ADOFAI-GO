"""投稿前检查清单的纯逻辑模型。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .compliance import Issue
from .models import Draft

STATES = frozenset({"error", "warn", "ok", "info"})


@dataclass(frozen=True)
class PreflightItem:
    key: str
    title: str
    state: str
    detail: str
    target: str = ""
    action: str = "去处理"

    def __post_init__(self) -> None:
        if self.state not in STATES:
            raise ValueError(f"未知检查状态：{self.state}")


def _issues_for(issues: Iterable[Issue], fields: set[str]) -> list[Issue]:
    return [issue for issue in issues if issue.field in fields]


def _state(issues: Iterable[Issue]) -> str:
    values = list(issues)
    if any(issue.is_error for issue in values):
        return "error"
    if any(issue.is_warning for issue in values):
        return "warn"
    return "ok"


def _first_field(issues: Iterable[Issue], order: tuple[str, ...]) -> str:
    present = {
        issue.field for issue in issues if issue.is_error or issue.is_warning
    }
    return next((field for field in order if field in present), "")


def _detail(issues: Iterable[Issue], fallback: str, limit: int = 180) -> str:
    messages: list[str] = []
    for issue in issues:
        if not (issue.is_error or issue.is_warning):
            continue
        message = " ".join(str(issue.message or "").split())
        if message and message not in messages:
            messages.append(message)
        if len(messages) >= 2:
            break
    text = "；".join(messages) or fallback
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def _name(path: str) -> str:
    try:
        return Path(path).name or path
    except (TypeError, ValueError, OSError):
        return str(path or "")


def build_preflight(
    draft: Draft,
    issues: Iterable[Issue],
    *,
    publish_mode: str = "dual",
    bili_login: bool | None = None,
    tuf_login: bool | None = None,
    tuf_error: str = "",
) -> list[PreflightItem]:
    """把合规问题聚合成少量可定位、可执行的检查项。"""
    issue_list = list(issues)
    dual = publish_mode != "bili_only"
    items: list[PreflightItem] = []

    video_issues = _issues_for(issue_list, {"video"})
    video_state = _state(video_issues)
    if video_state == "ok" and draft.video_path:
        video_detail = f"已选择：{_name(draft.video_path)}"
    else:
        video_detail = _detail(video_issues, "视频检查未通过")
    items.append(
        PreflightItem(
            "video",
            "通关视频",
            video_state,
            video_detail,
            "" if video_state == "ok" else "video",
        )
    )

    cover_issues = _issues_for(issue_list, {"cover", "cover_43"})
    cover_state = _state(cover_issues)
    if cover_issues:
        cover_detail = _detail(cover_issues, "封面检查未通过")
    else:
        selected = []
        if draft.cover_path:
            selected.append(f"16:9：{_name(draft.cover_path)}")
        if draft.cover_path_43:
            selected.append(f"4:3：{_name(draft.cover_path_43)}")
        if not selected:
            cover_detail = "未选择封面，将由 B 站自动生成。"
        elif draft.cover_path and not draft.cover_path_43:
            cover_detail = f"{selected[0]}；4:3 将复用主图。"
        else:
            cover_detail = "；".join(selected)
    items.append(
        PreflightItem(
            "cover",
            "封面",
            cover_state,
            cover_detail,
            "" if cover_state == "ok" else "cover",
        )
    )

    if dual:
        level_issues = _issues_for(issue_list, {"level"})
        level_state = _state(level_issues)
        if level_state == "ok" and draft.level is not None:
            suffix = f"（TUF {draft.level.tuf_id}）" if draft.level.tuf_id else ""
            level_detail = f"已绑定：{draft.level.song or '未命名谱面'}{suffix}"
        else:
            level_detail = _detail(level_issues, "尚未绑定 TUF 谱面")
        items.append(
            PreflightItem(
                "level",
                "TUF 谱面",
                level_state,
                level_detail,
                "" if level_state == "ok" else "level",
            )
        )

        performance_issues = _issues_for(issue_list, {"feeling", "judgements"})
        performance_state = _state(performance_issues)
        performance_detail = (
            "体感难度、判定与可击中物量校验通过。"
            if performance_state == "ok"
            else _detail(performance_issues, "成绩数据检查未通过")
        )
        performance_field = _first_field(
            performance_issues, ("feeling", "judgements")
        )
        items.append(
            PreflightItem(
                "performance",
                "成绩数据",
                performance_state,
                performance_detail,
                (
                    f"performance:{performance_field}"
                    if performance_state != "ok" and performance_field
                    else ("" if performance_state == "ok" else "performance")
                ),
            )
        )

    copy_issues = _issues_for(issue_list, {"title", "description", "tags"})
    copy_state = _state(copy_issues)
    copy_detail = (
        "标题、简介与标签已填写。"
        if copy_state == "ok"
        else _detail(copy_issues, "文案检查未通过")
    )
    copy_field = _first_field(copy_issues, ("title", "description", "tags"))
    items.append(
        PreflightItem(
            "copy",
            "标题与文案",
            copy_state,
            copy_detail,
            (
                f"copy:{copy_field}"
                if copy_state != "ok" and copy_field
                else ("" if copy_state == "ok" else "copy")
            ),
        )
    )

    if bili_login is None:
        login_state = "warn"
        login_detail = "尚未检查 B 站登录态。"
    elif not bili_login:
        login_state = "error"
        login_detail = "B 站未登录。"
    elif dual and tuf_login is None:
        login_state = "warn"
        login_detail = "B 站已登录；TUF 登录态尚未检查。"
    elif dual and not tuf_login:
        login_state = "error"
        login_detail = "TUF 未登录。"
        error = " ".join(str(tuf_error or "").split())
        if error:
            login_detail += f" {error}"
    elif dual:
        login_state = "ok"
        login_detail = "B 站与 TUF 登录态正常。"
    else:
        login_state = "ok"
        login_detail = "B 站登录态正常。"
    action = "重新登录" if bili_login is False or (dual and tuf_login is False) else "检查登录"
    items.append(
        PreflightItem(
            "login",
            "账号登录",
            login_state,
            login_detail,
            "" if login_state == "ok" else "login",
            action,
        )
    )
    return items


def preflight_counts(items: Iterable[PreflightItem]) -> tuple[int, int, int]:
    """返回 (必须处理, 建议处理, 已就绪)，info 不计入。"""
    values = list(items)
    return (
        sum(item.state == "error" for item in values),
        sum(item.state == "warn" for item in values),
        sum(item.state == "ok" for item in values),
    )
