"""Login regressions: synthetic credentials and fake browser only, never live auth."""
from __future__ import annotations

import base64
import json
import time
from types import SimpleNamespace

import pytest

from adofai_publisher import adofaitools, workers

BASE = adofaitools.ADOFAI_TOOLS_BASE


def jwt(exp):
    body = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).rstrip(b"=").decode()
    return f"synthetic.{body}.not-a-signature"


class FakeContext:
    def __init__(self):
        self.closed = False
        self.handlers = {}
        self.page = FakePage(self)
        self.initial = lambda: None
        self.steps = []

    @property
    def pages(self):
        return [] if self.closed else [self.page]

    def on(self, event, callback):
        self.handlers[event] = callback

    def emit(self, event, value):
        # Real Playwright dispatches both context and page events.
        self.handlers[event](value)
        self.page.handlers[event](value)

    def bearer(self, token, url=BASE + "/api/mods"):
        self.emit("request", SimpleNamespace(url=url, headers={
            "authorization": "Bearer " + token, "cookie": "synthetic-cookie-secret",
        }))

    def auth(self, token, status=200, url=adofaitools.ADOFAI_TOOLS_BASE + "/api/auth/qr-login/sessions/synthetic-session/exchange"):
        self.emit("response", SimpleNamespace(
            url=url, status=status, json=lambda: {
                "accessToken": token,
                "refreshToken": "r",
                "user": {"id": "synthetic-id", "username": "synthetic-user"},
            },
        ))

    def close(self):
        self.closed = True


class FakePage:
    def __init__(self, context):
        self.context = context
        self.handlers = {}

    def on(self, event, callback):
        self.handlers[event] = callback

    def goto(self, *args, **kwargs):
        self.context.initial()

    def wait_for_timeout(self, _ms):
        assert not self.context.closed
        if self.context.steps:
            self.context.steps.pop(0)()
        else:
            self.context.worker.cancel()

    def evaluate(self, _script):
        pass


@pytest.fixture
def login(monkeypatch):
    context = FakeContext()
    pw = SimpleNamespace(__enter__=lambda: None)

    class Playwright:
        def __enter__(self):
            return pw

        def __exit__(self, *args):
            return False

    monkeypatch.setattr("playwright.sync_api.sync_playwright", Playwright)
    monkeypatch.setattr(workers, "launch_context", lambda *a, **k: context)
    # No regression is allowed to accidentally perform real authentication.
    monkeypatch.setattr("requests.get", lambda *a, **k: pytest.fail("unexpected network"))
    saved, settings_values, settings_saves = [], {}, []
    settings = SimpleNamespace(
        set=lambda key, value: settings_values.update({key: value}),
        save=lambda: settings_saves.append(True),
    )
    monkeypatch.setattr(workers, "save_token", saved.append)
    checked = []

    def verify(token):
        assert not saved and not settings_values and not settings_saves
        checked.append(token)
        return token == "synthetic-valid-token"

    monkeypatch.setattr(workers, "verify_token", verify, raising=False)
    worker = workers.AdofaiToolsLoginWorker(settings)
    context.worker = worker
    finished, failed, logs = [], [], []
    worker.finished.connect(finished.append)
    worker.failed.connect(failed.append)
    worker.log.connect(logs.append)
    return SimpleNamespace(context=context, worker=worker, saved=saved, checked=checked,
                           values=settings_values, saves=settings_saves,
                           finished=finished, failed=failed, logs=logs)


@pytest.mark.parametrize("source", ["bearer", "auth"])
def test_expired_candidate_keeps_manual_login_open(login, source):
    expired = jwt(time.time() - 3600)
    login.context.initial = lambda: getattr(login.context, source)(expired)
    observed = []

    def still_waiting():
        assert not login.context.closed
        assert not login.saved and not login.finished and not login.values
        observed.append(True)

    login.context.steps = [still_waiting]
    login.worker.run()
    assert observed == [True]
    assert any("仍在等待 ADOFAI Tools 登录验证" in line for line in login.logs)
    assert not login.checked and not login.saved and not login.finished
    assert login.failed == ["登录已取消"]
    assert expired not in "\n".join(login.logs + login.failed)


def test_candidate_requires_server_verification_before_persistence(login):
    # Public runtime config uses the exact www origin and /api prefix.
    login.context.initial = lambda: login.context.bearer(
        "synthetic-valid-token", adofaitools.ADOFAI_TOOLS_BASE + "/api/mods"
    )
    login.worker.run()
    assert login.checked == ["synthetic-valid-token"]
    assert login.saved == login.finished == ["synthetic-valid-token"]
    assert login.values == {"adofaitools_token": "synthetic-valid-token"}
    assert login.saves == [True]
    assert not login.failed
    assert login.context.closed


def test_rejected_candidate_then_manual_login_succeeds(login):
    login.context.initial = lambda: login.context.bearer("synthetic-invalid-token")
    observed = []

    def manual_login():
        assert not login.context.closed
        assert not login.finished and not login.saved and not login.failed
        observed.append(True)
        login.context.auth("synthetic-valid-token")

    login.context.steps = [manual_login]
    login.worker.run()
    assert observed == [True]
    assert login.checked == ["synthetic-invalid-token", "synthetic-valid-token"]
    assert login.saved == login.finished == ["synthetic-valid-token"]
    assert not login.failed
    assert any("候选登录态未通过验证" in line for line in login.logs)
    assert "synthetic-invalid-token" not in "\n".join(login.logs + login.failed)
    assert "synthetic-cookie-secret" not in "\n".join(login.logs + login.failed)


