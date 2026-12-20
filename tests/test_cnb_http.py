from __future__ import annotations

import pytest
import requests

from adofai_publisher import cnb_http
from adofai_publisher.self_update import SelfUpdateError


MANIFEST = "https://cnb.cool/DeanClock/ADOFAI-GO/-/git/raw/main/update.json"
ATTACHMENT = (
    "https://cnb.cool/DeanClock/ADOFAI-GO/-/releases/download/"
    "v0.18.1/ADOFAI-GO-v0.18.1.zip"
)
ASSET = "https://asset.cnb.cool/objects/adoFAI-go.zip?token=synthetic-signature"
TIMEOUT = (1.25, 9.5)


class FakeResponse:
    def __init__(self, status_code=200, headers=None, close_error=None):
        self.status_code = status_code
        self.headers = headers or {}
        self.closed = 0
        self.close_error = close_error

    def close(self):
        self.closed += 1
        if self.close_error is not None:
            raise self.close_error


class FakeSession:
    def __init__(self, owner, outcomes):
        self.owner = owner
        self.outcomes = list(outcomes)
        self.trust_env = True
        self.auth = ("synthetic-user", "synthetic-password")
        self.proxies = {"https": "synthetic-proxy"}
        self.max_redirects = 30
        self.cookies = requests.cookies.RequestsCookieJar()
        self.cookies.set("synthetic-session", "must-disappear")
        self.calls = []
        self.closed = 0

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if not self.outcomes:
            raise AssertionError("unexpected extra request")
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        response = outcome
        if isinstance(response, tuple):
            response = response[0]
        return response

    def close(self):
        self.closed += 1


class SessionFactory:
    def __init__(self, monkeypatch, *outcomes):
        self.outcomes = list(outcomes)
        self.created = []
        monkeypatch.setattr(cnb_http.requests, "Session", self.create)

    def create(self):
        session = FakeSession(self, [self.outcomes.pop(0)] if self.outcomes else [])
        self.created.append(session)
        return session


def assert_anonymous(session):
    assert session.trust_env is False
    assert session.auth is None
    assert session.proxies == {}
    assert session.max_redirects == 0
    assert len(session.cookies) == 0


def assert_no_link(error, url):
    message = str(error)
    assert any("\u4e00" <= char <= "\u9fff" for char in message)
    assert url not in message
    assert "http" not in message.lower()
    assert "cnb.cool" not in message.lower()


@pytest.mark.parametrize(
    "url",
    [
        MANIFEST,
        ATTACHMENT,
        ATTACHMENT.replace("0.18.1", "0.19.0"),
        ATTACHMENT.replace("0.18.1", "1.0.0"),
    ],
)
def test_manifest_and_same_version_attachment_yield_200(monkeypatch, url):
    delivered = FakeResponse(200, {"Content-Type": "application/json"})
    factory = SessionFactory(monkeypatch, delivered)

    with cnb_http.open_public(url, timeout=TIMEOUT) as response:
        assert response is delivered
        assert response.closed == 0

    assert len(factory.created) == 1
    session = factory.created[0]
    assert_anonymous(session)
    assert session.calls == [
        (
            url,
            {"timeout": TIMEOUT, "stream": True, "allow_redirects": False},
        )
    ]
    assert delivered.closed == 1
    assert session.closed == 1


