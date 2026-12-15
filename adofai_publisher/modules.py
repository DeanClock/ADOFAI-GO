"""功能与个性化。这里只管理功能可用性，不导入页面或启动任务。"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any, Iterable

if TYPE_CHECKING:
    from .config import Settings


MODULES: dict[str, str] = {
    "local": "本地谱面", "online": "在线找谱", "mods": "模组管理",
    "create": "视频创作", "publish": "投稿发布",
}
MODULE_HINTS = {
    "local": "启动游戏、快捷键、本地扫描与整理",
    "online": "浏览 TUF、匹配谱面与下载",
    "mods": "管理 UMM、Bridge 与在线模组",
    "create": "OBS 联动、素材、草稿与文案预览",
    "publish": "B 站与 TUF 登录、投稿和审核同步",
}
PRESETS: dict[str, frozenset[str]] = {
    "轻量游玩": frozenset({"local"}),
    "谱面探索": frozenset({"local", "online", "mods"}),
    "视频创作": frozenset({"local", "online", "create"}),
    "完整体验": frozenset(MODULES),
}
ACTIONS: dict[str, str] = {
    "game": "启动游戏", "library": "本地谱面", "online": "在线找谱",
    "mods": "模组管理", "workspace": "工作台", "preview": "文案预览",
    "history": "投稿历史", "tasks": "任务中心", "settings": "设置",
}
DEFAULT_ACTIONS = ("game", "library", "online", "workspace")
MAX_ACTIONS = 6
_ACTION_MODULE = {
    "game": "local", "library": "local", "online": "online", "mods": "mods",
    "workspace": "create", "preview": "create", "history": "publish",
}


def action_available(key: str, enabled: Iterable[str]) -> bool:
    return key in ACTIONS and (key not in _ACTION_MODULE or _ACTION_MODULE[key] in enabled)


def _valid_ids(value: Any, registry: dict[str, str], limit: int) -> bool:
    return (
        isinstance(value, (list, tuple))
        and len(value) <= limit
        and all(isinstance(key, str) and key in registry for key in value)
        and len(set(value)) == len(value)
    )


def default_module_preferences() -> dict[str, Any]:
    return {
        "enabled_modules": list(MODULES),
        "home_actions": list(DEFAULT_ACTIONS),
        "onboarding_done": False,
    }


def module_preferences(values: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """缺项沿用旧版完整功能。损坏字段单独回退，保留其他有效偏好。"""
    prefs = default_module_preferences()
    damaged = False
    enabled = values.get("enabled_modules", prefs["enabled_modules"])
    if _valid_ids(enabled, MODULES, len(MODULES)):
        prefs["enabled_modules"] = [key for key in MODULES if key in enabled]
        if "publish" in enabled and "create" not in enabled:
            prefs["enabled_modules"].remove("publish")
            damaged = True
    else:
        damaged = True
    actions = values.get("home_actions", prefs["home_actions"])
    if _valid_ids(actions, ACTIONS, MAX_ACTIONS):
        prefs["home_actions"] = list(actions)
    else:
        damaged = True
    done = values.get("onboarding_done", False)
    if isinstance(done, bool):
        prefs["onboarding_done"] = done
    else:
        damaged = True
    return prefs, damaged


class ModuleManager:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        prefs, damaged = module_preferences(settings.as_dict())
        self.enabled: frozenset[str] = frozenset(prefs["enabled_modules"])
        self.actions: tuple[str, ...] = tuple(prefs["home_actions"])
        self.damaged: bool = damaged or settings.modules_damaged
        self._loaded: set[str] = set()

    def apply(self, enabled: Iterable[str], actions: Iterable[str]) -> None:
        if isinstance(enabled, str) or isinstance(actions, str):
            raise ValueError("请选择有效的功能和常用操作。")
        keys, shortcuts = list(enabled), list(actions)
        if not _valid_ids(keys, MODULES, len(MODULES)):
            raise ValueError("功能列表含未知或重复项。")
        if "publish" in keys and "create" not in keys:
            raise ValueError("投稿发布需要先启用视频创作。")
        if not _valid_ids(shortcuts, ACTIONS, MAX_ACTIONS):
            raise ValueError(f"常用操作最多选择 {MAX_ACTIONS} 项，不能重复或包含未知项。")
        previous = self._settings.as_dict()
        self._settings.update({
            "enabled_modules": [key for key in MODULES if key in keys],
            "home_actions": shortcuts,
            "onboarding_done": True,
        })
        try:
            self._settings.save()
        except Exception:
            self._settings.update(previous)
            raise
        self.enabled = frozenset(keys)
        self.actions = tuple(shortcuts)
        self._loaded.intersection_update(self.enabled)
        self.damaged = self._settings.modules_damaged = False

    def is_enabled(self, key: str) -> bool:
        return key in self.enabled

    def available_pages(self) -> tuple[str, ...]:
        pages = ["home"]
        if "create" in self.enabled:
            pages.extend(("workspace", "preview"))
        if "publish" in self.enabled:
            pages.append("history")
        if self.enabled & {"local", "online"}:
            pages.append("library")
        if "mods" in self.enabled:
            pages.append("umm")
        return (*pages, "settings")

    def available_actions(self) -> tuple[str, ...]:
        return tuple(key for key in self.actions
                     if action_available(key, self.enabled))

    def set_enabled(self, key: str, enabled: bool) -> None:
        if key not in MODULES:
            raise ValueError("未知功能。")
        self.apply(self.enabled | {key} if enabled else self.enabled - {key}, self.actions)

    def ensure_loaded(self, key: str) -> bool:
        if key not in self.enabled:
            return False
        self._loaded.add(key)
        return True

    def shutdown(self, key: str | None = None) -> None:
        if key is None:
            self._loaded.clear()
        else:
            self._loaded.discard(key)
