from __future__ import annotations

from copy import deepcopy
import json
import math
import os
import re
import sys
import uuid
from pathlib import Path
from string import Formatter
from typing import Any

from .copy_snippets import SNIPPET_GROUPS, default_copy_snippets, normalize_copy_snippets
from .modules import default_module_preferences, module_preferences

APP_NAME = "AdofaiTufBridge"

DEFAULT_LEVEL_DIR = ""
DEFAULT_LEVEL_FILENAME_TEMPLATE = "{song} - {charter} ({tuf_id}).ard"


def base_dir() -> Path:
    override = os.environ.get("ADOFAI_TUF_HOME")
    if override:
        return Path(override)
    portable = _portable_root()
    if portable is not None:
        return portable / "ADOFAI GO 数据"
    root = os.environ.get("APPDATA") or str(Path.home())
    return Path(root) / APP_NAME


def _portable_root() -> Path | None:
    """exe 同目录存在 portable.txt 时，把数据放在 exe 旁边，方便内测发整包。"""
    if not getattr(sys, "frozen", False):
        return None
    try:
        root = Path(sys.executable).resolve().parent
    except OSError:
        return None
    return root if (root / "portable.txt").is_file() else None


def settings_path() -> Path:
    return base_dir() / "settings.json"


def records_path() -> Path:
    return base_dir() / "records.json"


def draft_path() -> Path:
    return base_dir() / "draft.json"


def browser_profile_dir() -> Path:
    return base_dir() / "browser_profile"


def level_dir(override: str = "") -> Path:
    path = (override or DEFAULT_LEVEL_DIR).strip()
    return Path(path) if path else base_dir() / "levels"


def preview_dir() -> Path:
    return base_dir() / "cache" / "preview"


def cover_sync_dir() -> Path:
    """4:3 副图由主图居中裁剪生成，固定放这里，避免污染用户的图片目录。"""
    return base_dir() / "cache" / "cover_sync"


def tuf_meta_cache_path() -> Path:
    """TUF 难度 / 标签 / 策展类型列表的磁盘缓存，启动时省掉三个列表请求。"""
    return base_dir() / "cache" / "tuf_meta.json"


def thumbnail_cache_dir() -> Path:
    """在线谱面曲绘缩略图的磁盘缓存，仅用于界面展示。"""
    return base_dir() / "cache" / "thumbnails"


def log_dir() -> Path:
    return base_dir() / "logs"


def organize_history_dir() -> Path:
    return base_dir() / "organize_history"


DEFAULT_TITLE_TEMPLATE = "【冰与火之舞】{song} {difficulty} 通关 {accuracy}"
DEFAULT_DESC_TEMPLATE = (
    "谱面：{song}\n"
    "曲师：{artist}\n"
    "谱师：{charter}\n"
    "难度：{difficulty} / {bpm} BPM / {duration}\n"
    "精准度：{accuracy}\n"
    "判定：-完美 {perfectMinus} · 完美 {perfect} · 完美+ {perfectPlus} · "
    "稍快 {ePerfect} · 稍慢 {lPerfect} · 提前 {earlyDouble} · 太快 {earlySingle} · "
    "太慢 {lateSingle} · 太慢！！ {lateDouble}\n\n"
    "TUF 谱面：{tuf_url}"
)

