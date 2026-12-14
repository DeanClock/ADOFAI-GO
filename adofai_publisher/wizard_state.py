from __future__ import annotations

import json
import logging
import uuid
from string import Formatter
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import Settings, draft_path
from .models import Draft, JUDGEMENT_KEYS
from .histdb import preserve_recovery_bytes

logger = logging.getLogger(__name__)

_DRAFT_RECOVERY: dict[Path, dict[str, Any]] = {}


def draft_recovery_info() -> dict[str, Any]:
    """供启动提示使用；返回副本，读取不会修改草稿。"""
    state = _DRAFT_RECOVERY.get(draft_path().absolute(), {})
    return {"error": state.get("error", ""), "backup_path": state.get("backup_path", ""),
            "protected": bool(state.get("error"))}


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def load_draft() -> Draft | None:
    path = draft_path()
    key = path.absolute()
    _DRAFT_RECOVERY.pop(key, None)
    try:
        original = path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        _DRAFT_RECOVERY[key] = {"error": f"草稿读取失败，已保护原文件：{exc}"}
        return None
    try:
        data = json.loads(original.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("草稿应为对象")
        return Draft.from_dict(data, strict=True)
    except (ValueError, TypeError, AttributeError, OverflowError) as exc:
        _DRAFT_RECOVERY[key] = {"error": f"草稿格式异常，已保护原文：{exc}", "original": original}
        return None


def save_draft(draft: Draft) -> None:
    path = draft_path()
    key = path.absolute()
    # 也覆盖未先 load 的调用，避免自动保存无意覆盖坏草稿。
    if key not in _DRAFT_RECOVERY:
        load_draft()
    recovery = _DRAFT_RECOVERY.get(key)
    if recovery and recovery.get("error"):
        if "original" not in recovery:
            raise OSError(recovery["error"])
        backup = preserve_recovery_bytes(path, recovery["original"])
        recovery["backup_path"] = str(backup)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    updated_at = datetime.now().isoformat(timespec="seconds")
    payload = draft.to_dict()
    payload["updated_at"] = updated_at
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
        tmp.replace(path)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            logger.warning("草稿临时文件清理失败，保留待检查：%s", tmp, exc_info=True)
    draft.updated_at = updated_at
    if recovery and recovery.get("error"):
        _DRAFT_RECOVERY[key] = {"backup_path": recovery["backup_path"]}


def clear_draft() -> None:
    path = draft_path()
    load_draft()
    recovery = _DRAFT_RECOVERY.get(path.absolute())
    if recovery:
        if "original" not in recovery:
            raise OSError(recovery["error"])
        preserve_recovery_bytes(path, recovery["original"])
    if path.is_file():
        path.unlink()


def template_values(draft: Draft, accuracy_text: str) -> dict[str, str]:
    level = draft.level
    values: dict[str, str] = {
        "song": level.song if level else "",
        "artist": level.artist if level else "",
        "charter": level.charter if level else "",
        "difficulty": level.difficulty if level else "",
        "bpm": str(int(level.bpm)) if level and level.bpm else "",
        "duration": level.duration_text if level else "",
        "tuf_id": str(level.tuf_id) if level and level.tuf_id else "",
        "tuf_url": level.url if level else "",
        "accuracy": accuracy_text,
        "bvid": draft.bvid,
        "partition": draft.partition,
        "speed": f"{draft.speed:g}",
    }
    for key, value in draft.judgements.items():
        values[key] = str(value)
    return values


_COPY_TEMPLATE_FIELDS = frozenset({
    "song", "artist", "charter", "difficulty", "bpm", "duration", "tuf_id",
    "tuf_url", "accuracy", "bvid", "partition", "speed", *JUDGEMENT_KEYS,
})


class _TemplateValues(dict):
    def __missing__(self, key: str) -> str:
        return ""


def _check_template_fields(template: str, *, known_fields: bool, depth: int = 0) -> None:
    if depth > 2:
        raise ValueError("占位符嵌套过深")
    for _, field, spec, conversion in Formatter().parse(template):
        if field is None:
            continue
        if not field.isidentifier():
            raise ValueError("占位符只支持字段名，不支持属性、索引或位置访问")
        if known_fields and field not in _COPY_TEMPLATE_FIELDS:
            raise ValueError(f"不支持的占位符：{field}")
        if conversion not in (None, "s", "r", "a"):
            raise ValueError("占位符转换格式无效")
        if spec:
            # 缺失的嵌套字段仍按空串处理，保留已有格式兼容。
            _check_template_fields(spec, known_fields=False, depth=depth + 1)


def validate_copy_template(template: str) -> str | None:
    """设置保存前校验；合法返回 None，否则返回可直接展示的提示。"""
    if not isinstance(template, str):
        return "文案模板应为文本"
    try:
        _check_template_fields(template, known_fields=True)
        template.format_map(_TemplateValues({key: "" for key in _COPY_TEMPLATE_FIELDS}))
    except (ValueError, IndexError, AttributeError, TypeError, KeyError, OverflowError) as exc:
        return f"文案模板有误：{exc}"
    return None


def render_text(template: str, values: dict[str, str]) -> str:

    try:
        _check_template_fields(template, known_fields=False)
        return template.format_map(_TemplateValues(values))
    except (ValueError, IndexError, AttributeError, TypeError, KeyError, OverflowError):
        return template


def make_tags(draft: Draft, settings: Settings, limit: int = 10) -> list[str]:
    tags: list[str] = []
    candidates = list(settings.get("default_tags") or [])
    if draft.level:
        candidates.extend([draft.level.song, draft.level.artist, draft.level.difficulty])
    for tag in candidates:
        tag = (tag or "").strip()
        if tag and tag not in tags and len(tag) <= 20:
            tags.append(tag)
        if len(tags) >= limit:
            break
    return tags


def generate_copy(draft: Draft, settings: Settings, accuracy_text: str) -> tuple[str, str, list[str]]:
    values = template_values(draft, accuracy_text)
    title = render_text(settings.get("title_template") or "", values).strip()
    description = render_text(settings.get("desc_template") or "", values).strip()
    return title, description, make_tags(draft, settings)


def draft_to_record(draft: Draft, accuracy_text: str, **extra: Any) -> dict[str, Any]:
    level = draft.level
    record = {
        "video_path": draft.video_path,
        "cover_path": draft.cover_path,
        "cover_path_43": draft.cover_path_43,
        "song": level.song if level else "",
        "artist": level.artist if level else "",
        "charter": level.charter if level else "",
        "difficulty": level.difficulty if level else "",
        "bpm": level.bpm if level else None,
        "duration_ms": level.duration_ms if level else None,
        "tilecount": level.tilecount if level else None,
        "auto_tile_count": level.auto_tile_count if level else 0,
        "base_score": level.base_score if level else None,
        "level_video_link": level.video_link if level else "",
        "tuf_id": level.tuf_id if level else None,
        "tuf_url": level.url if level else "",
        "judgements": dict(draft.judgements),
        "speed": draft.speed,
        "feeling_rating": draft.feeling_rating,
        "chart_path": draft.chart_path,
        "accuracy": accuracy_text,
        "title": draft.title,
        "description": draft.description,
        "tags": list(draft.tags),
        "partition": draft.partition,
        "creative_declaration": draft.creative_declaration,
        "bvid": draft.bvid,
        "bili_url": f"https://www.bilibili.com/video/{draft.bvid}" if draft.bvid else "",
        "tuf_record_id": draft.tuf_record_id,
        "review_status": draft.review_status,
        "review_checked_at": draft.review_checked_at,
        "review_message": draft.review_message,
        "review_assignee": draft.review_assignee,
        "review_flags": draft.review_flags,
        "review_judgements": dict(draft.review_judgements),
        "status": draft.status,
        "is_no_hold_tap": draft.is_no_hold_tap,
        "is_12k": draft.is_12k,
        "is_16k": draft.is_16k,
        "x_perfect": draft.x_perfect,
    }
    record.update(extra)
    return record
