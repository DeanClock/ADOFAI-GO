import logging

import pytest

from adofai_publisher import browser


class FakeSettings:
    def __init__(self, values=None):
        self.values = values or {}

    def get(self, key):
        return self.values.get(key)


class FakeChromium:
    def __init__(self, reject_no_viewport: bool = False, fail_channels=()):
        self.calls = []
        self.reject_no_viewport = reject_no_viewport
        self.fail_channels = set(fail_channels)

    def launch_persistent_context(self, **kwargs):
        self.calls.append(kwargs)
        if self.reject_no_viewport and "no_viewport" in kwargs:
            raise TypeError(
                "BrowserType.launch_persistent_context() got an unexpected "
                "keyword argument 'no_viewport'"
            )
        if kwargs.get("channel") in self.fail_channels:
            raise RuntimeError(f"channel {kwargs.get('channel')} 启动失败")
        return {"context": True}


class FakePlaywright:
    def __init__(self, chromium):
        self.chromium = chromium


def _settings(tmp_path):
    return FakeSettings({"browser_profile_dir": str(tmp_path / "profile")})


def test_visible_mode_uses_window_viewport(tmp_path):
    chromium = FakeChromium()

    browser.launch_context(FakePlaywright(chromium), _settings(tmp_path), headless=False)

    assert len(chromium.calls) == 1
    kwargs = chromium.calls[0]
    assert kwargs["no_viewport"] is True
    assert "viewport" not in kwargs
    assert kwargs["headless"] is False
    assert kwargs["channel"] == "chrome"
    assert "--start-maximized" in kwargs["args"]
    assert "--window-position=0,0" in kwargs["args"]


def test_headless_mode_keeps_fixed_viewport(tmp_path):
    chromium = FakeChromium()

    browser.launch_context(FakePlaywright(chromium), _settings(tmp_path), headless=True)

    assert len(chromium.calls) == 1
    kwargs = chromium.calls[0]
    assert "no_viewport" not in kwargs
    assert kwargs["viewport"] == {"width": 1440, "height": 900}
    assert kwargs["headless"] is True
    assert "--window-position=0,0" not in kwargs["args"]


def test_visible_mode_falls_back_when_no_viewport_unsupported(tmp_path, caplog):
    chromium = FakeChromium(reject_no_viewport=True)

    with caplog.at_level(logging.WARNING, logger=browser.__name__):
        result = browser.launch_context(
            FakePlaywright(chromium), _settings(tmp_path), headless=False
        )

    assert result == {"context": True}
    assert len(chromium.calls) == 2
    assert chromium.calls[0]["no_viewport"] is True
    fallback = chromium.calls[1]
    assert "no_viewport" not in fallback
    assert fallback["viewport"] == {"width": 1440, "height": 900}
    assert fallback["headless"] is False
    assert "--start-maximized" in fallback["args"]
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "no_viewport" in warnings[0].getMessage()


def test_fallback_keeps_channel_retry_behaviour(tmp_path):
    chromium = FakeChromium(reject_no_viewport=True, fail_channels={"chrome", "msedge", None})

    with pytest.raises(RuntimeError) as excinfo:
        browser.launch_context(FakePlaywright(chromium), _settings(tmp_path), headless=False)

    # chrome 两种写法都失败后继续尝试下一个渠道，回退只发生一次
    assert [call.get("channel") for call in chromium.calls] == ["chrome", "chrome", "msedge", None]
    assert "msedge" in str(excinfo.value)


def _assert_sandboxed_calls(chromium, profile):
    assert chromium.calls
    for call in chromium.calls:
        assert call.get("chromium_sandbox") is True
        assert call["user_data_dir"] == str(profile)
        assert "ignore_default_args" not in call
        assert not any("sandbox" in arg for arg in call["args"])


@pytest.mark.parametrize("headless", [False, True])
@pytest.mark.parametrize("channel", ["chrome", "msedge", browser.BUNDLED_CHANNEL_LABEL])
@pytest.mark.parametrize("reject_no_viewport", [False, True])
def test_sandbox_enabled_for_every_channel_and_viewport_mode(
    tmp_path, headless, channel, reject_no_viewport
):
    # 内置 Chromium 由前两个已安装渠道均失败后的空 channel 启动。
    bundled = channel == browser.BUNDLED_CHANNEL_LABEL
    chromium = FakeChromium(
        reject_no_viewport, {"chrome", "msedge"} if bundled else ()
    )
    settings = _settings(tmp_path)
    settings.values["browser_channel"] = "chrome" if bundled else channel

    assert browser.launch_context(FakePlaywright(chromium), settings, headless) == {
        "context": True
    }

    attempts = (3 if bundled else 1) + int(reject_no_viewport and not headless)
    assert len(chromium.calls) == attempts
    assert chromium.calls[-1].get("channel") == (None if bundled else channel)
    assert all(call["headless"] is headless for call in chromium.calls)
    _assert_sandboxed_calls(chromium, tmp_path / "profile")


@pytest.mark.parametrize("headless", [False, True])
@pytest.mark.parametrize("reject_no_viewport", [False, True])
@pytest.mark.parametrize(
    ("fail_channels", "expected_channels"),
    [
        ({"chrome"}, ["chrome", "msedge"]),
        ({"chrome", "msedge"}, ["chrome", "msedge", None]),
    ],
)
def test_channel_fallback_never_disables_sandbox(
    tmp_path, headless, reject_no_viewport, fail_channels, expected_channels
):
    chromium = FakeChromium(reject_no_viewport, fail_channels)

    browser.launch_context(FakePlaywright(chromium), _settings(tmp_path), headless)

    if reject_no_viewport and not headless:
        expected_channels = ["chrome", *expected_channels]
    assert [call.get("channel") for call in chromium.calls] == expected_channels
    _assert_sandboxed_calls(chromium, tmp_path / "profile")


@pytest.mark.parametrize("headless", [False, True])
@pytest.mark.parametrize("reject_no_viewport", [False, True])
def test_all_channels_fail_without_unsandboxed_retry(tmp_path, headless, reject_no_viewport):
    chromium = FakeChromium(reject_no_viewport, {"chrome", "msedge", None})

    with pytest.raises(browser.BrowserLaunchError) as excinfo:
        browser.launch_context(FakePlaywright(chromium), _settings(tmp_path), headless)

    expected_channels = ["chrome", "msedge", None]
    if reject_no_viewport and not headless:
        expected_channels = ["chrome", *expected_channels]
    assert [call.get("channel") for call in chromium.calls] == expected_channels
    assert excinfo.value.candidates == ["chrome", "msedge", "bundled"]
    assert set(excinfo.value.errors) == {"chrome", "msedge", "bundled"}
    assert browser.last_launch_info()["used"] == ""
    _assert_sandboxed_calls(chromium, tmp_path / "profile")


def test_unsupported_sandbox_option_is_not_removed_for_compatibility(tmp_path):
    class UnsupportedSandboxChromium(FakeChromium):
        def launch_persistent_context(self, **kwargs):
            self.calls.append(kwargs)
            raise TypeError("unexpected keyword argument 'chromium_sandbox'")

    chromium = UnsupportedSandboxChromium()
    with pytest.raises(browser.BrowserLaunchError):
        browser.launch_context(FakePlaywright(chromium), _settings(tmp_path))

    assert [call.get("channel") for call in chromium.calls] == ["chrome", "msedge", None]
    _assert_sandboxed_calls(chromium, tmp_path / "profile")