DEFAULT_SETTINGS: dict[str, Any] = {
    **default_module_preferences(),
    "theme": "dark",
    "text_scale": 100,
    "reduce_motion": False,
    "background_path": "",
    "background_fit": "cover",
    "background_strength": 20,
    "background_blur": 0,
    "background_mask": 0,
    "background_motion": "off",
    "accent_color": "",
    "browser_channel": "chrome",
    "browser_profile_dir": "",
    "restore_last_draft": True,
    "default_partition": "单机游戏",
    "default_tags": ["冰与火之舞", "ADOFAI", "音游", "TUF"],
    "title_template": DEFAULT_TITLE_TEMPLATE,
    "desc_template": DEFAULT_DESC_TEMPLATE,
    "copy_snippets": default_copy_snippets(),
    "banned_words": ["外挂", "作弊器", "代打", "刷分服务"],
    "adofai_save_path": "",
    "level_dir": "",
    "level_filename_template": DEFAULT_LEVEL_FILENAME_TEMPLATE,
    "organize_levels": True,
    "auto_extract_levels": True,
    "umm_mirror": "官方直连（GitHub）",
    "umm_installer_dir": "",
    "umm_game_dir": "",
    "adofaitools_token": "",
    "adofaitools_mod_bindings": {},
    "bridge_auto_install": False,
    "game_hotkey_enabled": True,
    "game_hotkey": "Alt+X",
    "hotkey_default_version": 2,
    "obs_host": "127.0.0.1",
    "obs_port": 4455,
    "obs_password": "",
    "obs_exe_path": "",
    "update_repo": "DeanClock/ADOFAI-GO",
    "auto_check_updates": True,
    "read_announcement": "",
    # 仅保留已完成的更新包元数据；退出不等于同意安装。
    "pending_update": {},
    "publish_mode": "dual",
    "home_continuation_dismissed": [],
    # 主窗口位置：[x, y, width, height]，启动时校验后再恢复；空表示还没保存过。
    "window_rect": [],
    "window_maximized": False,
}

PUBLISH_MODES = ("dual", "bili_only")

APPEARANCE_KEYS = (
    "theme", "text_scale", "reduce_motion", "background_path",
    "background_fit", "background_strength",
    "background_blur", "background_mask", "background_motion", "accent_color",
)

_MODULE_PREFERENCE_KEYS = (
    "enabled_modules", "home_actions", "nav_order", "home_order",
    "hidden_sections", "onboarding_done",
)
_BOOLEAN_SETTING_KEYS = frozenset({
    "reduce_motion", "restore_last_draft", "organize_levels",
    "auto_extract_levels", "bridge_auto_install", "game_hotkey_enabled",
    "auto_check_updates", "window_maximized",
})
_PATH_SETTING_KEYS = frozenset({
    "background_path", "browser_profile_dir", "adofai_save_path", "level_dir",
    "umm_installer_dir", "umm_game_dir", "obs_exe_path",
})
_BROWSER_CHANNELS = frozenset({"", "chrome", "msedge", "chromium", "bundled"})
_UMM_MIRRORS = frozenset({
    "官方直连（GitHub）", "gh-proxy.com", "ghfast.top", "ghproxy.net",
})
_UPDATE_REPO_RE = re.compile(r"^[0-9A-Za-z_.-]+/[0-9A-Za-z_.-]+$")
_FILENAME_TEMPLATE_FIELDS = frozenset({
    "song", "artist", "charter", "difficulty", "tuf_id",
})


def _require_string(
    value: Any,
    field: str,
    *,
    allow_empty: bool = True,
    path: bool = False,
    plain: bool = False,
) -> str:
    if not isinstance(value, str):
        raise ValueError(f"设置字段 {field} 应为字符串。")
    if not allow_empty and not value.strip():
        raise ValueError(f"设置字段 {field} 不能为空。")
    if path and (
        len(value) > 32767
        or "\x00" in value
        or any(ord(char) < 32 for char in value)
    ):
        raise ValueError(f"设置字段 {field} 不是有效路径。")
    if plain and any(ord(char) < 32 for char in value):
        raise ValueError(f"设置字段 {field} 含无效控制字符。")
    return value


def _require_text_list(value: Any, field: str) -> list[str]:
    if not isinstance(value, list):
        raise ValueError(f"设置字段 {field} 应为字符串列表。")
    for item in value:
        if (
            not isinstance(item, str)
            or not item.strip()
            or any(ord(char) < 32 for char in item)
        ):
            raise ValueError(f"设置字段 {field} 含无效列表项。")
    return list(value)


def _require_json_value(value: Any, field: str, depth: int = 0) -> None:
    if depth > 32:
        raise ValueError(f"设置字段 {field} 嵌套过深。")
    if value is None or isinstance(value, (str, bool)):
        return
    if isinstance(value, int):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"设置字段 {field} 含非有限数值。")
        return
    if isinstance(value, list):
        for item in value:
            _require_json_value(item, field, depth + 1)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(f"设置字段 {field} 含非字符串键。")
            _require_json_value(item, field, depth + 1)
        return
    raise ValueError(f"设置字段 {field} 含不能保存的数据类型。")