@pytest.mark.parametrize(
    "url",
    [
        "",
        None,
        123,
        b"https://cnb.cool/example",
        "http://cnb.cool/DeanClock/ADOFAI-GO/-/git/raw/main/update.json",
        "https://user@cnb.cool/DeanClock/ADOFAI-GO/-/git/raw/main/update.json",
        "https://cnb.cool:443/DeanClock/ADOFAI-GO/-/git/raw/main/update.json",
        MANIFEST + "?x=1",
        MANIFEST + "#fragment",
        MANIFEST + "/",
        MANIFEST.upper(),
        MANIFEST.replace("main/update.json", "dev/update.json"),
        MANIFEST.replace("/git/raw/", "/git/raw//"),
        MANIFEST.replace("cnb.cool", "asset.cnb.cool"),
        MANIFEST.replace("https://", "https://cnb.cool.evil/"),
        MANIFEST.replace("/", "%2f"),
        ASSET,
        ATTACHMENT.replace("ADOFAI-GO-v0.18.1", "ADOFAI-GO-v0.18.2"),
        ATTACHMENT.replace("download/v0.18.1", "download/v0.18.2"),
        ATTACHMENT.replace("v0.18.1", "v01.018.01"),
        ATTACHMENT.replace("v0.18.1", "v0.18"),
        ATTACHMENT.replace("v0.18.1", "v0.18.1-beta"),
        ATTACHMENT.replace("ADOFAI-GO-v0.18.1.zip", "other.zip"),
        ATTACHMENT.replace("ADOFAI-GO-v0.18.1.zip", "ADOFAI-GO-v0.18.1.ZIP"),
        ATTACHMENT + "?download=1",
        ATTACHMENT + "#part",
        ATTACHMENT + "/extra",
        ATTACHMENT.replace("https://", "HTTPS://"),
        ATTACHMENT.replace("cnb.cool", "cnb.cool:443"),
        ATTACHMENT.replace("https://cnb.cool/", "https://cnb.cool\\\\@evil.example/"),
        ATTACHMENT.replace("DeanClock/ADOFAI-GO", "DeanClock/ADOFAI-GO/.."),
        "\n" + MANIFEST,
    ],
)
def test_invalid_initial_urls_never_create_a_session(monkeypatch, url):
    monkeypatch.setattr(
        cnb_http.requests,
        "Session",
        lambda: pytest.fail("invalid URL created a session"),
    )
    with pytest.raises(SelfUpdateError) as caught:
        with cnb_http.open_public(url, timeout=TIMEOUT):
            pytest.fail("invalid URL yielded a response")
    assert str(caught.value) == "更新地址无效，已拒绝访问"
    if isinstance(url, str) and url:
        assert url not in str(caught.value)


@pytest.mark.parametrize(
    "status",
    [201, 204, 206, 300, 301, 302, 303, 304, 307, 308, 400, 401, 403,
     404, 410, 429, 500, 502, 503],
)
def test_manifest_only_accepts_200(monkeypatch, status):
    delivered = FakeResponse(status)
    factory = SessionFactory(monkeypatch, delivered)
    with pytest.raises(SelfUpdateError) as caught:
        with cnb_http.open_public(MANIFEST, timeout=TIMEOUT):
            pytest.fail("non-200 response yielded")
    assert_no_link(caught.value, MANIFEST)
    assert delivered.closed == 1
    assert factory.created[0].closed == 1
    assert len(factory.created[0].calls) == 1


@pytest.mark.parametrize("status", [201, 204, 301, 303, 308, 400, 403, 404, 429, 500])
def test_non_allowed_statuses_close_response_without_retry(monkeypatch, status):
    delivered = FakeResponse(status, {"Location": ASSET})
    factory = SessionFactory(monkeypatch, delivered)
    with pytest.raises(SelfUpdateError) as caught:
        with cnb_http.open_public(ATTACHMENT, timeout=TIMEOUT):
            pytest.fail("non-200 response yielded")
    assert_no_link(caught.value, ATTACHMENT)
    assert delivered.closed == 1
    assert factory.created[0].closed == 1
    assert len(factory.created) == 1
    assert len(factory.created[0].calls) == 1


@pytest.mark.parametrize("status", [302, 307])
@pytest.mark.parametrize(
    "location",
    [
        "https://asset.cnb.cool/objects/archive.zip",
        ASSET,
        "https://asset.cnb.cool/a/b/c.bin?x=1&y=a%2Fb",
    ],
)
def test_attachment_follows_one_allowed_redirect_with_fresh_session(
    monkeypatch, status, location
):
    pending = FakeResponse(status, {"Location": location})
    delivered = FakeResponse(200, {"Content-Length": "0"})
    factory = SessionFactory(monkeypatch, pending, delivered)

    with cnb_http.open_public(ATTACHMENT, timeout=TIMEOUT) as response:
        assert response is delivered
        assert pending.closed == 1
        assert factory.created[0].closed == 1
        assert len(factory.created) == 2
        assert factory.created[1].closed == 0

    assert len(factory.created) == 2
    first, second = factory.created
    assert first is not second
    assert_anonymous(first)
    assert_anonymous(second)
    assert first.calls == [
        (
            ATTACHMENT,
            {"timeout": TIMEOUT, "stream": True, "allow_redirects": False},
        )
    ]
    assert second.calls == [
        (
            location,
            {"timeout": TIMEOUT, "stream": True, "allow_redirects": False},
        )
    ]
    assert delivered.closed == 1
    assert second.closed == 1


