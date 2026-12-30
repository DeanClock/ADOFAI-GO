"""外观的文件边界、事务保存、背景绘制与主题跟随。全部图片均由测试生成。"""

from __future__ import annotations

import json
import struct
import zlib
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication, QFrame, QLineEdit, QPushButton, QVBoxLayout

from adofai_publisher.config import Settings
from adofai_publisher.ui import appearance, theme
from adofai_publisher.ui.interactions import animations_enabled, set_reduce_motion
from adofai_publisher.ui.shell import SideBar, StatusSpinner


@pytest.fixture
def app():
    app = QApplication.instance() or QApplication([])
    yield app
    theme.apply_appearance({"theme": "dark"}, app)
    app.processEvents()


def _image(path, width=240, height=120, color="#ff0000"):
    image = QImage(width, height, QImage.Format.Format_ARGB32)
    image.fill(QColor(color))
    assert image.save(str(path))
    return path


def test_old_defaults_and_new_appearance_roundtrip(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"theme": "dark"}), encoding="utf-8")
    settings = Settings(path)
    assert appearance.normalize_appearance(settings) == {
        "accent_color": "", "background_motion": "off", "background_mask": 0, "background_blur": 0,
        "theme": "dark", "text_scale": 100, "reduce_motion": False,
        "background_path": "", "background_fit": "cover", "background_strength": 20,
    }
    settings.update({"theme": "system", "text_scale": 200, "reduce_motion": True,
                     "background_fit": "contain", "background_strength": 100})
    settings.save()
    assert appearance.normalize_appearance(Settings(path)) == appearance.normalize_appearance(settings)


def test_invalid_appearance_values_are_normalized_without_reading_files(tmp_path, monkeypatch):
    monkeypatch.setattr(appearance, "load_background", lambda _: pytest.fail("normalization must not load files"))
    values = appearance.normalize_appearance({"theme": "bogus", "text_scale": "bad",
        "reduce_motion": "false", "background_path": [], "background_fit": "stretch",
        "background_strength": 500})
    assert values == {"theme": "dark", "text_scale": 100, "reduce_motion": False,
                      "background_path": "", "background_fit": "cover", "background_strength": 100,
                      "accent_color": "", "background_motion": "off", "background_mask": 0, "background_blur": 0}


@pytest.mark.parametrize("suffix", [".png", ".jpg", ".jpeg", ".webp"])
def test_static_formats_and_managed_copy(tmp_path, monkeypatch, suffix):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path / "profile"))
    source = _image(tmp_path / f"source{suffix}")
    original = source.read_bytes()
    loaded = appearance.load_background(source)
    assert (loaded.width(), loaded.height()) == (240, 120)
    managed = Path(appearance.commit_background(source))
    assert managed.parent == tmp_path / "profile" / "appearance"
    assert managed.suffix == ".png"
    assert source.read_bytes() == original
    source.unlink()  # 模拟用户移动原图，已保存背景仍能读取。
    assert not appearance.load_background(managed).isNull()


def test_large_image_is_rejected_before_decode_and_cache_is_bounded(tmp_path):
    excessive = _image(tmp_path / "too-many-pixels.png", 4001, 4000)
    with pytest.raises(appearance.BackgroundError, match="1600"):
        appearance.load_background(excessive)
    large = _image(tmp_path / "large.png", 5000, 1000)
    loaded = appearance.load_background(large)
    assert max(loaded.width(), loaded.height()) == 4096


def test_size_format_corruption_and_animation_are_rejected(tmp_path):
    oversized = tmp_path / "oversized.png"
    with oversized.open("wb") as stream:
        stream.truncate(appearance.MAX_BACKGROUND_BYTES + 1)
    with pytest.raises(appearance.BackgroundError, match="20 MiB"):
        appearance.load_background(oversized)
    broken = tmp_path / "broken.png"
    broken.write_bytes(b"not an image")
    with pytest.raises(appearance.BackgroundError):
        appearance.load_background(broken)
    disguised = tmp_path / "vector.png"
    disguised.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"/>')
    with pytest.raises(appearance.BackgroundError):
        appearance.load_background(disguised)
    animated = _image(tmp_path / "animated.png")
    data = animated.read_bytes()
    chunk_data = struct.pack(">II", 2, 0)
    chunk = b"acTL" + chunk_data
    # IHDR 后插入合法 APNG 动画控制块；即使没有帧，也必须拒绝动画声明。
    animated.write_bytes(data[:33] + struct.pack(">I", len(chunk_data)) + chunk
                         + struct.pack(">I", zlib.crc32(chunk)) + data[33:])
    with pytest.raises(appearance.BackgroundError, match="动画"):
        appearance.load_background(animated)