def _validate_copy_snippets(value: Any) -> list[dict[str, str]]:
    if not isinstance(value, list):
        raise ValueError("设置字段 copy_snippets 应为列表。")
    validated: list[dict[str, str]] = []
    for item in value:
        if isinstance(item, str):
            text = item.strip()
            if not text or any(ord(char) < 32 for char in text):
                raise ValueError("设置字段 copy_snippets 含无效词条。")
            validated.append({"text": text, "group": "自定义"})
            continue
        if not isinstance(item, dict) or set(item) - {"text", "group"}:
            raise ValueError("设置字段 copy_snippets 含无效词条对象。")
        text = item.get("text")
        if (
            not isinstance(text, str)
            or not text.strip()
            or any(ord(char) < 32 for char in text)
        ):
            raise ValueError("设置字段 copy_snippets 含无效词条文本。")
        group = item.get("group", "自定义")
        if group in (None, ""):
            group = "自定义"
        if not isinstance(group, str) or group not in SNIPPET_GROUPS:
            raise ValueError("设置字段 copy_snippets 含未知分组。")
        validated.append({"text": text.strip(), "group": group})
    return normalize_copy_snippets(validated)


def _validate_filename_template(value: Any) -> str:
    template = _require_string(
        value, "level_filename_template", plain=True,
    )
    try:
        for _, field, spec, conversion in Formatter().parse(template):
            if field is None:
                continue
            if not field.isidentifier() or field not in _FILENAME_TEMPLATE_FIELDS:
                raise ValueError("只支持已知的谱面文件名字段")
            if conversion not in (None, "s", "r", "a") or spec:
                raise ValueError("文件名字段不支持转换或格式说明")
    except ValueError as exc:
        raise ValueError(f"设置字段 level_filename_template 无效：{exc}") from exc
    return template


def _validate_copy_template(value: Any, field: str) -> str:
    template = _require_string(value, field)
    if "\x00" in template:
        raise ValueError(f"设置字段 {field} 含无效控制字符。")
    from .wizard_state import validate_copy_template

    error = validate_copy_template(template)
    if error:
        raise ValueError(f"设置字段 {field} 无效：{error}")
    return template


def _validate_update_repo(value: Any) -> str:
    repo = _require_string(value, "update_repo", plain=True)
    if not repo:
        return repo
    normalized = repo
    if normalized.startswith(("https://github.com/", "http://github.com/")):
        normalized = normalized.split("github.com/", 1)[1]
    normalized = normalized.strip("/")
    if normalized.endswith(".git"):
        normalized = normalized[:-4]
    if not _UPDATE_REPO_RE.fullmatch(normalized):
        raise ValueError("设置字段 update_repo 应为 owner/repo。")
    return repo


