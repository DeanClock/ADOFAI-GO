from __future__ import annotations

import json

import pytest

from adofai_publisher import adofaitools
from adofai_publisher.adofaitools import (
    AdofaiToolsError,
    clear_token,
    load_token,
    normalize_list,
    normalize_mod,
    save_token,
)


def test_token_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    assert load_token() == ""
    save_token("abc123")
    assert load_token() == "abc123"
    clear_token()
    assert load_token() == ""


def test_settings_token_takes_precedence(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    save_token("file-token")

    class _Settings:
        def get(self, key, default=None):
            return "settings-token" if key == "adofaitools_token" else default

    assert load_token(_Settings()) == "settings-token"


def test_expired_token_is_discarded(tmp_path, monkeypatch):
    import base64
    import time as _time

    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))

    def _jwt(exp):
        header = base64.urlsafe_b64encode(b'{"alg":"HS256"}').rstrip(b"=").decode()
        body = base64.urlsafe_b64encode(
            json.dumps({"exp": exp}).encode()
        ).rstrip(b"=").decode()
        return f"{header}.{body}.sig"

    expired = _jwt(int(_time.time()) - 3600)
    valid = _jwt(int(_time.time()) + 3600)
    assert adofaitools.token_expired(expired) is True
    assert adofaitools.token_expired(valid) is False
    assert adofaitools.token_expired("not-a-jwt") is False

    save_token(expired)
    assert load_token() == ""
    assert not adofaitools.token_path().exists()


@pytest.mark.parametrize("status,payload,accepted", [
    (200, {"code": 0, "data": {"id": "synthetic-id", "username": "synthetic-user"}}, True),
    (200, {"code": 0, "data": {"id": 42, "username": "synthetic-user"}}, True),
    # Public client uses responseReturn='body': /users/me returns the user
    # object itself, not a mandatory code/data envelope (store-CeHtoTOG.js).
    (200, {"id": "synthetic-id", "username": "synthetic-user", "email": "synthetic@example.invalid", "role": "USER"}, True),
    (200, {"id": 42, "username": "synthetic-user"}, True),
    (200, {"id": "id", "username": ""}, False),
    (200, {"id": True, "username": "name"}, False),
    (200, {"username": "name"}, False),
    (200, {"code": 401, "id": "id", "username": "name"}, False),
    (200, {"statusCode": 401, "message": "请先登录"}, False),
    (401, {"code": 0, "data": {"id": "id", "username": "name"}}, False),
    (403, {}, False), (500, {}, False), (302, {}, False),
    (200, {"code": 401, "message": "synthetic-secret"}, False),
    (200, {"items": [], "total": 0}, False),
    (200, {"data": {"id": "id", "username": "name"}}, False),
    (200, {"code": 0, "data": {}}, False),
    (200, {"code": 0, "data": {"id": "synthetic-id", "username": ""}}, False),
    (200, {"code": 0, "data": {"username": "synthetic-user"}}, False),
    (200, {"code": 0, "data": {"id": True, "username": "name"}}, False),
    (200, [], False), (200, None, False),
])
def test_verify_token_requires_authenticated_identity(monkeypatch, status, payload, accepted):
    closed = []

    class Response:
        status_code = status

        def json(self):
            return payload

        def close(self):
            closed.append(True)

    def get(url, **kwargs):
        assert url == adofaitools.ADOFAI_TOOLS_BASE + "/api/users/me"
        assert kwargs["headers"]["Authorization"] == "Bearer synthetic-candidate"
        assert kwargs["allow_redirects"] is False
        assert kwargs["timeout"] <= 15
        assert "cookies" not in kwargs
        return Response()

    monkeypatch.setattr("requests.get", get)
    assert adofaitools.verify_token("synthetic-candidate") is accepted
    assert closed == [True]


def test_verify_token_rejects_expired_without_network(monkeypatch):
    import base64

    token = "synthetic." + base64.urlsafe_b64encode(b'{"exp":1}').decode() + ".sig"
    monkeypatch.setattr("requests.get", lambda *a, **k: pytest.fail("expired token sent"))
    assert adofaitools.verify_token(token) is False
    assert adofaitools.verify_token("") is False


