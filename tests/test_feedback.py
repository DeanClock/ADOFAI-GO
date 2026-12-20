import builtins
import getpass
import platform
import socket
from pathlib import Path

import PySide6
import pytest

import adofai_publisher.feedback as feedback
from adofai_publisher import __version__
from adofai_publisher.feedback import build_feedback, page_label
from adofai_publisher.modules import NAV_LABELS


@pytest.mark.parametrize("page", list(NAV_LABELS))
def test_page_label_uses_nav_labels(page):
    assert page_label(page) == NAV_LABELS[page]


@pytest.mark.parametrize(
    ("page", "section", "expected"),
    [
        ("settings", "appearance", "设置 · 外观"),
        ("settings", "publishing", "设置 · 投稿与文案"),
        ("settings", "accounts", "设置 · 账号与浏览器"),
        ("settings", "game", "设置 · 谱面与游戏"),
        ("settings", "obs", "设置 · OBS 录制"),
        ("settings", "data", "设置 · 数据安全"),
        ("settings", "about", "设置 · 更新与关于"),
        ("settings", "modules", "设置 · 功能与个性化"),
        ("library", "local", "谱面库 · 本地谱面"),
        ("library", "online", "谱面库 · 在线找谱"),
        ("workspace", "video", "工作台 · 视频与封面"),
        ("workspace", "performance", "工作台 · 谱面与成绩"),
        ("workspace", "publish", "工作台 · 文案与发布"),
        ("umm", "local", "模组 · UMM 与本地模组"),
        ("umm", "online", "模组 · ADOFAI Tools 在线资源"),
    ],
)
def test_page_label_supports_whitelisted_sections(page, section, expected):
    assert page_label(page, section) == expected


def test_page_label_ignores_unknown_or_mismatched_section_without_echo():
    secret = "synthetic-secret-section"
    assert page_label("settings", secret) == "设置"
    assert page_label("settings", "local") == "设置"
    assert page_label("home", "appearance") == "首页"
    assert page_label("workspace", "score") == "工作台"
    assert page_label("library", "performance") == "谱面库"


def test_page_label_never_echoes_unknown_page_or_non_string_inputs():
    secret = "C:\\Users\\SyntheticUser\\private"
    assert page_label(secret) == "其他页面"
    assert page_label(secret, "appearance") == "其他页面"
    assert secret not in page_label(secret, "appearance")
    assert page_label(["settings"]) == "其他页面"
    assert page_label(None, {"appearance": "x"}) == "其他页面"
    assert page_label("settings", ["appearance"]) == "设置"
    assert page_label("settings", None) == "设置"


def test_problem_template_contains_version_page_and_fillable_prompts():
    text = build_feedback("settings", "appearance")
    assert f"ADOFAI GO v{__version__} 问题反馈" in text
    assert "页面：设置 · 外观" in text
    for field in (
        "复现步骤：",
        "1. ",
        "2. ",
        "3. ",
        "预期结果：",
        "实际结果：",
        "发生频率：",
        "其他补充：",
    ):
        assert field in text
    assert "使用场景：" not in text
    assert "希望改进：" not in text


def test_workspace_performance_and_suggestion_template():
    text = build_feedback(
        "workspace", "performance", suggestion=True
    )
    assert "建议反馈" in text
    assert "页面：工作台 · 谱面与成绩" in text
    assert "使用场景：" in text
    assert "希望改进：" in text
    assert "复现步骤：" not in text
    assert "发生频率：" not in text
    assert "谱面与成绩" not in build_feedback("workspace", "score")
    assert "score" not in build_feedback("workspace", "score")


@pytest.mark.parametrize("page", ["workspace", "settings", "library", "umm"])
def test_unknown_or_wrong_section_is_not_echoed(page):
    secret = "synthetic-token-value"
    text = build_feedback(page, secret)
    assert NAV_LABELS[page] in text
    assert secret not in text
    assert "token" not in text.lower()


@pytest.mark.parametrize("value", [False, None, 1, "true", [1], {"enabled": True}])
def test_diagnostics_requires_true_identity(value):
    text = build_feedback("home", diagnostics=value)
    assert "环境摘要" not in text
    assert "平台：" not in text
    assert "Python：" not in text
    assert "PySide6：" not in text


@pytest.mark.parametrize("value", [False, None, 1, "yes"])
def test_suggestion_requires_true_identity(value):
    text = build_feedback("home", suggestion=value)
    assert "问题反馈" in text
    assert "复现步骤：" in text
    assert "希望改进：" not in text


def test_diagnostics_contains_only_normalized_environment_summary(monkeypatch):
    monkeypatch.setattr(feedback.sys, "platform", "win32")
    monkeypatch.setattr(feedback.sys, "maxsize", 2**63 - 1)
    monkeypatch.setattr(feedback.platform, "python_version", lambda: "3.13.7")
    monkeypatch.setattr(feedback.PySide6, "__version__", "6.9.2")
    monkeypatch.setattr(feedback.sys, "frozen", True, raising=False)

    text = build_feedback("settings", "about", diagnostics=True)

    assert "页面：设置 · 更新与关于" in text
    assert "环境摘要（由本机模板附加）：" in text
    assert "平台：Windows" in text
    assert "架构：64 位" in text
    assert "运行方式：打包运行" in text
    assert "Python：3.13.7" in text
    assert "PySide6：6.9.2" in text


@pytest.mark.parametrize(
    ("maxsize", "expected"),
    [
        (2**63 - 1, "64 位"),
        (2**31 - 1, "32 位"),
    ],
)
def test_architecture_is_whitelisted(monkeypatch, maxsize, expected):
    monkeypatch.setattr(feedback.sys, "maxsize", maxsize)
    text = build_feedback("home", diagnostics=True)
    assert f"架构：{expected}" in text


def test_diagnostics_normalizes_untrusted_values_without_echo(monkeypatch):
    secret = "synthetic-private-host-or-token"
    monkeypatch.setattr(feedback.sys, "platform", secret)
    monkeypatch.setattr(feedback.platform, "python_version", lambda: secret)
    monkeypatch.setattr(feedback.PySide6, "__version__", secret)
    text = build_feedback("home", diagnostics=True)
    assert secret not in text
    assert "平台：其他" in text
    assert "Python：未知" in text
    assert "PySide6：未知" in text


def test_diagnostics_does_not_use_identifying_or_data_sources(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("feedback must not read personal or host data")

    monkeypatch.setattr(feedback.platform, "platform", forbidden)
    monkeypatch.setattr(feedback.platform, "node", forbidden)
    monkeypatch.setattr(feedback.platform, "machine", forbidden)
    monkeypatch.setattr(feedback.platform, "uname", forbidden)
    monkeypatch.setattr(socket, "gethostname", forbidden)
    monkeypatch.setattr(getpass, "getuser", forbidden)
    monkeypatch.setattr(Path, "home", forbidden)
    monkeypatch.setattr(builtins, "open", forbidden)

    text = build_feedback("home", diagnostics=True)

    assert "环境摘要（由本机模板附加）：" in text
    assert "平台：" in text
    assert "运行方式：" in text


def test_unknown_page_and_section_are_not_echoed(monkeypatch):
    monkeypatch.setattr(feedback, "__version__", "9.8.7")
    page = "C:\\Users\\SyntheticUser\\secret page"
    section = "token=synthetic-private-value"
    text = build_feedback(page, section, diagnostics=False)
    assert "ADOFAI GO v9.8.7 问题反馈" in text
    assert "页面：其他页面" in text
    assert page not in text
    assert section not in text
    assert "SyntheticUser" not in text
    assert "synthetic-private-value" not in text
