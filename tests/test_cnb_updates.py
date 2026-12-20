"""CNB 优先的更新查询离线回归，全部请求入口均以合成桩替换。"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
import requests

from adofai_publisher import cnb_update
from adofai_publisher.cnb_manifest import package_url
from adofai_publisher.self_update import SelfUpdateError, pick_exe_asset
from adofai_publisher.updates import UpdateError, check_for_update

REPO = "DeanClock/ADOFAI-GO"
GITHUB_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
CNB_URL = "https://cnb.cool/DeanClock/ADOFAI-GO/-/releases"
MANIFEST = {"schema": 1, "version": "0.18.1", "notes": "修复下载与更新问题，提升稳定性。",
            "size": 123456, "sha256": "a" * 64, "exe_sha256": "b" * 64}

def _response(payload=None, status=200):
    return SimpleNamespace(status_code=status, json=lambda: payload)

def _github_payload(tag="v0.18.2", body="GitHub 补充更新说明"):
    return {"tag_name": tag, "body": body, "html_url": f"https://github.com/{REPO}/releases/tag/{tag}",
            "assets": [{"name": f"ADOFAI-GO-{tag}.exe", "size": 10,
                        "browser_download_url": f"https://example.test/ADOFAI-GO-{tag}.exe"}]}

def _forbid(*args, **kwargs):
    pytest.fail("不应发起网络请求")

def test_official_newer_manifest_uses_cnb_only(monkeypatch):
    manifest, timeouts = dict(MANIFEST), []
    def fake_fetch(*, timeout):
        timeouts.append(timeout)
        return manifest
    monkeypatch.setattr(cnb_update, "fetch_manifest", fake_fetch)
    monkeypatch.setattr(requests, "get", _forbid)
    result = check_for_update(REPO, "0.18.0", timeout=2.5)
    assert timeouts == [2.5]
    assert (result["source"], result["latest"], result["has_update"]) == ("cnb", "v0.18.1", True)
    assert result["body"] == manifest["notes"] and result["html_url"] == CNB_URL
    assets = result["assets"]
    assert len(assets) == 1 and isinstance(assets[0], dict)
    asset = assets[0]
    assert (asset["source"], asset["name"], asset["url"]) == (
        "cnb", "ADOFAI-GO-v0.18.1.zip", package_url("0.18.1")
    )
    assert asset["manifest"] == manifest and pick_exe_asset(assets) is asset

@pytest.mark.parametrize("failure", [SelfUpdateError("合成 CNB 失败"), ValueError("合成清单无效")])
def test_official_cnb_failure_falls_back_to_github(monkeypatch, failure):
    calls = []
    def bad_fetch(*, timeout):
        raise failure
    def fake_get(url, headers=None, timeout=None, **kwargs):
        assert kwargs["allow_redirects"] is False and callable(kwargs["auth"])
        calls.append((url, timeout))
        return _response(_github_payload())
    monkeypatch.setattr(cnb_update, "fetch_manifest", bad_fetch)
    monkeypatch.setattr(requests, "get", fake_get)
    result = check_for_update(REPO, "0.18.0", timeout=4.0)
    assert calls == [(GITHUB_URL, 4.0)]
    assert (result["latest"], result["has_update"], result["body"]) == (
        "v0.18.2", True, "GitHub 补充更新说明"
    )

@pytest.mark.parametrize("version", ["0.17.9", "0.18.0"])
def test_official_cnb_without_newer_version_checks_github(monkeypatch, version):
    manifest, calls = dict(MANIFEST, version=version), []
    def fake_get(url, headers=None, timeout=None, **kwargs):
        assert kwargs["allow_redirects"] is False and callable(kwargs["auth"])
        calls.append((url, timeout))
        return _response(_github_payload(tag="v0.18.1", body="GitHub 补漏说明"))
    monkeypatch.setattr(cnb_update, "fetch_manifest", lambda *, timeout: manifest)
    monkeypatch.setattr(requests, "get", fake_get)
    result = check_for_update(REPO, "0.18.0", timeout=3.0)
    assert calls == [(GITHUB_URL, 3.0)]
    assert (result["latest"], result["has_update"], result["body"]) == (
        "v0.18.1", True, "GitHub 补漏说明"
    )

def test_github_failure_returns_no_update_only_when_manifest_is_current(monkeypatch):
    manifest = dict(MANIFEST, version="0.18.0")
    monkeypatch.setattr(cnb_update, "fetch_manifest", lambda *, timeout: manifest)
    monkeypatch.setattr(requests, "get", lambda *a, **k: _response(status=503))
    result = check_for_update(REPO, "0.18.0", timeout=1.5)
    assert (result["source"], result["latest"], result["has_update"]) == ("cnb", "v0.18.0", False)
    monkeypatch.setattr(cnb_update, "fetch_manifest", lambda *, timeout: dict(MANIFEST, version="0.17.9"))
    with pytest.raises(UpdateError):
        check_for_update(REPO, "0.18.0", timeout=1.5)

def test_custom_repo_uses_github_only(monkeypatch):
    calls = []
    def fake_get(url, headers=None, timeout=None):
        calls.append((url, timeout))
        return _response(_github_payload(tag="v1.2.3"))
    monkeypatch.setattr(cnb_update, "fetch_manifest", _forbid)
    monkeypatch.setattr(requests, "get", fake_get)
    result = check_for_update("someone/custom-repo", "1.2.0", timeout=7.0)
    assert calls == [("https://api.github.com/repos/someone/custom-repo/releases/latest", 7.0)]
    assert result["latest"] == "v1.2.3" and result["has_update"] is True

def test_local_override_precedes_cnb_and_github(tmp_path, monkeypatch):
    exe = tmp_path / "ADOFAI_GO_v9.9.9.exe"
    exe.write_bytes(b"synthetic")
    release = tmp_path / "release.json"
    release.write_text(json.dumps({
        "tag_name": "v9.9.9", "body": "本地合成更新", "html_url": CNB_URL,
        "assets": [{"name": exe.name, "size": exe.stat().st_size, "browser_download_url": exe.name}],
    }), encoding="utf-8")
    monkeypatch.setenv("ADOFAI_UPDATE_RELEASE_FILE", str(release))
    monkeypatch.setattr(cnb_update, "fetch_manifest", _forbid)
    monkeypatch.setattr(requests, "get", _forbid)
    result = check_for_update(REPO, "0.17.20", timeout=1.0)
    asset = result["assets"][0]
    assert result["latest"] == "v9.9.9" and result["has_update"] is True
    assert asset["local"] is True and asset["url"] == str(exe.resolve())
