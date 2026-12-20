from itertools import combinations

import pytest
from PySide6.QtWidgets import QApplication, QPushButton

from adofai_publisher.modules import MODULES
from adofai_publisher.ui import theme
from adofai_publisher.ui.home_guide import HomeGuide


@pytest.fixture
def guide():
    app = QApplication.instance() or QApplication([])
    yield HomeGuide()
    app.processEvents()


def visible(guide):
    return {b.text(): b for b in guide.findChildren(QPushButton) if not b.isHidden()}


def test_module_combinations(guide):
    for count in range(len(MODULES) + 1):
        for enabled in combinations(MODULES, count):
            guide.set_modules(())
            guide.set_modules(enabled)
            routes = []
            if "local" in enabled or "mods" in enabled:
                routes.append("游玩")
            if "online" in enabled:
                routes.append("找谱")
            if "create" in enabled:
                routes.append("创作")
            buttons = visible(guide)
            assert [k for k, b in buttons.items() if b.isCheckable()] == routes
            assert [k for k, b in buttons.items() if b.isChecked()] == routes[:1]
            if not routes:
                assert not buttons
                assert "功能与个性化" in guide._steps.text()
            for route in routes:
                buttons[route].click()
                actions = set(visible(guide)) - set(routes)
                expected = set()
                if route == "游玩":
                    if "local" in enabled:
                        expected.update(("本地谱面", "打开 ADOFAI"))
                    if "mods" in enabled:
                        expected.add("模组管理")
                elif route == "找谱":
                    expected.add("在线找谱")
                    if "local" in enabled:
                        expected.add("本地谱面")
                else:
                    expected.update(("去工作台", "文案预览", "OBS 设置", "启动 OBS"))
                    if "publish" in enabled:
                        expected.add("设置")
                assert actions == expected
                text = guide._steps.text()
                assert ("投稿" in text) == ("设置" in expected)
                assert ("本地谱面" in text) == ("本地谱面" in expected)
                assert ("模组" in text) == ("模组管理" in expected)


def test_route_switch_and_connections(guide):
    events = []
    guide.actionRequested.connect(events.append)
    direct = []
    for button in (guide.guide_launch_button, guide.guide_workspace_button,
                   guide.guide_obs_settings_button, guide.guide_obs_launch_button):
        button.clicked.connect(lambda checked=False, b=button: direct.append(b.text()))
    visible(guide)["本地谱面"].click()
    visible(guide)["模组管理"].click()
    visible(guide)["打开 ADOFAI"].click()
    visible(guide)["找谱"].click()
    visible(guide)["在线找谱"].click()
    visible(guide)["创作"].click()
    guide.guide_obs_launch_button.setEnabled(False)
    guide.set_modules({"online", "create"})
    assert visible(guide)["创作"].isChecked()
    assert not visible(guide)["启动 OBS"].isEnabled()
    guide.guide_obs_launch_button.setEnabled(True)
    guide.set_modules(MODULES)
    for name in ("去工作台", "OBS 设置", "启动 OBS", "文案预览", "设置"):
        visible(guide)[name].click()
    guide.set_modules({"online", "publish"})
    assert visible(guide)["找谱"].isChecked()
    assert events == ["library", "mods", "online", "preview", "settings"]
    assert direct == ["打开 ADOFAI", "去工作台", "OBS 设置", "启动 OBS"]


@pytest.mark.parametrize("mode", ["dark", "light"])
@pytest.mark.parametrize("scale", [100, 125])
def test_wrapping(guide, mode, scale):
    previous = theme.text_scale()
    try:
        theme.set_text_scale(scale)
        guide.setStyleSheet(theme.build_qss(mode))
        guide.ensurePolished()
        for route in ("游玩", "找谱", "创作"):
            visible(guide)[route].click()
            for width in (960, 320, 960):
                guide.resize(width, guide.heightForWidth(width))
                # 不显示窗口时 Qt 会推迟 resizeEvent，主动刷新布局。
                guide.layout().invalidate()
                guide.layout().activate()
                assert guide.width() == width
                steps = guide._steps
                assert steps.height() >= steps.heightForWidth(steps.width())
                widgets = [steps, *visible(guide).values()]
                for widget in widgets:
                    assert guide.rect().contains(widget.geometry())
                    if isinstance(widget, QPushButton):
                        assert widget.width() >= widget.sizeHint().width()
                        assert widget.height() >= widget.sizeHint().height()
                for a, b in combinations(widgets, 2):
                    assert not a.geometry().intersects(b.geometry())
    finally:
        theme.set_text_scale(previous)
