from __future__ import annotations

import json
from pathlib import Path

import pytest

from adofai_publisher import config
from adofai_publisher.config import DEFAULT_SETTINGS, Settings


def test_default_settings_pass_validation_with_multiline_description_template():
    result = config.validate_settings(DEFAULT_SETTINGS)

    assert result == DEFAULT_SETTINGS
    assert "\n" in result["desc_template"]


def test_validate_settings_accepts_partial_dict_and_normalizes_legacy_snippets():
    value = {
        "theme": "light",
        "text_scale": 125,
        "obs_port": 1024,
        "default_tags": ["合成标签", "TUF"],
        "copy_snippets": [
            "旧版词条",
            {"text": "新版词条", "group": "成绩"},
        ],
        "window_rect": [10, 20, 1280, 860],
        "publish_mode": "bili_only",
    }

    result = config.validate_settings(value)

    assert result == {
        "theme": "light",
        "text_scale": 125,
        "obs_port": 1024,
        "default_tags": ["合成标签", "TUF"],
        "copy_snippets": [
            {"text": "旧版词条", "group": "自定义"},
            {"text": "新版词条", "group": "成绩"},
        ],
        "window_rect": [10, 20, 1280, 860],
        "publish_mode": "bili_only",
    }
    assert result is not value


@pytest.mark.parametrize(
    "value",
    [
        [],
        {"future_setting": True},
        {"theme": "sepia"},
        {"text_scale": True},
        {"text_scale": 101},
        {"background_strength": 101},
        {"background_strength": "20"},
        {"reduce_motion": 1},
        {"browser_channel": "firefox"},
        {"umm_mirror": "unexpected-mirror"},
        {"default_tags": 42},
        {"default_tags": ["合成标签", 42]},
        {"banned_words": [None]},
        {"home_continuation_dismissed": ["ok", 42]},
        {"enable_modules": ["local"]},
        {"enabled_modules": ["publish"]},
        {"enabled_modules": ["local", "local"]},
        {"home_actions": ["unknown"]},
        {"nav_order": ["home"]},
        {"onboarding_done": 1},
        {"copy_snippets": "not-a-list"},
        {"copy_snippets": [42]},
        {"copy_snippets": [{"text": 42, "group": "自定义"}]},
        {"copy_snippets": [{"text": "合成", "group": "未知分组"}]},
        {"title_template": "{song.nonexistent}"},
        {"desc_template": "{song[invalid]}"},
        {"level_filename_template": "{song"},
        {"level_filename_template": "{unknown}"},
        {"auto_check_updates": 1},
        {"obs_port": 0},
        {"obs_port": 65536},
        {"obs_port": True},
        {"obs_port": "4455"},
        {"obs_host": ""},
        {"obs_host": 42},
        {"background_path": ["synthetic.png"]},
        {"level_dir": 42},
        {"adofaitools_token": {"backup_excluded": True}},
        {"adofaitools_mod_bindings": []},
        {"adofaitools_mod_bindings": {"game": {"MOD/example": 42}}},
        {"pending_update": []},
        {"pending_update": {"payload": {"size": float("nan")}}},
        {"update_repo": "not a repository"},
        {"window_rect": [0, 0, 0, 640]},
        {"window_rect": [0, 0, "1280", 860]},
        {"window_rect": [0, 0, 1280]},
        {"window_maximized": 1},
    ],
)
def test_validate_settings_rejects_invalid_partial_values(value):
    with pytest.raises(ValueError):
        config.validate_settings(value)


@pytest.mark.parametrize(
    ("field", "boundary_values"),
    [
        ("obs_port", [1, 65535]),
        ("background_strength", [0, 100]),
        ("text_scale", [100, 125, 150, 200]),
        ("update_repo", ["", "DeanClock/ADOFAI-GO"]),
        ("window_rect", [[], [-1920, -100, 960, 640], [0, 0, 1, 1]]),
    ],
)
def test_validate_settings_accepts_documented_boundaries(field, boundary_values):
    for value in boundary_values:
        assert config.validate_settings({field: value}) == {field: value}


def test_save_rejects_invalid_runtime_value_before_replacing_known_good_file(tmp_path):
    path = tmp_path / "settings.json"
    settings = Settings(path)
    settings.set("auto_check_updates", False)
    settings.save()
    before = path.read_bytes()

    settings.set("obs_port", 70000)

    with pytest.raises(ValueError):
        settings.save()
    assert path.read_bytes() == before
    assert not list(tmp_path.glob("settings.json.*.tmp"))


