"""官方源整链路回归。用 requests 真实会话与内存适配器，不发网络请求。"""
import hashlib
from contextlib import contextmanager
import io
import json
from pathlib import Path
import sys
import threading
import zipfile

import pytest
import requests

from adofai_publisher import cnb_http, cnb_update, self_update
from adofai_publisher.cnb_manifest import package_url
from adofai_publisher.self_update import SelfUpdateError, SelfUpdateCancelled
from adofai_publisher.updates import check_for_update
from adofai_publisher.workers import UpdateCheckWorker, UpdateDownloadWorker


def test_native_session_can_follow_one_verified_redirect(monkeypatch):
    seen = []

    def offline_send(self, request, **kwargs):
        assert "Cookie" not in request.headers and "Authorization" not in request.headers
        assert not kwargs["proxies"]
        seen.append(request.url)
        response = requests.Response()
        response.request = request
        response.url = request.url
        response.raw = io.BytesIO(b"demo")
        response.status_code = 302 if len(seen) == 1 else 200
        if response.status_code == 302:
            response.headers["Location"] = "https://asset.cnb.cool/release/demo"
            response.headers["Set-Cookie"] = "private=do-not-forward"
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", offline_send)
    url = package_url("0.18.1")
    with cnb_http.open_public(url, timeout=2) as response:
        assert response.content == b"demo"
    assert seen == [url, "https://asset.cnb.cool/release/demo"]


def sha(data):
    return hashlib.sha256(data).hexdigest()


class Remote:
    """仅替换 HTTP 传输，保留查询、挑选、写入、解压和回退路径。"""
    exe = b"MZ offline synthetic placeholder"
    version = "9.0.1"

    def __init__(self, version=None, exe=None):
        self.version = version or self.version
        self.exe = exe or self.exe
        self.calls = []
        self.error = None
        self.github = self.exe
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("ADOFAI GO.exe", self.exe)
            archive.writestr("ADOFAI GO.exe.sha256", f"{sha(self.exe)}  ADOFAI GO.exe\n")
            archive.writestr("portable.txt", b"")
        self.payload = buf.getvalue()
        self.manifest = dict(schema=1, version=self.version, size=len(self.payload),
                             notes="修复显示异常", sha256=sha(self.payload), exe_sha256=sha(self.exe))

    @contextmanager
    def open(self, url, **kwargs):
        self.calls.append(url)
        if url == cnb_http.MANIFEST_URL:
            data = json.dumps(self.manifest).encode()
        elif url == package_url(self.version):
            if self.error:
                raise self.error
            data = self.payload
        else:
            assert url == self.version
            data = self.github
        response = requests.Response()
        response.raw = io.BytesIO(data)
        response.status_code = 200
        with response:
            yield response


@pytest.fixture
def remote(monkeypatch, tmp_path):
    site = Remote()
    monkeypatch.delenv(self_update.RELEASE_FILE_ENV, raising=False)
    monkeypatch.setattr(cnb_http, "open_public", site.open)
    monkeypatch.setattr(cnb_http, "open_github_mirror", site.open)
    monkeypatch.setattr(self_update, "download_dir", lambda: tmp_path)
    monkeypatch.setattr(requests, "get", lambda *a, **kw: pytest.fail("意外请求 GitHub API"))
    monkeypatch.setattr("socket.socket.connect", lambda *a: pytest.fail("意外联网"))
    return site


def get_asset():
    result = check_for_update(cnb_update.REPO, "0.18.0")
    return self_update.pick_exe_asset(result["assets"])