def test_redirect_header_lookup_is_case_insensitive(monkeypatch):
    pending = FakeResponse(302, {"location": ASSET})
    delivered = FakeResponse(200)
    factory = SessionFactory(monkeypatch, pending, delivered)
    with cnb_http.open_public(ATTACHMENT, timeout=TIMEOUT) as response:
        assert response is delivered
    assert len(factory.created) == 2


@pytest.mark.parametrize(
    "location",
    [
        None,
        "",
        " " + ASSET,
        ASSET + " trailing",
        ASSET + "\r\nX-Injected: yes",
        ASSET + "\x00",
        ASSET + "\x7f",
        ASSET + "#fragment",
        "http://asset.cnb.cool/archive.zip",
        "https://asset.cnb.cool.evil.test/archive.zip",
        "https://evil-asset.cnb.cool/archive.zip",
        "https://cdn.asset.cnb.cool/archive.zip",
        "https://asset.cnb.cool@evil.test/archive.zip",
        "https://user:pass@asset.cnb.cool/archive.zip",
        "https://asset.cnb.cool:443/archive.zip",
        "https://asset.cnb.cool:444/archive.zip",
        "https://asset.cnb.cool\\\\@evil.test/archive.zip",
        "https://ASSET.cnb.cool/archive.zip",
        "https://asset.cnb.cool./archive.zip",
        "//asset.cnb.cool/archive.zip",
        "/archive.zip",
        "https://asset.cnb.cool",
        "https://asset.cnb.cool/archive with space.zip",
        "https://asset.cnb.cool/archive\x7f.zip",
        "https://asset.cnb.cool/archive.zip?bad=%zz%0d%0a",
        ["https://asset.cnb.cool/archive.zip"],
        123,
    ],
)
@pytest.mark.parametrize("status", [302, 307])
def test_attachment_rejects_untrusted_or_abnormal_location(
    monkeypatch, status, location
):
    headers = {} if location is None else {"Location": location}
    pending = FakeResponse(status, headers)
    factory = SessionFactory(monkeypatch, pending)
    with pytest.raises(SelfUpdateError) as caught:
        with cnb_http.open_public(ATTACHMENT, timeout=TIMEOUT):
            pytest.fail("bad redirect yielded")
    assert_no_link(caught.value, ATTACHMENT)
    assert str(caught.value) == "更新服务返回了不受信任的跳转，已停止访问"
    assert len(factory.created) == 1
    assert pending.closed == 1
    assert factory.created[0].closed == 1


@pytest.mark.parametrize("location_count", [0, 2])
def test_redirect_requires_exactly_one_location(monkeypatch, location_count):
    delivered = FakeResponse(302)
    delivered.headers = (
        [("Location", ASSET), ("location", ASSET)]
        if location_count == 2
        else []
    )

    class ItemsOnly(dict):
        def items(self):
            return iter(delivered.headers)

    delivered.headers = ItemsOnly()
    factory = SessionFactory(monkeypatch, delivered)
    with pytest.raises(SelfUpdateError, match="不受信任的跳转"):
        with cnb_http.open_public(ATTACHMENT, timeout=TIMEOUT):
            pytest.fail("bad redirect yielded")
    assert len(factory.created) == 1
    assert delivered.closed == 1
    assert factory.created[0].closed == 1


@pytest.mark.parametrize("status", [302, 307])
def test_manifest_never_follows_even_an_asset_redirect(monkeypatch, status):
    pending = FakeResponse(status, {"Location": ASSET})
    factory = SessionFactory(monkeypatch, pending)
    with pytest.raises(SelfUpdateError) as caught:
        with cnb_http.open_public(MANIFEST, timeout=TIMEOUT):
            pytest.fail("manifest redirect yielded")
    assert_no_link(caught.value, MANIFEST)
    assert str(caught.value) == "更新服务返回了不受信任的跳转，已停止访问"
    assert len(factory.created) == 1
    assert pending.closed == 1
    assert factory.created[0].closed == 1


@pytest.mark.parametrize("first_status", [302, 307])
@pytest.mark.parametrize("second_status", [302, 307])
def test_asset_redirect_is_rejected_even_when_target_is_another_asset(
    monkeypatch, first_status, second_status
):
    first = FakeResponse(first_status, {"Location": ASSET})
    second = FakeResponse(
        second_status, {"Location": "https://asset.cnb.cool/another.zip"}
    )
    factory = SessionFactory(monkeypatch, first, second)
    with pytest.raises(SelfUpdateError) as caught:
        with cnb_http.open_public(ATTACHMENT, timeout=TIMEOUT):
            pytest.fail("second redirect yielded")
    assert_no_link(caught.value, ATTACHMENT)
    assert len(factory.created) == 2
    assert first.closed == 1
    assert second.closed == 1
    assert all(session.closed == 1 for session in factory.created)
    assert all(len(session.calls) == 1 for session in factory.created)


