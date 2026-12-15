import json
from zipfile import ZipFile

import pytest

from adofai_publisher.config import Settings
from adofai_publisher.data_backup import export_backup
from adofai_publisher.data_restore import (
    RestoreValidationError, _validated_json, inspect_backup, restore_backup,
)
from adofai_publisher.modules import ACTIONS, DEFAULT_ACTIONS, MODULES, PRESETS, ModuleManager


@pytest.mark.parametrize("mask", range(32))
def test_all_module_combinations(tmp_path, mask):
    path = tmp_path / "settings.json"
    enabled = {key for i, key in enumerate(MODULES) if mask & (1 << i)}
    initial = ModuleManager(Settings(path))
    if "publish" in enabled and "create" not in enabled:
        with pytest.raises(ValueError, match="视频创作"):
            initial.apply(enabled, [])
        assert not path.exists()
        return
    actions = tuple(reversed(ACTIONS))[:6]
    initial.apply(enabled, actions)
    manager = ModuleManager(Settings(path))
    assert manager.enabled == enabled
    assert manager.actions == actions
    assert not manager.damaged
    pages = {"home", "settings"}
    visible = {"tasks", "settings"}
    if enabled & {"local", "online"}:
        pages.add("library")
    if "local" in enabled:
        visible.update(("library", "game"))
    if "online" in enabled:
        visible.add("online")
    if "mods" in enabled:
        pages.add("umm")
        visible.add("mods")
    if "create" in enabled:
        pages.update(("workspace", "preview"))
        visible.update(("workspace", "preview"))
    if "publish" in enabled:
        pages.add("history")
        visible.add("history")
    assert set(manager.available_pages()) == pages
    assert manager.available_actions() == tuple(key for key in actions if key in visible)
    manager.apply(enabled, ("game", "library", "online"))
    assert manager.available_actions() == tuple(key for key in manager.actions if key in visible)


def test_lifecycle_preserves_hidden_actions(tmp_path):
    settings = Settings(tmp_path / "settings.json")
    manager = ModuleManager(settings)
    assert len(DEFAULT_ACTIONS) == len(set(DEFAULT_ACTIONS)) == 4
    assert all(isinstance(keys, frozenset) and keys <= MODULES.keys() for keys in PRESETS.values())
    manager.apply({"mods"}, ["settings", "mods"])
    assert manager.ensure_loaded("mods")
    manager.set_enabled("mods", False)
    assert not manager.ensure_loaded("mods")
    assert manager.available_actions() == ("settings",)
    manager.set_enabled("mods", True)
    assert manager.available_actions() == ("settings", "mods")
    manager.shutdown()
    assert ModuleManager(Settings(settings.path)).is_enabled("mods")


def test_save_error_rolls_back(tmp_path):
    settings = Settings(tmp_path / "settings.json")
    manager = ModuleManager(settings)
    settings.save()
    original = settings.path.read_bytes()
    before = settings.as_dict()
    settings.path.with_suffix(".tmp").mkdir()
    with pytest.raises(OSError):
        manager.apply([], [])
    assert settings.as_dict() == before
    assert manager.enabled == frozenset(MODULES)
    assert manager.actions == DEFAULT_ACTIONS
    assert settings.path.read_bytes() == original


def test_damaged_dependency_preserves_other_choices(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({
        "enabled_modules": ["local", "publish"],
        "home_actions": ["history", "game"],
    }), encoding="utf-8")
    manager = ModuleManager(Settings(path))
    assert manager.damaged
    assert manager.enabled == {"local"}
    assert manager.actions == ("history", "game")
    assert manager.available_actions() == ("game",)


def test_reload_legacy_settings_clears_previous_preferences(tmp_path):
    path = tmp_path / "settings.json"
    settings = Settings(path)
    ModuleManager(settings).apply([], [])
    path.write_text("{}", encoding="utf-8")
    settings.load()
    manager = ModuleManager(settings)
    assert manager.enabled == frozenset(MODULES)
    assert manager.actions == DEFAULT_ACTIONS
    assert not manager.damaged


@pytest.mark.parametrize("raw", [
    "{", "[]", '{"enabled_modules":null}', '{"home_actions":[{}]}',
    '{"enabled_modules":["unknown"]}', '{"onboarding_done":"false"}',
    '{"home_actions":["game","game"]}',
])
def test_damaged_settings(tmp_path, raw):
    path = tmp_path / "settings.json"
    path.write_text(raw, encoding="utf-8")
    manager = ModuleManager(Settings(path))
    assert manager.damaged
    assert path.read_text(encoding="utf-8") == raw
    manager.apply([], [])
    assert not manager.damaged
    settings = Settings(path)
    assert settings.get("onboarding_done") is True
    assert ModuleManager(settings).actions == ()


@pytest.mark.parametrize("legacy", [True, False])
def test_backup_roundtrip(tmp_path, legacy):
    source = tmp_path / "source"
    source.mkdir()
    path = source / "settings.json"
    path.write_text(json.dumps({"theme": "light"}), encoding="utf-8")
    if not legacy:
        ModuleManager(Settings(path)).apply({"local"}, ["mods", "library"])
    plan = inspect_backup(export_backup(tmp_path / "backup.zip", source))
    target = tmp_path / "target"
    target.mkdir()
    restore_backup(plan, {"settings.json"}, target)
    settings = Settings(target / "settings.json")
    manager = ModuleManager(settings)
    assert not manager.damaged
    assert manager.enabled == (frozenset(MODULES) if legacy else {"local"})
    assert manager.actions == (DEFAULT_ACTIONS if legacy else ("mods", "library"))
    assert settings.get("onboarding_done") is (not legacy)


def test_legacy_restore_keeps_existing_preferences(tmp_path):
    source = tmp_path / "old"
    source.mkdir()
    (source / "settings.json").write_text('{"theme":"light"}', encoding="utf-8")
    plan = inspect_backup(export_backup(tmp_path / "old.zip", source))
    target = tmp_path / "current"
    target.mkdir()
    path = target / "settings.json"
    ModuleManager(Settings(path)).apply({"local"}, ["game"])
    restore_backup(plan, {"settings.json"}, target)
    restored = ModuleManager(Settings(path))
    assert restored.enabled == {"local"} and restored.actions == ("game",)
    assert Settings(path).get("theme") == "light"


def test_invalid_preferences_rejected_in_backup(tmp_path):
    raw = b'{"home_actions":[{"extra":"unknown"}]}'
    (tmp_path / "settings.json").write_bytes(raw)
    with ZipFile(export_backup(tmp_path / "backup.zip", tmp_path)) as archive:
        assert "settings.json" not in archive.namelist()
        assert json.loads(archive.read("backup-manifest.json"))["skipped"][0]["path"] == "settings.json"
    with pytest.raises(RestoreValidationError):
        _validated_json("settings.json", raw)


def test_presets_and_action_limit(tmp_path):
    assert PRESETS == {
        "轻量游玩": {"local"},
        "谱面探索": {"local", "online", "mods"},
        "视频创作": {"local", "online", "create"},
        "完整体验": {"local", "online", "mods", "create", "publish"},
    }
    manager = ModuleManager(Settings(tmp_path / "settings.json"))
    with pytest.raises(ValueError, match="6"):
        manager.apply(MODULES, tuple(ACTIONS)[:7])
    with pytest.raises(ValueError):
        manager.set_enabled("create", False)
    assert manager.enabled == frozenset(MODULES)