@pytest.mark.parametrize("fallback", [True, False])
def test_check_and_download_workers_stage_verified_exe(remote, fallback):
    if fallback:
        remote.error = cnb_http.CnbUnavailable("离线模拟网络中断")
    query = UpdateCheckWorker(cnb_update.REPO, "0.18.0")
    checked, finished, errors, stages = [], [], [], []
    query.finished.connect(checked.append)
    query.failed.connect(errors.append)
    query.run()
    assert not errors
    worker = UpdateDownloadWorker(self_update.pick_exe_asset(checked[0]["assets"]))
    worker.failed.connect(errors.append)
    worker.finished.connect(finished.append)
    worker.stage.connect(stages.append)
    worker.run()
    assert not errors and finished == [worker.result]
    result = finished[0]
    assert result["source"] == ("github" if fallback else "cnb")
    assert result["checksum_verified"] and result["sha256"] == sha(remote.exe)
    assert result["sha256"] == result["checksum_expected"]
    assert result["size"] == len(remote.exe)
    path = Path(result["path"])
    assert path.read_bytes() == remote.exe and list(path.parent.iterdir()) == [path]
    assert stages == (["download", "github", "checksum"] if fallback else ["download", "checksum"])
    assert remote.calls == [cnb_http.MANIFEST_URL, package_url(remote.version)] + (
        [remote.version] if fallback else [])


@pytest.mark.parametrize("failure", ["invalid_url", "sha256", "exe_sha256", "long", "short", "redirect"])
def test_corruption_never_swaps_sources_or_overwrites_previous_package(remote, tmp_path, failure):
    old = tmp_path / "ADOFAI GO.exe"
    old.write_bytes(b"previous")
    if failure in ("sha256", "exe_sha256"):
        remote.manifest[failure] = "a" * 64
    elif failure == "long":
        remote.payload += b"+"
    elif failure == "short":
        remote.payload = remote.payload[:-1]
    elif failure == "redirect":
        remote.error = SelfUpdateError("非预期跳转")
    asset = get_asset()
    if failure == "invalid_url":
        asset["url"] += "?invalid"
    with pytest.raises(SelfUpdateError):
        self_update.download_release_update(asset, None)
    assert remote.version not in remote.calls
    assert old.read_bytes() == b"previous" and list(tmp_path.rglob("*.exe")) == [old]


def test_wrong_mirror_exe_is_rejected(remote, tmp_path):
    remote.error = cnb_http.CnbUnavailable("连接失败")
    remote.github = b"different build"
    with pytest.raises(SelfUpdateError, match="SHA256"):
        self_update.download_release_update(get_asset(), None)
    assert not list(tmp_path.rglob("*.exe"))


@pytest.mark.parametrize("stage", ["download", "github", "checksum"])
def test_cancellation_does_not_trigger_retry(remote, tmp_path, stage):
    cancel = threading.Event()
    if stage == "github":
        remote.error = cnb_http.CnbUnavailable("连接失败")
    with pytest.raises(SelfUpdateCancelled):
        self_update.download_release_update(
            get_asset(), None, cancel_event=cancel, on_stage=lambda value: cancel.set() if value == stage else None)
    assert remote.version not in remote.calls and not list(tmp_path.rglob("*.exe"))


def test_manifest_response_size_limit(remote):
    remote.manifest["notes"] = "一" * 70000
    with pytest.raises(SelfUpdateError, match="限制"):
        cnb_update.fetch_manifest(timeout=1)



def test_users_can_cancel_after_a_transport_failure(remote):
    stop = threading.Event()

    class Vanished:
        def __enter__(self):
            stop.set()
            raise cnb_http.CnbUnavailable("连接中断")
        def __exit__(self, *args):
            return False

    from unittest.mock import patch
    asset = get_asset()
    with patch.object(cnb_http, "open_public", return_value=Vanished()), \
         pytest.raises(SelfUpdateCancelled):
        self_update.download_release_update(asset, None, cancel_event=stop)
    assert remote.calls == [cnb_http.MANIFEST_URL]