def _validate_setting_field(field: str, value: Any) -> Any:
    if field == "read_announcement":
        if value != "" and (not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value)):
            raise ValueError("公告已读标记无效。")
        return value
    if field in _BOOLEAN_SETTING_KEYS:
        if type(value) is not bool:
            raise ValueError(f"设置字段 {field} 应为布尔值。")
        return value
    if field in _PATH_SETTING_KEYS:
        return _require_string(value, field, path=True)
    if field == "theme":
        if value not in ("system", "light", "dark"):
            raise ValueError("设置字段 theme 无效。")
        return value
    if field == "text_scale":
        if type(value) is not int or value not in (100, 125, 150, 200):
            raise ValueError("设置字段 text_scale 无效。")
        return value
    if field == "background_fit":
        if value not in ("cover", "contain"):
            raise ValueError("设置字段 background_fit 无效。")
        return value
    if field == "accent_color":
        if value != "" and (not isinstance(value, str) or not re.fullmatch(r"#[0-9A-Fa-f]{6}", value)):
            raise ValueError("强调色应为 #RRGGBB 格式。")
        return value
    if field == "background_motion":
        if value not in ("off", "stars", "meteor", "orbit"):
            raise ValueError("动态背景选项无效。")
        return value
    if field in ("background_strength", "background_mask", "background_blur"):
        if type(value) is not int or not 0 <= value <= 100:
            raise ValueError(f"设置字段 {field} 应在 0 到 100 之间。")
        return value
    if field == "browser_channel":
        if not isinstance(value, str) or value not in _BROWSER_CHANNELS:
            raise ValueError("设置字段 browser_channel 无效。")
        return value
    if field == "default_partition":
        return _require_string(value, field, allow_empty=False, plain=True)
    if field in ("default_tags", "banned_words"):
        return _require_text_list(value, field)
    if field in ("title_template", "desc_template"):
        return _validate_copy_template(value, field)
    if field == "copy_snippets":
        return _validate_copy_snippets(value)
    if field == "level_filename_template":
        return _validate_filename_template(value)
    if field == "umm_mirror":
        if not isinstance(value, str) or value not in _UMM_MIRRORS:
            raise ValueError("设置字段 umm_mirror 无效。")
        return value
    if field in ("adofaitools_token", "obs_password"):
        return _require_string(value, field)
    if field == "adofaitools_mod_bindings":
        if not isinstance(value, dict):
            raise ValueError("设置字段 adofaitools_mod_bindings 应为对象。")
        for game, bindings in value.items():
            if not isinstance(game, str) or not game:
                raise ValueError("设置字段 adofaitools_mod_bindings 含无效游戏键。")
            if not isinstance(bindings, dict):
                raise ValueError("设置字段 adofaitools_mod_bindings 含无效绑定表。")
            if any(
                not isinstance(key, str)
                or not key
                or not isinstance(mod_id, str)
                for key, mod_id in bindings.items()
            ):
                raise ValueError("设置字段 adofaitools_mod_bindings 含无效绑定项。")
        return deepcopy(value)
    if field == "game_hotkey":
        return _require_string(
            value, field, allow_empty=False, plain=True,
        )
    if field == "hotkey_default_version":
        if type(value) is not int or value not in (1, 2):
            raise ValueError("设置字段 hotkey_default_version 无效。")
        return value
    if field == "obs_host":
        host = _require_string(value, field, allow_empty=False, plain=True)
        if any(char.isspace() for char in host):
            raise ValueError("设置字段 obs_host 不能含空白字符。")
        return host
    if field == "obs_port":
        if type(value) is not int or not 1 <= value <= 65535:
            raise ValueError("设置字段 obs_port 应在 1 到 65535 之间。")
        return value
    if field == "update_repo":
        return _validate_update_repo(value)
    if field == "pending_update":
        if not isinstance(value, dict):
            raise ValueError("设置字段 pending_update 应为对象。")
        _require_json_value(value, field)
        return deepcopy(value)
    if field == "publish_mode":
        if value not in PUBLISH_MODES:
            raise ValueError("设置字段 publish_mode 无效。")
        return value
    if field == "home_continuation_dismissed":
        values = _require_text_list(value, field)
        if len(set(values)) != len(values):
            raise ValueError("设置字段 home_continuation_dismissed 含重复项。")
        return values
    if field == "window_rect":
        if not isinstance(value, list):
            raise ValueError("设置字段 window_rect 应为列表。")
        if not value:
            return []
        if len(value) != 4 or any(type(item) is not int for item in value):
            raise ValueError("设置字段 window_rect 应为四个整数。")
        x, y, width, height = value
        if any(not -(2**31) <= item <= 2**31 - 1 for item in (x, y)):
            raise ValueError("设置字段 window_rect 坐标超出范围。")
        if not 1 <= width <= 1_000_000 or not 1 <= height <= 1_000_000:
            raise ValueError("设置字段 window_rect 尺寸无效。")
        return list(value)
    raise ValueError(f"不支持的设置字段：{field}")


