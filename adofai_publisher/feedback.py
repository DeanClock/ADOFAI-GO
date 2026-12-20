"""离线生成可手动复制填写的反馈模板，不收集或发送任何数据。"""
from __future__ import annotations

import platform
import re
import sys

import PySide6

from . import __version__
from .modules import NAV_LABELS

_SECTION_LABELS: dict[str, dict[str, str]] = {
    "settings": {
        "appearance": "外观",
        "publishing": "投稿与文案",
        "accounts": "账号与浏览器",
        "game": "谱面与游戏",
        "obs": "OBS 录制",
        "data": "数据安全",
        "about": "更新与关于",
        "modules": "功能与个性化",
    },
    "library": {
        "local": "本地谱面",
        "online": "在线找谱",
    },
    "workspace": {
        "video": "视频与封面",
        "performance": "谱面与成绩",
        "publish": "文案与发布",
    },
    "umm": {
        "local": "UMM 与本地模组",
        "online": "ADOFAI Tools 在线资源",
    },
}

_PLATFORM_LABELS = {
    "win32": "Windows",
    "cygwin": "Windows",
    "darwin": "macOS",
    "linux": "Linux",
    "freebsd": "FreeBSD",
    "openbsd": "OpenBSD",
}

_VERSION_PATTERN = re.compile(r"\d+(?:\.\d+){1,3}")


def page_label(page: str, section: str = "") -> str:
    """返回白名单内的中文页面标签，未知或不匹配的键不会出现在结果中。"""
    if not isinstance(page, str) or page not in NAV_LABELS:
        return "其他页面"
    label = NAV_LABELS[page]
    sections = _SECTION_LABELS.get(page)
    if sections is None or not isinstance(section, str):
        return label
    section_label = sections.get(section)
    return f"{label} · {section_label}" if section_label is not None else label


def _platform_family() -> str:
    return _PLATFORM_LABELS.get(sys.platform, "其他")


def _architecture() -> str:
    return "64 位" if sys.maxsize > 2**32 else "32 位"


def _runtime_mode() -> str:
    return "打包运行" if bool(getattr(sys, "frozen", False)) else "源码运行"


def _safe_version(value: object) -> str:
    if isinstance(value, str) and _VERSION_PATTERN.fullmatch(value.strip()):
        return value.strip()
    return "未知"


def _environment_lines() -> list[str]:
    return [
        "环境摘要（由本机模板附加）：",
        f"平台：{_platform_family()}",
        f"架构：{_architecture()}",
        f"运行方式：{_runtime_mode()}",
        f"Python：{_safe_version(platform.python_version())}",
        f"PySide6：{_safe_version(getattr(PySide6, '__version__', ''))}",
    ]


def build_feedback(
    page: str,
    section: str = "",
    *,
    diagnostics: bool = False,
    suggestion: bool = False,
) -> str:
    """生成中文反馈模板；仅 diagnostics is True 时附加白名单环境摘要。"""
    is_suggestion = suggestion is True
    lines = [
        f"ADOFAI GO v{__version__} {'建议反馈' if is_suggestion else '问题反馈'}",
        f"页面：{page_label(page, section)}",
        "",
    ]
    if is_suggestion:
        lines.extend(["使用场景：", "", "希望改进：", ""])
    else:
        lines.extend([
            "复现步骤：",
            "1. ",
            "2. ",
            "3. ",
            "",
            "预期结果：",
            "",
            "实际结果：",
            "",
            "发生频率：",
            "",
        ])
    lines.extend(["其他补充：", ""])
    if diagnostics is True:
        lines.extend(_environment_lines())
    return "\n".join(lines).rstrip()