@pytest.mark.parametrize("host", ["release-assets.githubusercontent.com", "objects.githubusercontent.com"])
def test_same_version_github_download_redirect(monkeypatch, host):
    calls = []
    url = "https://github.com/DeanClock/ADOFAI-GO/releases/download/v0.18.1/ADOFAI-GO-v0.18.1.exe"

    def send(self, request, **kwargs):
        calls.append(request.url)
        assert "Cookie" not in request.headers and "Authorization" not in request.headers
        resp = requests.Response()
        resp.raw = io.BytesIO(b"content")
        resp.status_code = 302 if len(calls) == 1 else 200
        resp.url = request.url
        resp.request = request
        if resp.status_code == 302:
            resp.headers["Location"] = f"https://{host}/demo?key=demo"
        return resp

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    with cnb_http.open_github_mirror("0.18.1", timeout=1, cancel_event=None,
                                     total_timeout=None) as response:
        assert response.content == b"content"
    assert calls == [url, f"https://{host}/demo?key=demo"]



def test_no_cancel_budget_given_still_respects_cancel(monkeypatch):
    stop = threading.Event()
    stop.set()
    monkeypatch.setattr(requests, "Session", lambda: pytest.fail("取消后不应建立会话"))
    with pytest.raises(SelfUpdateCancelled):
        with cnb_http.open_public(package_url("0.18.1"), timeout=1, cancel_event=stop):
            pytest.fail("不应进入下载")


@pytest.mark.parametrize("case", ["valid", "digest_only", "side_only", "missing", "downgrade",
                                  "wrong_name", "conflict", "bad_size", "missing_metadata"])
def test_independent_official_fallback(monkeypatch, tmp_path, case):
    from types import SimpleNamespace

    version = "0.18.2"
    exe = b"demo"
    url = cnb_http.github_exe_url(version)
    name = url.rsplit("/", 1)[1]
    asset = dict(name=name, browser_download_url=url, size=len(exe), digest="sha256:" + sha(exe))
    assets = [asset, dict(name=name+".sha256", browser_download_url=url+".sha256", size=100)]
    if case in ("missing", "side_only"):
        del asset["digest"]
    if case in ("missing", "digest_only"):
        assets.pop()
    if case == "downgrade":
        asset["browser_download_url"] = url.replace("https:", "http:")
    if case == "bad_size":
        asset["size"] = "bad"
    if case == "missing_metadata":
        assets = []
    if case == "conflict":
        asset["digest"] = "sha256:" + "0"*64

    def github(url, **options):
        assert options["allow_redirects"] is False
        assert options["auth"]("request") == "request"
        return SimpleNamespace(status_code=200, json=lambda: dict(tag_name="v"+version, assets=assets))

    calls = []
    @contextmanager
    def response(v, checksum=False, **kw):
        calls.append((v, checksum))
        assert v == version
        result = requests.Response()
        filename = "different.exe" if case == "wrong_name" else name
        result.raw = io.BytesIO(f"{sha(exe)}  {filename}\n".encode() if checksum else exe)
        with result:
            yield result

    current = dict(version="0.18.0", notes="测试", size=100)
    monkeypatch.setattr(requests, "get", github)
    monkeypatch.setattr(cnb_update, "fetch_manifest", lambda **kw: current)
    monkeypatch.setattr(cnb_http, "open_github_mirror", response)
    result = check_for_update(cnb_update.REPO, "0.18.0")
    if case == "bad_size":
        assert result["source"] == "cnb" and not result["has_update"]
        return
    chosen = self_update.pick_exe_asset(result["assets"])
    if case in ("missing", "downgrade", "missing_metadata"):
        assert chosen is None and result["manual_only"] and not calls
    elif case in ("wrong_name", "conflict"):
        with pytest.raises(SelfUpdateError):
            self_update.download_release_update(chosen, None, dest_dir=tmp_path)
        assert calls == [(version, True)] and not list(tmp_path.rglob("*.exe"))
    else:
        stored = self_update.download_release_update(chosen, None, dest_dir=tmp_path)
        assert stored["checksum_verified"] and stored["sha256"] == sha(exe)
        assert Path(stored["path"]).read_bytes() == exe
        assert calls[-1] == (version, False)