def test_failed_atomic_commit_preserves_saved_background(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path / "profile"))
    first = _image(tmp_path / "old.png")
    old = Path(appearance.commit_background(first))
    original = old.read_bytes()
    second = _image(tmp_path / "new.png", color="#00ff00")
    class FailingSave:
        def __init__(self, path):
            self.path = path
        def open(self, _mode):
            return True
        def write(self, value):
            return len(value)
        def commit(self):
            return False
        def cancelWriting(self):
            pass
    monkeypatch.setattr(appearance, "QSaveFile", FailingSave)
    with pytest.raises(appearance.BackgroundError, match="原背景已保留"):
        appearance.commit_background(second)
    assert old.read_bytes() == original
    assert len(list(old.parent.iterdir())) == 1


def test_preview_cancel_fit_strength_and_opaque_content(tmp_path, app):
    path = _image(tmp_path / "background.png")
    root = appearance.BackgroundWidget()
    root.setObjectName("AppRoot")
    root.resize(200, 200)
    theme.apply_appearance({"theme": "dark"}, app)
    root.set_appearance({})
    root.show()
    app.processEvents()
    default_pixel = root.grab().toImage().pixelColor(100, 10)
    base_pixel = root.grab().toImage().pixelColor(100, 100)
    root.set_preview(path, "contain", 100)
    app.processEvents()
    assert root.grab().toImage().pixelColor(100, 10) == default_pixel
    assert root.grab().toImage().pixelColor(100, 100).name() == "#ff0000"
    root.set_preview(path, "cover", 100)
    assert root.grab().toImage().pixelColor(100, 10).name() == "#ff0000"
    root.set_preview(path, "cover", 20)
    mixed = root.grab().toImage().pixelColor(100, 100)
    # 以未叠加的主题底色核对 20% 图片，不依赖某一套背景颜色。
    for actual, base, overlay in zip(mixed.getRgb()[:3], base_pixel.getRgb()[:3], (255, 0, 0)):
        assert actual == pytest.approx(base * .8 + overlay * .2, abs=2)
    root.set_appearance({})  # 取消预览，恢复原背景，不触发任何设置写入。
    assert root.grab().toImage().pixelColor(100, 10) == default_pixel
    root.set_preview(path, "cover", 100)
    layout = QVBoxLayout(root)
    content = QFrame()
    content.setObjectName("Card")
    layout.addWidget(content)
    app.processEvents()
    assert root.grab().toImage().pixelColor(100, 100).name() == theme.tokens().surface.lower()
    root.set_appearance({"background_path": str(tmp_path / "missing.png")})
    assert root._image.isNull()
    root.close()
    root.deleteLater()


@pytest.mark.parametrize("scale", [100, 125, 150, 200])
def test_font_roles_scale_together_without_changing_palette(app, scale):
    theme.apply_appearance({"theme": "light", "text_scale": scale}, app)
    assert theme.role_font("body").pointSizeF() == pytest.approx(11 * scale / 100)
    assert theme.role_font("caption").pointSizeF() == pytest.approx(10 * scale / 100)
    assert theme.role_font("page_title").pointSizeF() == pytest.approx(16 * scale / 100)
    assert theme.role_font("display").pointSizeF() == pytest.approx(20 * scale / 100)
    assert f"font-size: {11 * scale / 100:g}pt" in theme.build_qss("light") or f"font-size: {11 * scale / 100}pt" in theme.build_qss("light")
    assert theme.active_theme() == "light"


def test_system_preference_reacts_to_runtime_scheme_without_duplicate_listeners(app, monkeypatch):
    actual = ["dark"]
    real_resolve = theme.resolve_theme
    monkeypatch.setattr(theme, "resolve_theme", lambda preference, app=None: actual[0] if preference == "system" else real_resolve(preference, app))
    seen = []
    theme.theme_bus().changed.connect(seen.append)
    try:
        theme.apply_theme("system", app)
        slot = app._adofai_system_theme_slot
        theme.apply_theme("system", app)
        assert app._adofai_system_theme_slot is slot
        actual[0] = "light"
        slot(Qt.ColorScheme.Light)
        assert theme.active_theme() == "light" and seen == ["light"]
        theme.apply_theme("dark", app)
        slot(Qt.ColorScheme.Light)
        assert theme.active_theme() == "dark"
        assert all(name in ("light", "dark") for name in seen)
    finally:
        theme.theme_bus().changed.disconnect(seen.append)


