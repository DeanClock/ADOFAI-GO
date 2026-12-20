"""首次选择常用功能时的动态说明与窄窗容纳。"""

from itertools import combinations

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from adofai_publisher.modules import DEFAULT_ACTIONS, MODULES, PRESETS
from adofai_publisher.ui import theme
from adofai_publisher.ui.module_dialog import ModuleDialog


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def test_onboarding_guide_tracks_presets_and_custom_modules(app):
    dialog = ModuleDialog(MODULES, DEFAULT_ACTIONS, onboarding=True)
    assert "设置 → 功能与个性化" in dialog.intro.text()
    assert "F1 查看帮助" in dialog.intro.text()
    assert dialog.guide.objectName() == "CardHint"
    assert dialog.guide.wordWrap()
    assert dialog.guide.accessibleName() == "当前方案说明"
    assert dialog.preset.currentText() == "完整体验"
    assert all(check.isChecked() for check in dialog.checks.values())
    assert dialog._keys == list(DEFAULT_ACTIONS)

    expected = {
        "轻量游玩": ("本地谱面", "无需登录", "导入"),
        "谱面探索": ("在线找谱", "下载", "本地谱面", "模组管理"),
        "视频创作": ("找谱", "工作台", "OBS", "文案"),
        "完整体验": ("首页", "快速上手", "视频投稿"),
    }
    for name, phrases in expected.items():
        dialog.preset.setCurrentText(name)
        assert all(dialog.checks[key].isChecked() for key in PRESETS[name])
        text = dialog.guide.text()
        for phrase in phrases:
            assert phrase in text

    dialog.preset.setCurrentText("轻量游玩")
    dialog.checks["mods"].click()
    assert dialog.preset.currentText() == "自定义"
    text = dialog.guide.text()
    assert "本地谱面" in text and "模组管理" in text
    assert "工作台" not in text and "在线找谱" not in text

    dialog.checks["create"].click()
    text = dialog.guide.text()
    assert "视频" in text and "工作台" in text
    assert "在线找谱" not in text and "投稿" not in text

    dialog.checks["publish"].click()
    text = dialog.guide.text()
    assert "投稿" in text and "设置" in text and "工作台" in text

    dialog.preset.setCurrentText("轻量游玩")
    dialog.checks["local"].click()
    assert not any(check.isChecked() for check in dialog.checks.values())
    assert dialog.preset.currentText() == "自定义"
    text = dialog.guide.text()
    assert "未启用功能" in text and "设置 → 功能与个性化" in text


def test_every_valid_module_combination_updates_guide(app):
    dialog = ModuleDialog([], [], onboarding=True)
    valid = []
    texts = []
    for count in range(len(MODULES) + 1):
        for keys in combinations(MODULES, count):
            enabled = frozenset(keys)
            if "publish" in enabled and "create" not in enabled:
                continue
            valid.append(enabled)
            dialog._set_modules(enabled)
            name = next((name for name, preset in PRESETS.items() if preset == enabled), "自定义")
            assert dialog.preset.currentText() == name
            assert dialog.guide.text().strip()
            assert len(dialog.guide.text()) <= 65
            texts.append(dialog.guide.text())
            if not enabled:
                assert "未启用功能" in dialog.guide.text()
            elif name == "自定义":
                for key, keywords in {
                    "local": ("本地谱面",),
                    "online": ("在线找谱",),
                    "mods": ("模组",),
                    "create": ("工作台",),
                    "publish": ("投稿",),
                }.items():
                    if key in enabled:
                        assert any(word in dialog.guide.text() for word in keywords)
    assert len(valid) == 24
    assert len(set(texts)) == len(valid)


def test_dependency_retry_still_updates_guide(app, monkeypatch):
    dialog = ModuleDialog(["local"], ["game"], onboarding=True)
    assert dialog.preset.currentText() == "轻量游玩"
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.No)
    dialog.checks["publish"].click()
    assert dialog.enabled == frozenset({"local"})
    assert dialog._enabled == frozenset({"local"})
    assert not dialog.checks["publish"].isChecked()
    assert dialog.guide.text() == ModuleDialog(
        ["local"], ["game"], onboarding=True
    ).guide.text()

    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    dialog.checks["publish"].click()
    assert {"create", "publish"} <= dialog._enabled
    assert dialog.preset.currentText() == "自定义"
    text = dialog.guide.text()
    assert "视频" in text and "投稿" in text


def test_defaults_save_skip_and_regular_mode_are_unchanged(app):
    dialog = ModuleDialog(["local"], ["game"], onboarding=True)
    assert dialog.preset.currentText() == "轻量游玩"
    assert [key for key, check in dialog.checks.items() if check.isChecked()] == ["local"]
    dialog.save.click()
    assert dialog.enabled == frozenset({"local"})
    assert dialog.actions == ("game",)

    skipped = ModuleDialog([], [], onboarding=True)
    assert skipped.preset.currentText() == "自定义"
    skipped.cancel.click()
    assert skipped.enabled == frozenset(MODULES)
    assert skipped.actions == DEFAULT_ACTIONS

    regular = ModuleDialog(["local"], ["game"])
    assert regular.guide is None
    assert "F1" not in regular.intro.text()
    regular.preset.setCurrentText("谱面探索")
    assert [key for key, check in regular.checks.items() if check.isChecked()] == [
        key for key in MODULES if key in PRESETS["谱面探索"]
    ]


@pytest.mark.parametrize("mode", ["dark", "light"])
@pytest.mark.parametrize("scale", [100, 125])
def test_onboarding_guide_fits_small_window(app, mode, scale):
    previous = theme.text_scale()
    try:
        theme.set_text_scale(scale)
        dialog = ModuleDialog(MODULES, [], onboarding=True)
        dialog.setStyleSheet(theme.build_qss(mode))
        dialog.show()
        for size in ((960, 640), (1280, 860), (960, 640)):
            dialog.resize(*size)
            for name in PRESETS:
                dialog.preset.setCurrentText(name)
                assert_onboarding_fit(app, dialog, size)
            dialog.checks["mods"].click()
            assert dialog.preset.currentText() == "自定义"
            assert "工作台" in dialog.guide.text()
            assert_onboarding_fit(app, dialog, size)
            dialog.preset.setCurrentText("轻量游玩")
            dialog.checks["local"].click()
            assert dialog.preset.currentText() == "自定义"
            assert "未启用功能" in dialog.guide.text()
            assert_onboarding_fit(app, dialog, size)
        dialog.close()
    finally:
        theme.set_text_scale(previous)


def assert_onboarding_fit(app, dialog, size):
    for _ in range(5):
        app.processEvents()
    assert (dialog.width(), dialog.height()) == size
    assert dialog.guide.isVisible()
    assert dialog.guide.width() > 0
    assert dialog.guide.height() >= dialog.guide.heightForWidth(dialog.guide.width())
    assert dialog.guide.parentWidget().rect().contains(dialog.guide.geometry())
    assert dialog.intro.height() >= dialog.intro.heightForWidth(dialog.intro.width())
    assert dialog.scroll.horizontalScrollBar().maximum() == 0
    dialog.scroll.ensureWidgetVisible(dialog.guide)
    for _ in range(2):
        app.processEvents()
    for button in (dialog.restore, dialog.cancel, dialog.save):
        assert button.isVisible()
        assert button.width() >= button.minimumSizeHint().width()
        assert button.parentWidget().rect().contains(button.geometry())
        assert not dialog.scroll.geometry().intersects(button.geometry())