@pytest.mark.skipif(sys.platform != "win32", reason="Windows 更新助手")
@pytest.mark.parametrize("portable", [False, True], ids=["appdata", "portable"])
@pytest.mark.parametrize("first", ["cnb", "github"])
def test_two_sources_preserve_data_and_last_good_build(tmp_path, monkeypatch, first, portable):
    """用同一假安装目录走两次更新，第三次替换后注入故障，回滚到第二版。"""
    from types import SimpleNamespace
    from adofai_publisher import config

    monkeypatch.delenv(self_update.RELEASE_FILE_ENV, raising=False)
    monkeypatch.setattr("socket.socket.connect", lambda *a: pytest.fail("禁止访问真实站点"))
    monkeypatch.setattr(self_update, "download_dir", lambda: tmp_path / "updates")
    app = tmp_path / "mock-install"
    app.mkdir()
    exe = app / "ADOFAI GO.exe"
    marker = app / "portable.txt"
    if portable:
        marker.write_bytes(b"keep")
    appdata = tmp_path / "appdata"
    profile = app / "ADOFAI GO 数据" if portable else appdata / config.APP_NAME
    profile.mkdir(parents=True)
    sample = profile / "sentinel.txt"
    sample.write_bytes(b"demo-only")
    previous = b"original dummy"
    exe.write_bytes(previous)
    other = "github" if first == "cnb" else "cnb"
    current = "9.0.0"

    for index, source in enumerate((first, other, first), start=1):
        version = f"9.0.{index}"
        payload = f"synthetic program {index}".encode()
        site = Remote(version, payload)
        def api_unavailable(**kw):
            raise cnb_http.CnbUnavailable("模拟 CNB 清单不可用")
        def github_api(*args, **kwargs):
            assert source == "github"
            url = cnb_http.github_exe_url(version)
            asset = dict(name=url.rsplit("/", 1)[1], size=len(payload),
                         browser_download_url=url, digest="sha256:" + sha(payload))
            return SimpleNamespace(status_code=200, json=lambda: dict(tag_name="v"+version, assets=[asset]))
        with monkeypatch.context() as patch:
            patch.setattr(cnb_http, "open_public", site.open)
            patch.setattr(cnb_http, "open_github_mirror", site.open)
            patch.setattr(requests, "get", github_api)
            if source == "github":
                patch.setattr(cnb_update, "fetch_manifest", api_unavailable)
            info = check_for_update(cnb_update.REPO, current)
            assert info["source"] == source and info["has_update"]
            result = self_update.download_release_update(self_update.pick_exe_asset(info["assets"]), None)
            assert result["source"] == source and result["sha256"] == sha(payload)
            assert Path(result["path"]).read_bytes() == payload
            rollback = index == 3
            if rollback:
                script = self_update.build_install_script()
                check = "$actual = Get-Sha256Hex $TargetPath"
                assert script.count(check) == 1
                patch.setattr(self_update, "build_install_script",
                              lambda: script.replace(check, "$actual = 'synthetic mismatch'"))
            processes = []
            log = tmp_path / f"install-{index}.log"
            self_update.launch_install_helper(exe, result["path"], result["sha256"],
                                              parent_pid=2147483647, wait_seconds=1,
                                              log_path=log, process_out=processes)
            assert processes[0].wait(timeout=35) == (1 if rollback else 0)
            assert exe.read_bytes() == (previous if rollback else payload)
            assert (app / "ADOFAI GO.exe.old").read_bytes() == previous
            if rollback:
                assert "rollback completed" in log.read_text(encoding="utf-8-sig")
            assert marker.exists() is portable
            if portable:
                assert marker.read_bytes() == b"keep"
            patch.delenv("ADOFAI_TUF_HOME", raising=False)
            patch.setenv("APPDATA", str(appdata))
            patch.setattr(sys, "frozen", True, raising=False)
            patch.setattr(sys, "executable", str(exe))
            assert config.base_dir() == profile
            assert sample.read_bytes() == b"demo-only"
        current, previous = version, payload