def test_first_application_initializes_native_scheme_even_when_dark_is_already_active(app, monkeypatch):
    theme.set_active_theme("dark")
    monkeypatch.delattr(app, "_adofai_theme_preference", raising=False)
    requested = []
    monkeypatch.setattr(theme, "_apply_color_scheme", lambda application, preference: requested.append(preference))
    theme.apply_theme("dark", app)
    assert requested == ["dark"]


def test_primary_and_body_controls_grow_with_text(app):
    heights = []
    for scale in (100, 200):
        theme.apply_appearance({"text_scale": scale}, app)
        field, secondary, primary = QLineEdit(), QPushButton("普通操作"), QPushButton("主要操作")
        primary.setObjectName("PrimaryButton")
        for widget in (field, secondary, primary):
            widget.ensurePolished()
        sizes = [widget.sizeHint().height() for widget in (field, secondary, primary)]
        assert min(sizes[:2]) >= 36
        assert sizes[2] >= 40
        assert all(widget.sizeHint().height() >= widget.fontMetrics().height() for widget in (field, secondary, primary))
        heights.append(sizes)
        for widget in (field, secondary, primary):
            widget.deleteLater()
    assert all(large > small for large, small in zip(heights[1], heights[0]))


def test_text_and_status_colors_on_opaque_content_meet_aa():
    def luminance(color):
        channels = [int(color[index:index + 2], 16) / 255 for index in (1, 3, 5)]
        linear = [value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4 for value in channels]
        return sum(value * weight for value, weight in zip(linear, (0.2126, 0.7152, 0.0722)))
    def contrast(first, second):
        low, high = sorted((luminance(first), luminance(second)))
        return (high + 0.05) / (low + 0.05)
    for name in ("light", "dark"):
        tokens = theme.tokens(name)
        for role in ("ink", "ink_muted", "ink_faint", "success", "warning", "danger"):
            assert contrast(getattr(tokens, role), tokens.surface) >= 4.5, (name, role)
        for state in ("clay", "clay_hover", "clay_pressed"):
            assert contrast(tokens.on_accent, getattr(tokens, state)) >= 4.5, (name, state)


def test_reduce_motion_setting_and_environment_override(app, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "windows")
    monkeypatch.delenv("ADOFAI_REDUCE_MOTION", raising=False)
    try:
        set_reduce_motion(True)
        assert animations_enabled() is False
        monkeypatch.setenv("ADOFAI_REDUCE_MOTION", "0")
        assert animations_enabled() is True
        set_reduce_motion(False)
        monkeypatch.setenv("ADOFAI_REDUCE_MOTION", "1")
        assert animations_enabled() is False
        monkeypatch.setenv("ADOFAI_REDUCE_MOTION", "0")
        monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
        assert animations_enabled() is False
    finally:
        set_reduce_motion(False)


def test_compact_sidebar_keeps_all_destinations_and_can_expand(app):
    items = [(key, label) for key, label in (("home", "首页"), ("workspace", "制作"),
        ("preview", "预览"), ("history", "历史"), ("library", "谱面库"), ("umm", "模组"), ("settings", "设置"))]
    sidebar = SideBar(items)
    sidebar.set_current("library")
    sidebar.set_compact(True)
    assert sidebar.width() == 64
    assert len(sidebar.buttons) == 7
    assert sidebar.buttons["library"].isChecked()
    assert all(label in sidebar.buttons[key].toolTip() for key, label in items)
    assert all(button.accessibleName() for button in sidebar.buttons.values())
    sidebar.toggle_button.click()
    assert sidebar.width() == 216 and not sidebar.is_compact()
    assert sidebar.buttons["library"].isChecked()
    sidebar.deleteLater()


def test_reduce_motion_leaves_busy_status_visible_without_repetitive_motion(app):
    spinner = StatusSpinner()
    spinner.set_busy(True)
    assert not spinner.isHidden()
    assert not spinner.is_spinning()  # 离屏平台同样禁用动效。
    spinner.deleteLater()