def validate_settings(value: Any) -> dict[str, Any]:
    """允许部分设置，返回规范化副本，遇到未知或无效字段时抛 ValueError。"""
    if not isinstance(value, dict):
        raise ValueError("设置必须是 JSON 对象。")
    unknown = set(value) - set(DEFAULT_SETTINGS)
    if unknown:
        raise ValueError("设置含未知字段：" + "、".join(sorted(map(str, unknown))))
    result: dict[str, Any] = {}
    module_values = {
        key: value[key] for key in _MODULE_PREFERENCE_KEYS if key in value
    }
    if module_values:
        preferences, damaged = module_preferences(module_values)
        if damaged:
            raise ValueError("功能与个性化设置格式异常。")
        for key in _MODULE_PREFERENCE_KEYS:
            if key in module_values:
                result[key] = preferences[key]
    for key, item in value.items():
        if key in _MODULE_PREFERENCE_KEYS:
            continue
        result[key] = _validate_setting_field(key, item)
    return result


def normalize_appearance_values(values: Any) -> dict[str, Any]:
    """只规范外观字段，不访问图片、磁盘或其他设置。"""
    getter = values.get if hasattr(values, "get") else {}.get
    theme = getter("theme", "dark")
    scale = getter("text_scale", 100)
    strength = getter("background_strength", 20)
    try:
        scale = int(scale)
    except (TypeError, ValueError, OverflowError):
        scale = 100
    try:
        strength = int(strength)
    except (TypeError, ValueError, OverflowError):
        strength = 20
    path = getter("background_path", "")
    accent = getter("accent_color", "")
    motion = getter("background_motion", "off")
    def percent(key):
        value = getter(key, 0)
        return max(0, min(100, value)) if type(value) is int else 0

    return {
        "accent_color": accent if isinstance(accent, str) and re.fullmatch(r"#[0-9A-Fa-f]{6}", accent) else "",
        "background_motion": motion if motion in ("stars", "meteor", "orbit") else "off",
        "background_blur": percent("background_blur"),
        "background_mask": percent("background_mask"),
        "theme": theme if theme in ("system", "light", "dark") else "dark",
        "text_scale": scale if scale in (100, 125, 150, 200) else 100,
        "reduce_motion": getter("reduce_motion", False) is True,
        "background_path": path if isinstance(path, str) else "",
        "background_fit": "contain" if getter("background_fit", "cover") == "contain" else "cover",
        "background_strength": max(0, min(100, strength)),
    }


def _preserve_settings_recovery(path: Path, original: bytes) -> Path:
    try:
        current = path.read_bytes()
    except OSError as exc:
        raise OSError("设置源文件无法核对，未覆盖原文件") from exc
    if current != original:
        raise OSError("设置源文件已变化，未覆盖原文件")
    backup = path.with_name(
        path.name + ".recovery-" + uuid.uuid4().hex + ".bak"
    )
    with backup.open("xb") as stream:
        stream.write(original)
        stream.flush()
        os.fsync(stream.fileno())
    if backup.read_bytes() != original or path.read_bytes() != original:
        raise OSError("设置恢复备份未通过核对，未覆盖原文件")
    return backup