@pytest.mark.parametrize("url", [
    "https://other.invalid/api/mods", BASE + ".other.invalid/api/mods",
    "https://api.adofaitools.top/api/mods", "https://adofaitools.top:444/api/mods",
    "http://www.adofaitools.top/api/mods", BASE + "/not-api/?next=/api/mods",
])
def test_foreign_or_non_api_bearer_is_not_a_candidate(login, url):
    login.context.initial = lambda: login.context.bearer("synthetic-valid-token", url)
    login.worker.run()
    assert not login.checked and not login.saved and not login.finished


@pytest.mark.parametrize("status,url", [
    (401, BASE + "/api/auth/login"), (500, BASE + "/api/auth/refresh"),
    (302, BASE + "/api/auth/login"), (200, "https://other.invalid/api/auth/login"),
    (200, BASE + "/other?next=/api/auth/login"),
])
def test_failed_or_foreign_auth_response_is_not_success(login, status, url):
    login.context.initial = lambda: login.context.auth("synthetic-valid-token", status, url)
    login.worker.run()
    assert not login.checked and not login.saved and not login.finished


def test_verification_error_is_safe_and_keeps_browser_open(login, monkeypatch, caplog):
    token = "synthetic-invalid-token"
    login.context.initial = lambda: login.context.bearer(token)

    def boom(_token):
        raise RuntimeError(token + " Cookie: synthetic-cookie-secret")

    monkeypatch.setattr(workers, "verify_token", boom)
    waiting = []
    login.context.steps = [lambda: waiting.append(not login.context.closed)]
    login.worker.run()
    assert waiting == [True]
    assert not login.saved and not login.finished
    assert login.failed == ["登录已取消"]
    output = "\n".join(login.logs + login.failed) + caplog.text
    assert token not in output and "synthetic-cookie-secret" not in output


def test_browser_error_never_exposes_token_or_cookie(login, caplog):
    def boom():
        raise RuntimeError("Authorization: Bearer synthetic-secret Cookie: synthetic-cookie-secret")

    login.context.initial = boom
    login.worker.run()
    assert len(login.failed) == 1
    assert not login.finished and not login.saved
    output = "\n".join(login.logs + login.failed) + caplog.text
    assert "synthetic-secret" not in output
    assert "synthetic-cookie-secret" not in output


@pytest.mark.parametrize("path", [
    "/api/auth/login", "/api/auth/qr-login/sessions/synthetic-session/exchange",
    "/api/auth/refresh",
])
def test_public_raw_auth_and_identity_responses_complete_login(login, monkeypatch, path):
    # Mirrors public client's responseReturn='body' and completeAuthentication
    # consuming {accessToken, refreshToken, user} directly. Entirely synthetic.
    login.context.initial = lambda: login.context.auth(
        "synthetic-valid-token", url=BASE + path,
    )
    monkeypatch.setattr(workers, "verify_token", adofaitools.verify_token)
    closed = []

    class IdentityResponse:
        status_code = 200

        def json(self):
            return {"id": "synthetic-id", "username": "synthetic-user", "role": "USER"}

        def close(self):
            closed.append(True)

    def get(url, **kwargs):
        assert url == BASE + "/api/users/me"
        assert kwargs["headers"]["Authorization"] == "Bearer synthetic-valid-token"
        assert kwargs["allow_redirects"] is False
        assert not login.saved and not login.finished
        return IdentityResponse()

    monkeypatch.setattr("requests.get", get)
    login.worker.run()
    assert login.saved == login.finished == ["synthetic-valid-token"]
    assert closed == [True]
    assert not login.failed


def test_expiry_during_verification_cannot_succeed(login, monkeypatch):
    login.context.initial = lambda: login.context.bearer("synthetic-valid-token")
    expired = []

    def verify(_token):
        expired.append(True)
        return True

    monkeypatch.setattr(workers, "verify_token", verify)
    monkeypatch.setattr(workers, "token_expired", lambda token: bool(expired))
    login.worker.run()
    assert expired == [True]
    assert not login.saved and not login.finished
    assert login.failed == ["登录已取消"]


def test_cancel_during_verification_cannot_succeed(login, monkeypatch):
    login.context.initial = lambda: login.context.bearer("synthetic-valid-token")

    def verify(_token):
        login.worker.cancel()
        return True

    monkeypatch.setattr(workers, "verify_token", verify)
    login.worker.run()
    assert not login.saved and not login.finished
    assert login.failed == ["登录已取消"]


def test_same_rejected_candidate_retries_only_after_cooldown(login, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(workers.time, "monotonic", lambda: clock[0])
    login.context.initial = lambda: login.context.bearer("synthetic-invalid-token")

    def repeat_before_cooldown():
        assert login.checked == ["synthetic-invalid-token"]
        assert not login.context.closed
        clock[0] += 5
        login.context.bearer("synthetic-invalid-token")

    def retry_after_cooldown():
        assert login.checked == ["synthetic-invalid-token"]
        clock[0] += 6
        login.context.bearer("synthetic-invalid-token")

    login.context.steps = [repeat_before_cooldown, retry_after_cooldown]
    login.worker.run()
    assert login.checked == ["synthetic-invalid-token", "synthetic-invalid-token"]
    assert not login.saved and not login.finished


def test_timeout_is_explicit_failure(login, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(workers.time, "monotonic", lambda: clock[0])
    login.context.steps = [lambda: clock.__setitem__(0, 601.0)]
    login.worker.run()
    assert login.failed == ["等待登录超时，请重试"]
    assert not login.saved and not login.finished


def test_user_close_is_explicit_failure(login):
    login.context.initial = login.context.close
    login.worker.run()
    assert login.failed == ["登录窗口已关闭，已取消登录"]
    assert not login.saved and not login.finished