def test_corrupt_json_is_preserved_before_next_save(tmp_path):
    path = tmp_path / "settings.json"
    original = b'{"theme":"light","default_tags":["synthetic-truncated"'
    path.write_bytes(original)

    settings = Settings(path)

    assert settings.recovery_error
    assert settings.get("theme") == "dark"
    assert path.read_bytes() == original

    settings.set("auto_check_updates", False)
    settings.save()

    backup = Path(settings.recovery_backup_path)
    assert backup.name.startswith("settings.json.recovery-")
    assert backup.name.endswith(".bak")
    assert backup.read_bytes() == original
    assert Settings(path).get("auto_check_updates") is False
    assert not settings.recovery_error


def test_invalid_typed_field_is_repaired_in_memory_and_preserved_on_save(tmp_path):
    path = tmp_path / "settings.json"
    original = json.dumps({"default_tags": 42, "theme": "light"}).encode("utf-8")
    path.write_bytes(original)

    settings = Settings(path)

    assert settings.recovery_error
    assert settings.get("default_tags") == DEFAULT_SETTINGS["default_tags"]
    assert settings.get("theme") == "light"
    assert path.read_bytes() == original

    settings.save()

    backup = Path(settings.recovery_backup_path)
    assert backup.read_bytes() == original
    assert Settings(path).get("default_tags") == DEFAULT_SETTINGS["default_tags"]


def test_unreadable_settings_cannot_be_overwritten(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    original = b'{"theme":"light"}'
    path.write_bytes(original)
    read_bytes = Path.read_bytes

    def fail_settings_read(candidate):
        if candidate == path:
            raise PermissionError("synthetic unreadable settings")
        return read_bytes(candidate)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", fail_settings_read)
        settings = Settings(path)

    assert settings.recovery_error
    assert settings.recovery_backup_path == ""
    with pytest.raises(OSError):
        settings.save()
    assert path.read_bytes() == original


def test_recovery_backup_failure_leaves_original_untouched(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    original = b'{"default_tags":42}'
    path.write_bytes(original)
    settings = Settings(path)
    original_open = Path.open

    def fail_backup_open(candidate, mode="r", *args, **kwargs):
        if candidate.parent == tmp_path and ".recovery-" in candidate.name and mode == "xb":
            raise PermissionError("synthetic recovery backup failure")
        return original_open(candidate, mode, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", fail_backup_open)
        with pytest.raises(OSError):
            settings.save()

    assert path.read_bytes() == original
    assert not list(tmp_path.glob("settings.json.*.tmp"))


def test_external_change_after_damaged_load_blocks_overwrite(tmp_path):
    path = tmp_path / "settings.json"
    path.write_bytes(b'{"default_tags":42}')
    settings = Settings(path)
    replacement = b'{"theme":"light","default_tags":["external"]}'
    path.write_bytes(replacement)

    with pytest.raises(OSError):
        settings.save()

    assert path.read_bytes() == replacement
    assert not list(tmp_path.glob("settings.json.recovery-*.bak"))
    assert not list(tmp_path.glob("settings.json.*.tmp"))


def test_failed_replace_cleans_temp_file_and_retry_preserves_original(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    original = b'{"default_tags":42}'
    path.write_bytes(original)
    settings = Settings(path)
    replace = Path.replace

    def fail_replace(candidate, target):
        if candidate.parent == tmp_path and target == path:
            raise PermissionError("synthetic replace failure")
        return replace(candidate, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", fail_replace)
        with pytest.raises(OSError):
            settings.save()

    assert path.read_bytes() == original
    assert not list(tmp_path.glob("settings.json.*.tmp"))
    assert settings.recovery_error

    settings.save()

    assert Path(settings.recovery_backup_path).read_bytes() == original
    assert not list(tmp_path.glob("settings.json.*.tmp"))
    assert Settings(path).get("default_tags") == DEFAULT_SETTINGS["default_tags"]


def test_missing_file_saves_without_recovery_backup(tmp_path):
    path = tmp_path / "settings.json"
    settings = Settings(path)

    assert not settings.recovery_error
    settings.set("theme", "light")
    settings.save()

    assert not list(tmp_path.glob("settings.json.recovery-*.bak"))
    assert Settings(path).get("theme") == "light"