@pytest.mark.parametrize("stage", ["request", "json"])
def test_verify_token_errors_never_expose_credentials(monkeypatch, caplog, stage):
    closed = []

    class Response:
        status_code = 200

        def json(self):
            raise ValueError("synthetic-token Cookie: synthetic-cookie")

        def close(self):
            closed.append(True)

    def get(*a, **k):
        if stage == "request":
            raise RuntimeError("synthetic-token Cookie: synthetic-cookie")
        return Response()

    monkeypatch.setattr("requests.get", get)
    assert adofaitools.verify_token("synthetic-token") is False
    assert closed == ([True] if stage == "json" else [])
    assert "synthetic-token" not in caplog.text and "synthetic-cookie" not in caplog.text


def test_normalize_mod_does_not_preselect_site_latest():
    raw = {
        "id": "1",
        "slug": "mod-levellibrary",
        "displayName": "LevelLibrary",
        "resourceType": "MOD",
        "downloadCount": 42,
        "latestVersion": {"id": "pk-1", "versionId": "3.4-130"},
        "versions": [
            {
                "id": "pk-1",
                "versionId": "3.4-130",
                "files": [
                    {
                        "id": "f1",
                        "name": "LevelLibrary_v3.4-130.zip",
                        "status": "READY",
                        "downloadUrl": "/api/mod-files/f1/download",
                    }
                ],
            }
        ],
    }
    result = normalize_mod(raw)
    assert result["slug"] == "mod-levellibrary"
    assert result["display_name"] == "LevelLibrary"
    assert result["version"] == ""
    assert result["download_url"] == ""
    assert result["file_name"] == ""
    assert result["downloads"] == 42


def test_normalize_list_supports_common_shapes():
    assert normalize_list([{"slug": "a"}])["total"] == 1
    assert normalize_list({"data": {"items": [{"slug": "b"}], "total": 7}})["total"] == 7
    assert normalize_list({"items": [{"slug": "c"}]})["items"][0]["slug"] == "c"
    assert normalize_list({"data": [{"slug": "d"}]})["total"] == 1


def test_list_mods_sends_bearer_token(monkeypatch):
    seen = {}

    class _Resp:
        status_code = 200

        @staticmethod
        def json():
            return {"items": [{"slug": "mod-x", "displayName": "X"}], "total": 1}

    def fake_get(url, headers=None, params=None, timeout=None):
        seen["url"] = url
        seen["headers"] = headers or {}
        seen["params"] = params or {}
        return _Resp()

    monkeypatch.setattr("requests.get", fake_get)
    payload = adofaitools.list_mods("tok", page=2, page_size=5, keyword="lib")
    assert seen["url"] == adofaitools.ADOFAI_TOOLS_BASE + "/api/mods"
    assert seen["headers"]["Authorization"] == "Bearer tok"
    assert seen["params"]["page"] == 2
    assert seen["params"]["pageSize"] == 5
    assert seen["params"]["keyword"] == "lib"
    assert payload["items"][0]["slug"] == "mod-x"


def test_list_mods_raises_on_401(monkeypatch):
    class _Resp:
        status_code = 401

        @staticmethod
        def json():
            return {}

    monkeypatch.setattr("requests.get", lambda *a, **k: _Resp())
    with pytest.raises(AdofaiToolsError) as excinfo:
        adofaitools.list_mods("bad")
    assert "登录已失效" in str(excinfo.value)


def test_download_mod_file_writes_and_reports_progress(tmp_path, monkeypatch):
    class _Resp:
        status_code = 200
        headers = {"content-length": "8", "content-disposition": 'attachment; filename="LevelLibrary.zip"'}
        url = "https://www.adofaitools.top/api/mods/MOD/x/versions/1/download"

        @staticmethod
        def iter_content(chunk_size):
            yield b"1234"
            yield b"5678"

    monkeypatch.setattr("requests.get", lambda *a, **k: _Resp())
    progress = []
    target = adofaitools.download_mod_file(
        "tok", "MOD", "mod-x", "/api/mod-files/f1/download", tmp_path,
        progress=lambda r, t: progress.append((r, t)),
    )
    assert target.name == "mod-x.zip"
    assert target.read_bytes() == b"12345678"
    assert progress[-1] == (8, 8)