class Settings:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or settings_path()
        self._data = deepcopy(DEFAULT_SETTINGS)
        self.modules_damaged = False
        self.recovery_error = ""
        self.recovery_backup_path = ""
        self._recovery_bytes: bytes | None = None
        self.load()

    def load(self) -> dict[str, Any]:
        self.modules_damaged = False
        self.recovery_error = ""
        self.recovery_backup_path = ""
        self._recovery_bytes = None
        self._data = deepcopy(DEFAULT_SETTINGS)
        try:
            original = self.path.read_bytes()
        except FileNotFoundError:
            return self._data
        except OSError as exc:
            self.modules_damaged = True
            self.recovery_error = f"设置文件读取失败，已保护原文件：{exc}"
            return self._data
        try:
            raw = json.loads(original.decode("utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("设置文件应为 JSON 对象")
        except (UnicodeError, ValueError) as exc:
            self.modules_damaged = True
            self._recovery_bytes = original
            self.recovery_error = f"设置文件损坏，新写入前将保全原文：{exc}"
            return self._data

        unknown = set(raw) - set(DEFAULT_SETTINGS)
        preferences, module_damaged = module_preferences(raw)
        candidate = deepcopy(DEFAULT_SETTINGS)
        candidate.update(preferences)
        issues: list[str] = []
        for key, item in raw.items():
            if key not in DEFAULT_SETTINGS or key in _MODULE_PREFERENCE_KEYS:
                continue
            try:
                candidate[key] = validate_settings({key: item})[key]
            except ValueError as exc:
                issues.append(str(exc))
                if key in APPEARANCE_KEYS:
                    candidate[key] = item
        self._data = candidate
        self.modules_damaged = module_damaged
        self._migrate_hotkey_default(raw)
        self._migrate_publish_mode()
        self._migrate_copy_snippets(raw)
        self._data.update(normalize_appearance_values(self._data))
        if unknown or module_damaged or issues:
            self._recovery_bytes = original
            if unknown:
                self.recovery_error = (
                    "设置文件含未知字段，新写入前将保全原文："
                    + "、".join(sorted(map(str, unknown)))
                )
            else:
                details = list(issues)
                if module_damaged:
                    details.insert(0, "功能与个性化设置格式异常")
                self.recovery_error = (
                    "设置文件含异常字段，新写入前将保全原文："
                    + "；".join(details)
                )
        return self._data

    def _migrate_hotkey_default(self, raw: dict[str, Any]) -> None:
        try:
            version = int(raw.get("hotkey_default_version") or 1)
        except (TypeError, ValueError):
            version = 1
        if version >= 2:
            return
        if self._data.get("game_hotkey") == "Shift+Shift":
            self._data["game_hotkey"] = DEFAULT_SETTINGS["game_hotkey"]
        self._data["hotkey_default_version"] = 2

    def _migrate_publish_mode(self) -> None:
        if self._data.get("publish_mode") not in PUBLISH_MODES:
            self._data["publish_mode"] = DEFAULT_SETTINGS["publish_mode"]

    def _migrate_copy_snippets(self, raw: dict[str, Any]) -> None:
        if "copy_snippets" not in raw:
            self._data["copy_snippets"] = default_copy_snippets()
            return
        self._data["copy_snippets"] = normalize_copy_snippets(
            self._data.get("copy_snippets")
        )

    def save(self) -> None:
        candidate = {
            key: deepcopy(self._data[key])
            for key in DEFAULT_SETTINGS
            if key in self._data
        }
        payload = validate_settings(candidate)
        payload["hotkey_default_version"] = 2
        encoded = json.dumps(
            payload, ensure_ascii=False, indent=2, allow_nan=False,
        ).encode("utf-8")
        if self.recovery_error:
            if self._recovery_bytes is None:
                raise OSError(self.recovery_error)
            backup = _preserve_settings_recovery(
                self.path, self._recovery_bytes,
            )
            self.recovery_backup_path = str(backup)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        legacy_temporary = self.path.with_suffix(".tmp")
        if legacy_temporary.is_dir() or legacy_temporary.is_symlink():
            raise OSError("设置临时路径已存在，未覆盖原文件")
        temporary = self.path.with_name(
            self.path.name + "." + uuid.uuid4().hex + ".tmp"
        )
        stream = temporary.open("xb")
        try:
            with stream:
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            if temporary.read_bytes() != encoded:
                raise OSError("设置临时文件核对失败，未覆盖原文件")
            if self.recovery_error:
                try:
                    current = self.path.read_bytes()
                except OSError as exc:
                    raise OSError("设置源文件无法核对，未覆盖原文件") from exc
                if current != self._recovery_bytes:
                    raise OSError("设置源文件已变化，未覆盖原文件")
            temporary.replace(self.path)
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
        self._data = payload
        self.recovery_error = ""
        self._recovery_bytes = None

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, DEFAULT_SETTINGS.get(key, default))

    def set(self, key: str, value: Any) -> None:
        self._data[key] = value

    def update(self, values: dict[str, Any]) -> None:
        self._data.update(values)

    def as_dict(self) -> dict[str, Any]:
        return dict(self._data)

    def reset(self) -> None:
        self._data = deepcopy(DEFAULT_SETTINGS)
        self._data.update(default_module_preferences())
        self.modules_damaged = False