@pytest.mark.parametrize("final_status", [204, 301, 304, 403, 404, 429, 500])
def test_asset_final_non_200_is_closed_and_rejected(monkeypatch, final_status):
    first = FakeResponse(307, {"Location": ASSET})
    second = FakeResponse(final_status)
    factory = SessionFactory(monkeypatch, first, second)
    with pytest.raises(SelfUpdateError) as caught:
        with cnb_http.open_public(ATTACHMENT, timeout=TIMEOUT):
            pytest.fail("non-200 asset response yielded")
    assert_no_link(caught.value, ATTACHMENT)
    assert len(factory.created) == 2
    assert first.closed == 1
    assert second.closed == 1
    assert all(session.closed == 1 for session in factory.created)


@pytest.mark.parametrize(
    "failure",
    [
        requests.ConnectionError("synthetic https://cnb.cool/private?token=secret"),
        requests.Timeout("synthetic timeout https://asset.cnb.cool/?token=secret"),
        RuntimeError("synthetic https://asset.cnb.cool/?token=secret"),
    ],
)
@pytest.mark.parametrize("with_redirect", [False, True])
def test_transport_failures_are_wrapped_without_leaking_url(
    monkeypatch, failure, with_redirect
):
    outcomes = [FakeResponse(302, {"Location": ASSET}), failure] if with_redirect else [failure]
    factory = SessionFactory(monkeypatch, *outcomes)
    with pytest.raises(SelfUpdateError) as caught:
        with cnb_http.open_public(ATTACHMENT, timeout=TIMEOUT):
            pytest.fail("transport failure yielded")
    assert_no_link(caught.value, ATTACHMENT)
    assert str(caught.value) == "无法连接更新服务，请检查网络后重试"
    assert caught.value.__cause__ is None
    expected = 2 if with_redirect else 1
    assert len(factory.created) == expected
    assert all(session.closed == 1 for session in factory.created)
    if with_redirect:
        assert factory.created[0].calls[0][0] == ATTACHMENT
        assert factory.created[1].calls[0][0] == ASSET


def test_each_call_starts_with_a_new_anonymous_session(monkeypatch):
    first_response = FakeResponse(200)
    second_response = FakeResponse(200)
    factory = SessionFactory(monkeypatch, first_response, second_response)
    with cnb_http.open_public(MANIFEST, timeout=TIMEOUT) as response:
        assert response is first_response
    with cnb_http.open_public(MANIFEST, timeout=TIMEOUT) as response:
        assert response is second_response
    assert len(factory.created) == 2
    assert factory.created[0] is not factory.created[1]
    assert all(session.closed == 1 for session in factory.created)
    assert_anonymous(factory.created[0])
    assert_anonymous(factory.created[1])


@pytest.mark.parametrize(
    "error",
    [
        ValueError("caller value error"),
        RuntimeError("caller runtime error"),
        SelfUpdateError("caller update error"),
        requests.HTTPError("caller streaming error"),
    ],
)
def test_caller_exception_is_not_swallowed_or_wrapped(monkeypatch, error):
    delivered = FakeResponse(200)
    factory = SessionFactory(monkeypatch, delivered)
    with pytest.raises(type(error)) as caught:
        with cnb_http.open_public(MANIFEST, timeout=TIMEOUT) as response:
            assert response is delivered
            raise error
    assert caught.value is error
    assert delivered.closed == 1
    assert factory.created[0].closed == 1


def test_cleanup_does_not_replace_caller_exception(monkeypatch):
    delivered = FakeResponse(200, close_error=RuntimeError("cleanup failed"))
    factory = SessionFactory(monkeypatch, delivered)
    original = LookupError("caller must survive")
    with pytest.raises(LookupError) as caught:
        with cnb_http.open_public(MANIFEST, timeout=TIMEOUT):
            raise original
    assert caught.value is original
    assert delivered.closed == 1
    assert factory.created[0].closed == 1


def test_response_and_session_close_are_both_attempted(monkeypatch):
    delivered = FakeResponse(200, close_error=RuntimeError("response close failed"))
    factory = SessionFactory(monkeypatch, delivered)
    with cnb_http.open_public(MANIFEST, timeout=TIMEOUT) as response:
        assert response is delivered
    assert delivered.closed == 1
    assert factory.created[0].closed == 1