def test_download_mod_file_builds_absolute_url(tmp_path, monkeypatch):
    seen = {}

    class _Resp:
        status_code = 200
        headers = {"content-length": "2"}
        url = "https://www.adofaitools.top/api/mod-files/f1/download"

        @staticmethod
        def iter_content(chunk_size):
            yield b"ok"

    def fake_get(url, **kwargs):
        seen["url"] = url
        seen["authorization"] = kwargs["headers"].get("Authorization")
        return _Resp()

    monkeypatch.setattr("requests.get", fake_get)
    target = adofaitools.download_mod_file(
        "tok", "MOD", "mod-x", "/api/mod-files/f1/download", tmp_path,
        file_name="Thing.zip",
    )
    assert seen["url"] == adofaitools.ADOFAI_TOOLS_BASE + "/api/mod-files/f1/download"
    assert seen["authorization"] == "Bearer tok"
    assert target.name == "Thing.zip"


def test_extract_access_token_shapes():
    from adofai_publisher.workers import _extract_access_token

    assert _extract_access_token({"accessToken": "a1"}) == "a1"
    assert _extract_access_token({"data": {"accessToken": "a2"}}) == "a2"
    assert _extract_access_token({"data": {"access_token": "a3"}}) == "a3"
    assert _extract_access_token({"token": "a4"}) == "a4"
    assert _extract_access_token({"data": {}}) == ""
    assert _extract_access_token(None) == ""


def test_list_and_detail_normalization_never_offer_implicit_download():
    listing = normalize_mod(
        {"slug": "mod-x", "displayName": "X", "resourceType": "MOD", "latestVersion": {"versionId": "1.0"}}
    )
    assert listing["download_url"] == ""
    detail = normalize_mod(
        {
            "slug": "mod-x",
            "displayName": "X",
            "latestVersion": {"id": "p1", "versionId": "1.0"},
            "versions": [
                {
                    "id": "p1",
                    "versionId": "1.0",
                    "files": [
                        {"status": "READY", "name": "X.zip", "downloadUrl": "/api/mod-files/f/download"}
                    ],
                }
            ],
        }
    )
    assert detail["download_url"] == ""
    assert detail["file_name"] == ""
    assert adofaitools.version_items(detail["raw"])[0]["files"][0]["downloadUrl"] == "/api/mod-files/f/download"


def test_total_from_content_range():
    from adofai_publisher.adofaitools import _total_from_content_range

    assert _total_from_content_range("bytes 0-1023/620392") == 620392
    assert _total_from_content_range("bytes 100-/47605586") == 47605586
    assert _total_from_content_range("garbage") == 0
    assert _total_from_content_range("") == 0


def test_download_resumes_after_interruption(tmp_path, monkeypatch):
    payload = b"0123456789" * 10
    calls = {"n": 0}

    class _Resp:
        def __init__(self, status, body, headers):
            self.status_code = status
            self._body = body
            self.headers = headers
            self.url = "https://www.adofaitools.top/api/mod-files/f/download"

        def iter_content(self, chunk_size):
            for start in range(0, len(self._body), chunk_size):
                yield self._body[start:start + chunk_size]

        def close(self):
            pass

    def fake_get(url, headers=None, **kwargs):
        calls["n"] += 1
        start = 0
        rng = (headers or {}).get("Range", "")
        if rng.startswith("bytes="):
            start = int(rng[6:].split("-")[0])
        if calls["n"] == 1:
            # 第一次只给一半就断流
            return _Resp(200, payload[:50], {"content-length": str(len(payload))})
        return _Resp(
            206,
            payload[start:],
            {
                "content-range": f"bytes {start}-{len(payload)-1}/{len(payload)}",
                "content-length": str(len(payload) - start),
            },
        )

    monkeypatch.setattr("requests.get", fake_get)
    target = adofaitools.download_mod_file(
        "tok", "MOD", "mod-x", "/api/mod-files/f/download", tmp_path,
        file_name="Big.zip",
    )
    assert target.read_bytes() == payload
    assert calls["n"] >= 2
