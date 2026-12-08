"""应用内更新的离线单测：假网络、假文件，绝不替换本机 exe。"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
import requests

from adofai_publisher import self_update
from adofai_publisher.self_update import (
    SelfUpdateCancelled,
    SelfUpdateError,
    build_install_script,
    download_file,
    download_release_update,
    fetch_checksum,
    find_checksum_asset,
    install_target,
    launch_install_helper,
    parse_checksum,
    pick_exe_asset,
    safe_download_name,
    sha256_file,
)
from adofai_publisher.workers import UpdateDownloadWorker


def _asset(path: Path, name: str | None = None) -> dict:
    data = path.read_bytes()
    return {
        "name": name or path.name,
        "size": len(data),
        "url": str(path),
        "local": True,
    }


class _FakeResponse:
    def __init__(self, chunks=None, *, status=200, headers=None, text=""):
        self.status_code = status
        self.headers = headers or {}
        self._chunks = list(chunks or [])
        self.text = text
        self.closed = False

    def iter_content(self, chunk_size=1024):
        yield from self._chunks

    def close(self):
        self.closed = True


def _mock_update_get(monkeypatch, fake_get):
    # Updates now use an owner-scoped Session transport. Keep these HTTP unit
    # tests at the get boundary and fail if any real adapter would be reached.
    monkeypatch.setattr(requests.Session, "get", staticmethod(fake_get))

    def unexpected_send(*_args, **_kwargs):
        pytest.fail("unexpected network in synthetic update unit test")

    monkeypatch.setattr("adofai_publisher.download_transport.StreamingDownloadAdapter.send",
                        unexpected_send)
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", unexpected_send)


# -- 资产与摘要 -------------------------------------------------------------


def test_pick_exe_asset_ignores_checksum_and_prefers_adofai():
    assets = [
        {"name": "README.txt", "url": "https://example.com/readme"},
        {"name": "other.exe", "url": "https://example.com/other.exe"},
        {"name": "ADOFAI_GO_v1.exe", "url": "https://example.com/app.exe"},
        {"name": "ADOFAI_GO_v1.exe.sha256", "url": "https://example.com/app.exe.sha256"},
    ]
    assert pick_exe_asset(assets)["name"] == "ADOFAI_GO_v1.exe"
    assert pick_exe_asset(assets[2:])["name"] == "ADOFAI_GO_v1.exe"
    assert pick_exe_asset([]) is None
    assert pick_exe_asset(None) is None


def test_find_checksum_asset_matches_common_suffixes():
    exe = {"name": "ADOFAI_GO_v1.exe", "url": "https://example.com/app.exe"}
    for name in (
        "ADOFAI_GO_v1.exe.sha256",
        "ADOFAI_GO_V1.EXE.SHA256",
        "ADOFAI_GO_v1.exe.sha256.txt",
        "ADOFAI_GO_v1.exe.sha256sum",
    ):
        assets = [{"name": name, "url": "https://example.com/sum"}]
        assert find_checksum_asset(assets, exe) is not None
    assert find_checksum_asset([], exe) is None
    assert find_checksum_asset(
        [{"name": "other.exe.sha256", "url": "x"}], exe
    ) is None


def test_parse_checksum_accepts_common_formats():
    digest = "a" * 64
    assert parse_checksum(digest) == digest
    assert parse_checksum(f"{digest}  ADOFAI_GO.exe") == digest
    assert parse_checksum(digest.upper()) == digest
    assert parse_checksum("SHA256 (file) = " + digest) == digest
    assert parse_checksum("not a checksum") is None
    assert parse_checksum("") is None


def test_sha256_file_matches_hashlib(tmp_path):
    path = tmp_path / "payload.bin"
    data = b"adofai-go" * 1000
    path.write_bytes(data)
    assert sha256_file(path) == hashlib.sha256(data).hexdigest()


def test_safe_download_name_strips_directories():
    assert safe_download_name({"name": "../../evil.exe"}) == "evil.exe"
    assert safe_download_name({"name": "setup.txt"}) == "ADOFAI_GO_update.exe"
    assert safe_download_name({}) == "ADOFAI_GO_update.exe"


# -- 下载 -------------------------------------------------------------------


def test_download_file_local_reports_progress_and_replaces_target(tmp_path):
    source = tmp_path / "source.exe"
    data = b"x" * (300 * 1024)
    source.write_bytes(data)
    dest = tmp_path / "downloads" / "new.exe"
    seen: list[tuple[int, int]] = []

    received = download_file(
        _asset(source),
        dest,
        progress=lambda done, total: seen.append((done, total)),
    )

    assert received == len(data)
    assert dest.read_bytes() == data
    assert seen and seen[-1] == (len(data), len(data))
    assert not (tmp_path / "downloads" / "new.exe.part").exists()


def test_download_file_local_missing_source(tmp_path):
    with pytest.raises(SelfUpdateError, match="不存在"):
        download_file(
            {"name": "new.exe", "url": str(tmp_path / "missing.exe"), "local": True},
            tmp_path / "new.exe",
        )


def test_download_file_local_cancel_cleans_partial_file(tmp_path):
    source = tmp_path / "source.exe"
    source.write_bytes(b"x" * 1024)
    dest = tmp_path / "new.exe"
    event = __import__("threading").Event()
    event.set()

    with pytest.raises(SelfUpdateCancelled):
        download_file(
            _asset(source),
            dest,
            cancel_event=event,
        )

    assert not dest.exists()
    assert not Path(str(dest) + ".part").exists()


def test_download_file_http_success(monkeypatch, tmp_path):
    data = b"http-payload" * 1000

    def fake_get(url, **kwargs):
        assert kwargs["stream"] is True
        return _FakeResponse(
            [data[:5000], data[5000:]],
            headers={"Content-Length": str(len(data))},
        )

    _mock_update_get(monkeypatch, fake_get)
    dest = tmp_path / "http.exe"
    received = download_file(
        {"name": "http.exe", "url": "https://example.com/a.exe"},
        dest,
    )

    assert received == len(data)
    assert dest.read_bytes() == data


def test_download_file_http_403_is_readable(monkeypatch, tmp_path):
    def fake_get(url, **kwargs):
        return _FakeResponse(status=403)

    _mock_update_get(monkeypatch, fake_get)

    with pytest.raises(SelfUpdateError, match="403"):
        download_file(
            {"name": "a.exe", "url": "https://example.com/a.exe"},
            tmp_path / "a.exe",
        )


def test_download_file_http_network_error_is_readable(monkeypatch, tmp_path):
    def fake_get(url, **kwargs):
        raise requests.ConnectionError("connection reset")

    _mock_update_get(monkeypatch, fake_get)

    with pytest.raises(SelfUpdateError, match="网络不通"):
        download_file(
            {"name": "a.exe", "url": "https://example.com/a.exe"},
            tmp_path / "a.exe",
        )


def test_download_file_rejects_non_http_remote_url(tmp_path):
    with pytest.raises(SelfUpdateError, match="地址无效"):
        download_file(
            {"name": "a.exe", "url": "ftp://example.com/a.exe"},
            tmp_path / "a.exe",
        )


def test_download_file_detects_incomplete_download(monkeypatch, tmp_path):
    def fake_get(url, **kwargs):
        return _FakeResponse(
            [b"short"],
            headers={"Content-Length": "100"},
        )

    _mock_update_get(monkeypatch, fake_get)

    with pytest.raises(SelfUpdateError, match="不完整"):
        download_file(
            {"name": "a.exe", "url": "https://example.com/a.exe"},
            tmp_path / "a.exe",
        )
    assert not (tmp_path / "a.exe").exists()


# -- 校验 -------------------------------------------------------------------


def test_fetch_checksum_local_and_bad_format(tmp_path):
    good = tmp_path / "a.exe.sha256"
    digest = "b" * 64
    good.write_text(f"{digest}  a.exe\n", encoding="utf-8")
    assert fetch_checksum(_asset(good)) == digest

    bad = tmp_path / "bad.sha256"
    bad.write_text("what is this", encoding="utf-8")
    with pytest.raises(SelfUpdateError, match="格式"):
        fetch_checksum(_asset(bad))


def test_download_release_update_verifies_checksum(tmp_path):
    exe = tmp_path / "ADOFAI_GO_v9.exe"
    exe.write_bytes(b"new build" * 500)
    digest = hashlib.sha256(exe.read_bytes()).hexdigest()
    checksum = tmp_path / "ADOFAI_GO_v9.exe.sha256"
    checksum.write_text(f"{digest}  {exe.name}\n", encoding="utf-8")
    dest_dir = tmp_path / "downloads"
    stages: list[str] = []

    result = download_release_update(
        _asset(exe), _asset(checksum), dest_dir=dest_dir, on_stage=stages.append
    )

    assert result["checksum_verified"] is True
    assert result["sha256"] == digest
    assert stages == ["download", "checksum"]
    assert Path(result["path"]).read_bytes() == exe.read_bytes()


@pytest.mark.parametrize("cancel_at", ["hash-during", "hash-after-no-sidecar", "sidecar"])
def test_download_release_update_cancel_during_verification_cleans_only_own_package(
    tmp_path, monkeypatch, cancel_at
):
    import threading
    source = tmp_path / "source.exe"
    source.write_bytes(b"synthetic update")
    destination = tmp_path / "download"
    destination.mkdir()
    retained = destination / "retained.exe"
    retained.write_bytes(b"previous retained update")
    event = threading.Event()
    digest = sha256_file(source)
    checksum = tmp_path / "source.exe.sha256"
    checksum.write_text(digest, encoding="ascii")
    original_hash = self_update.sha256_file

    def hashing(path, *, cancel_event=None):
        if cancel_at == "hash-during":
            event.set()
            if cancel_event is not None and cancel_event.is_set():
                raise SelfUpdateCancelled("cancelled during hash")
        actual = original_hash(path, cancel_event=cancel_event)
        if cancel_at == "hash-after-no-sidecar":
            event.set()
        return actual

    def fetching(_asset, **_kwargs):
        event.set()
        return digest

    monkeypatch.setattr(self_update, "sha256_file", hashing)
    if cancel_at == "sidecar":
        monkeypatch.setattr(self_update, "fetch_checksum", fetching)
    with pytest.raises(SelfUpdateCancelled):
        download_release_update(
            _asset(source), None if cancel_at != "sidecar" else _asset(checksum),
            dest_dir=destination, cancel_event=event,
        )
    assert not (destination / source.name).exists()
    assert not (destination / (source.name + ".part")).exists()
    assert retained.read_bytes() == b"previous retained update"


def test_update_download_cancel_after_success_preserves_published_result(tmp_path):
    source = tmp_path / "source.exe"
    source.write_bytes(b"completed synthetic update")
    worker = UpdateDownloadWorker(_asset(source), dest_dir=str(tmp_path / "download"))
    finished, cancelled = [], []
    worker.finished.connect(finished.append)
    worker.cancelled.connect(cancelled.append)
    worker.run()
    worker.cancel()
    assert len(finished) == 1
    assert worker.result == finished[0]
    assert Path(worker.result["path"]).read_bytes() == source.read_bytes()
    assert cancelled == []


def test_download_release_update_checksum_mismatch_removes_file(tmp_path):
    exe = tmp_path / "ADOFAI_GO_v9.exe"
    exe.write_bytes(b"new build")
    checksum = tmp_path / "ADOFAI_GO_v9.exe.sha256"
    checksum.write_text(f"{'c' * 64}  {exe.name}\n", encoding="utf-8")
    dest_dir = tmp_path / "downloads"

    with pytest.raises(SelfUpdateError, match="校验失败"):
        download_release_update(_asset(exe), _asset(checksum), dest_dir=dest_dir)

    assert list(dest_dir.glob("*")) == []


def test_download_release_update_without_checksum_warns(tmp_path):
    exe = tmp_path / "ADOFAI_GO_v9.exe"
    exe.write_bytes(b"new build")

    result = download_release_update(_asset(exe), None, dest_dir=tmp_path / "d")

    assert result["checksum_verified"] is False
    assert Path(result["path"]).is_file()


def test_download_release_update_removes_file_when_checksum_unreadable(tmp_path):
    exe = tmp_path / "ADOFAI_GO_v9.exe"
    exe.write_bytes(b"new build")
    checksum = tmp_path / "ADOFAI_GO_v9.exe.sha256"
    checksum.write_text("not a sha256 file", encoding="utf-8")
    dest_dir = tmp_path / "downloads"

    with pytest.raises(SelfUpdateError, match="格式"):
        download_release_update(_asset(exe), _asset(checksum), dest_dir=dest_dir)

    assert list(dest_dir.glob("*")) == []


# -- 替换目标与 helper ------------------------------------------------------


def test_install_target_uses_env_only_in_source_mode(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path / "data"))
    target = tmp_path / "target.exe"
    monkeypatch.setenv("ADOFAI_UPDATE_INSTALL_TARGET", str(target))
    monkeypatch.delattr(sys, "frozen", raising=False)

    assert install_target() == target.resolve()

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(target))
    assert install_target() == target.resolve()


def test_install_target_rejects_paths_inside_data_dir(tmp_path, monkeypatch):
    home = tmp_path / "data"
    home.mkdir()
    target = home / "target.exe"
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(home))
    monkeypatch.setenv("ADOFAI_UPDATE_INSTALL_TARGET", str(target))
    monkeypatch.delattr(sys, "frozen", raising=False)

    assert install_target() is None


def test_install_target_missing_env_returns_none(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path))
    monkeypatch.delenv("ADOFAI_UPDATE_INSTALL_TARGET", raising=False)
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert install_target() is None


def test_build_install_script_has_backup_rollback_and_hash():
    script = build_install_script()
    assert "param(" in script
    assert "$TargetPath.old" in script
    assert "Copy-Item" in script
    # 哈希用 .NET 算：部分 runner 的 PowerShell 没加载 Get-FileHash 命令。
    assert "Get-Sha256Hex $TargetPath" in script
    assert "System.Security.Cryptography.SHA256" in script
    assert "rollback completed" in script
    assert "Open-VerifiedProcess" in script
    assert "process identity mismatch" in script
    assert "bootloader still running" in script
    assert "rollback-failed" in script
    assert "phase=$phase" in script
    assert "Get-Process -Id $ParentPid" not in script
    # Terminal results survive a busy result lock as a validated fallback;
    # every record carries a monotonic revision for snapshot acknowledgement.
    assert "Write-FallbackResult" in script
    assert "helper-$PID-$(" in script  # immutable nonce path per fallback write
    assert "Read-SharedText" in script
    assert "[IO.FileShare]::Delete" in script
    assert "Get-KnownRevision" in script  # canonical + all fallbacks for this txn
    assert "$script:resultRevision" in script  # survives promoted-away fallbacks
    assert "ADOFAI_UPDATE_REVISION_HOOK" in script
    assert "revision=($existingRevision + 1)" in script
    assert "$state -notin @('complete', 'failed', 'restart-failed')" in script


def test_launch_install_helper_passes_paths_and_hash(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(self_update, "download_dir", lambda: tmp_path / "helper")
    target = tmp_path / "target.exe"
    target.write_bytes(b"old")
    new_file = tmp_path / "new.exe"
    new_file.write_bytes(b"new")
    captured: dict = {}

    def fake_popen(args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return object()

    monkeypatch.setattr(
        "adofai_publisher.self_update.subprocess.Popen", fake_popen
    )

    script = launch_install_helper(
        target, new_file, "d" * 64, parent_pid=4321, wait_seconds=12
    )

    assert script.is_file()
    assert script.read_text(encoding="utf-8-sig").startswith("param(")
    args = captured["args"]
    assert "-ParentPid" in args and args[args.index("-ParentPid") + 1] == "4321"
    assert args[args.index("-TargetPath") + 1] == str(target)
    assert args[args.index("-NewPath") + 1] == str(new_file)
    assert args[args.index("-ExpectedSha256") + 1] == "d" * 64
    assert args[args.index("-WaitSeconds") + 1] == "12"
    assert captured["kwargs"]["creationflags"] == 0x08000000


def test_launch_install_helper_requires_existing_download(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    with pytest.raises(SelfUpdateError, match="不存在"):
        launch_install_helper(
            tmp_path / "target.exe", tmp_path / "missing.exe"
        )


def test_launch_install_helper_non_windows_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(SelfUpdateError, match="Windows"):
        launch_install_helper(tmp_path / "target.exe", tmp_path / "new.exe")


def _run_helper_sync(script_args, timeout=120):
    return subprocess.run(
        script_args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        check=False,
    )


@pytest.mark.skipif(sys.platform != "win32", reason="helper 只在 Windows 运行")
def test_install_helper_replaces_dummy_exe_and_keeps_backup(tmp_path, monkeypatch):
    real_popen = subprocess.Popen
    monkeypatch.setattr(self_update, "download_dir", lambda: tmp_path / "helper")
    target = tmp_path / "target.exe"
    target.write_bytes(b"OLD BUILD")
    new_file = tmp_path / "new.exe"
    new_data = b"NEW BUILD" * 100
    new_file.write_bytes(new_data)
    digest = hashlib.sha256(new_data).hexdigest()
    captured: dict = {}

    def fake_popen(args, **kwargs):
        captured["args"] = args
        return object()

    monkeypatch.setattr(
        "adofai_publisher.self_update.subprocess.Popen", fake_popen
    )
    launch_install_helper(
        target, new_file, digest, parent_pid=2147483647, wait_seconds=1
    )
    args = captured["args"]
    monkeypatch.setattr(
        "adofai_publisher.self_update.subprocess.Popen", real_popen
    )
    completed = _run_helper_sync(args)

    if completed.returncode != 0:
        log_index = args.index("-LogPath") + 1
        log_path = Path(args[log_index])
        log_text = (
            log_path.read_text(encoding="utf-8", errors="replace")
            if log_path.is_file()
            else "<helper log missing>"
        )
        raise AssertionError(
            "helper failed\n"
            f"returncode={completed.returncode}\n"
            f"stdout={completed.stdout.decode(errors='replace')}\n"
            f"stderr={completed.stderr.decode(errors='replace')}\n"
            f"log:\n{log_text}"
        )
    assert target.read_bytes() == new_data
    assert (tmp_path / "target.exe.old").read_bytes() == b"OLD BUILD"
    assert not new_file.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="helper 只在 Windows 运行")
def test_install_helper_rolls_back_on_hash_mismatch(tmp_path, monkeypatch):
    real_popen = subprocess.Popen
    monkeypatch.setattr(self_update, "download_dir", lambda: tmp_path / "helper")
    target = tmp_path / "target.exe"
    target.write_bytes(b"OLD BUILD")
    new_file = tmp_path / "new.exe"
    new_file.write_bytes(b"NEW BUILD")
    captured: dict = {}

    def fake_popen(args, **kwargs):
        captured["args"] = args
        return object()

    monkeypatch.setattr(
        "adofai_publisher.self_update.subprocess.Popen", fake_popen
    )
    launch_install_helper(
        target,
        new_file,
        "0" * 64,
        parent_pid=2147483647,
        wait_seconds=1,
    )
    args = captured["args"]
    monkeypatch.setattr(
        "adofai_publisher.self_update.subprocess.Popen", real_popen
    )
    completed = _run_helper_sync(args)

    assert completed.returncode == 1
    assert target.read_bytes() == b"OLD BUILD"
    assert (tmp_path / "target.exe.old").read_bytes() == b"OLD BUILD"


# -- Bounded handoff and native coordination (synthetic files/processes) -----


@pytest.fixture
def handoff_home(tmp_path, monkeypatch):
    from adofai_publisher import update_handoff as handoff
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path / "profile"))
    monkeypatch.setattr(self_update, "download_dir", lambda: tmp_path / "helpers")
    return handoff


@pytest.mark.skipif(sys.platform != "win32", reason="Windows kernel coordination")
@pytest.mark.parametrize("mode", ["ready", "timeout", "early-exit", "cancel", "bad-ready"])
def test_prepare_handoff_only_commits_matching_ready(handoff_home, tmp_path, monkeypatch, mode):
    import json
    import uuid
    handoff = handoff_home
    package = tmp_path / "package.exe"
    package.write_bytes(b"not executable")
    seen = {}

    class Process:
        pid = 12345
        killed = False
        def poll(self): return 1 if mode == "early-exit" or self.killed else None
        def kill(self): self.killed = True
        def wait(self, timeout): return 1
    process = Process()

    def launch(*args, handoff, process_out, **kwargs):
        seen.update(handoff)
        process_out.append(process)
        if mode in {"ready", "cancel", "bad-ready"}:
            Path(handoff["ready"]).write_text(json.dumps({
                "transaction": handoff["transaction"],
                "pid": process.pid if mode != "bad-ready" else 99,
            }), encoding="utf-8")
        return tmp_path / "helper.ps1"

    monkeypatch.setattr(self_update, "launch_install_helper", launch)
    callback = (lambda: not seen) if mode == "cancel" else (lambda: True)
    scope = "Local\\AdofaiGO.update-test." + uuid.uuid4().hex
    if mode == "ready":
        assert handoff.prepare_install_helper(tmp_path / "target.exe", package, "a" * 64,
                                             callback, scope=scope, timeout=1) == tmp_path / "helper.ps1"
        assert Path(seen["commit"]).read_text() == seen["transaction"]
        assert not process.killed
    else:
        with pytest.raises(SelfUpdateError):
            handoff.prepare_install_helper(tmp_path / "target.exe", package, "a" * 64,
                                           callback, scope=scope, timeout=0.15)
        assert not list((tmp_path / "helpers").glob("handoff-*/commit"))
        assert handoff.read_install_result()["state"] == "handoff-failed"
    assert package.read_bytes() == b"not executable"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows kernel coordination")
def test_slow_popen_times_out_and_late_helper_never_commits(handoff_home, tmp_path, monkeypatch):
    import threading
    import time
    import uuid
    handoff = handoff_home
    release, stopped = threading.Event(), threading.Event()
    seen = {}
    class Process:
        pid = 123
        def poll(self): return None
        def kill(self): stopped.set()
        def wait(self, timeout): return 1
    def launch(*args, handoff, process_out, **kwargs):
        seen.update(handoff)
        assert release.wait(3)
        process_out.append(Process())
        return tmp_path / "late.ps1"
    monkeypatch.setattr(self_update, "launch_install_helper", launch)
    started = time.monotonic()
    try:
        with pytest.raises(SelfUpdateError, match="超时"):
            handoff.prepare_install_helper(tmp_path / "target.exe", tmp_path / "new.exe", "a" * 64,
                                           scope="Local\\AdofaiGO.update-test." + uuid.uuid4().hex,
                                           timeout=0.1)
        assert time.monotonic() - started < 1
    finally:
        release.set()
    assert stopped.wait(2)
    assert not Path(seen["commit"]).exists()


@pytest.fixture
def native_update(tmp_path, handoff_home):
    """Only owned stdin-controlled children; no installed executable is touched."""
    import json
    import time
    import uuid
    handoff = handoff_home
    api, sid, gate, reopen = handoff._names("Local\\AdofaiGO.update-test." + uuid.uuid4().hex)
    mutex, created = api.create_mutex(gate, sid)
    assert created
    api.kernel.ReleaseMutex(mutex)
    event = api.create_event(reopen, sid)
    children = []
    def child(*, guarded=False):
        code = "print('ready', flush=True); input()"
        if guarded:
            code = (
                "import sys; sys.path.insert(0, sys.argv[1]); "
                "from adofai_publisher.single_instance import SingleInstanceGuard; "
                "guard = SingleInstanceGuard(sys.argv[2]); assert guard.acquire(); " + code
            )
        process = subprocess.Popen([sys.executable, "-I", "-u", "-c", code,
                                    str(Path(__file__).resolve().parents[1]), gate.removesuffix(".install")],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True)
        children.append(process)
        assert process.stdout.readline().strip() == "ready"
        return process
    parent = child(guarded=True)
    target, package = tmp_path / "target.exe", tmp_path / "new.exe"
    target.write_bytes(b"original dummy")
    package.write_bytes(b"new dummy")
    home = handoff.base_dir()
    result = home / handoff.RESULT_NAME
    payload = {"parent": handoff._process_identity(parent.pid), "bootloader": None,
               "transaction": uuid.uuid4().hex, "ready": str(tmp_path / "ready.json"),
               "commit": str(tmp_path / "commit"), "abort": str(tmp_path / "abort"), "result": str(result),
               "gate": gate, "reopen": reopen, "restart": ""}
    # Production claims the outcome before spawning the helper; mirror it here.
    handoff._begin_install_result(payload["transaction"], {
        "transaction": payload["transaction"], "state": "handoff-starting",
        "phase": "handoff", "log": str(tmp_path / "install.log"), "acknowledged": False,
    })
    processes = []
    def launch(**kwargs):
        launch_install_helper(target, package, sha256_file(package), parent_pid=parent.pid,
                              handoff=payload, process_out=processes,
                              log_path=tmp_path / "install.log", wait_seconds=3,
                              unlock_seconds=0, **kwargs)
        return processes[-1]
    def ready():
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if Path(payload["ready"]).exists():
                try:
                    if json.loads(Path(payload["ready"]).read_text())["transaction"] == payload["transaction"]:
                        return
                except (ValueError, KeyError): pass
            assert processes[-1].poll() is None, (tmp_path / "install.log").read_text(encoding="utf-8-sig")
            time.sleep(0.02)
        pytest.fail("helper readiness timeout")
    def commit():
        path = Path(payload["commit"])
        staging = path.with_suffix(".tmp")
        staging.write_text(payload["transaction"], encoding="ascii")
        staging.replace(path)
    def finish_parent():
        parent.stdin.write("done\n")
        parent.stdin.flush()
        parent.wait(timeout=4)
    try:
        yield {"handoff": handoff, "payload": payload, "target": target, "package": package,
               "result": result, "home": home, "launch": launch, "ready": ready, "commit": commit,
               "finish_parent": finish_parent, "child": child, "scope": gate.removesuffix(".install")}
    finally:
        for process in processes + children:
            if process.poll() is None:
                process.kill()  # exact Popen HANDLE owned by this fixture
            process.wait(timeout=5)
            for stream in (process.stdin, process.stdout, process.stderr):
                if stream is not None: stream.close()
        api.kernel.CloseHandle(event)
        api.kernel.CloseHandle(mutex)


NATIVE_UPDATE = pytest.mark.skipif(sys.platform != "win32", reason="native PowerShell helper")


@NATIVE_UPDATE
@pytest.mark.parametrize("outcome", ["committed", "missing", "wrong", "aborted"])
def test_native_commit_between_probe_and_parent_exit(native_update, monkeypatch, tmp_path, outcome):
    """Pause after a missing-commit probe; never depend on scheduler luck."""
    import time
    case = native_update
    entered, release = tmp_path / "probe-entered", tmp_path / "probe-release"
    def ps_path(path):
        return "'" + str(path).replace("'", "''") + "'"
    anchor = "while (-not [IO.File]::Exists($handoff.commit)) {"
    pause = f"""
            [IO.File]::WriteAllText({ps_path(entered)}, 'entered')
            $probeDeadline = [DateTime]::UtcNow.AddSeconds(15)
            while (-not [IO.File]::Exists({ps_path(release)})) {{
                if ([DateTime]::UtcNow -ge $probeDeadline) {{ throw 'test probe timed out' }}
                Start-Sleep -Milliseconds 10
            }}
"""
    script = build_install_script()
    assert script.count(anchor) == 1
    monkeypatch.setattr(self_update, "build_install_script", lambda: script.replace(anchor, anchor + pause))
    helper = case["launch"]()
    case["ready"]()
    deadline = time.monotonic() + 8
    while not entered.exists():
        assert helper.poll() is None
        assert time.monotonic() < deadline, "helper never reached missing-commit probe"
        time.sleep(0.01)
    if outcome in {"committed", "aborted"}:
        case["commit"]()
    elif outcome == "wrong":
        Path(case["payload"]["commit"]).write_text("wrong-transaction", encoding="ascii")
    if outcome == "aborted":
        Path(case["payload"]["abort"]).write_text("abort", encoding="ascii")
    case["finish_parent"]()
    release.write_text("release", encoding="ascii")
    assert helper.wait(timeout=8) == (0 if outcome == "committed" else 6)
    result = case["handoff"].read_install_result()
    if outcome == "committed":
        assert case["target"].read_bytes() == b"new dummy"
        assert case["target"].with_suffix(".exe.old").read_bytes() == b"original dummy"
        assert result["state"] == "complete"
        assert not case["package"].exists()
    else:
        assert case["target"].read_bytes() == b"original dummy"
        assert not case["target"].with_suffix(".exe.old").exists()
        assert case["package"].exists()
        assert result["state"] != "complete"
        log = (tmp_path / "install.log").read_text(encoding="utf-8-sig")
        expected = {"missing": "handoff was not committed", "wrong": "invalid handoff commit",
                    "aborted": "handoff aborted"}
        assert expected[outcome] in log


@NATIVE_UPDATE
def test_native_ready_parent_wait_reopen_gate_and_success(native_update):
    import json
    case = native_update
    helper = case["launch"]()
    case["ready"]()
    assert case["handoff"].defer_launch_during_update(scope=case["scope"])
    assert case["target"].read_bytes() == b"original dummy"
    case["commit"]()
    assert helper.poll() is None
    case["finish_parent"]()
    assert helper.wait(timeout=8) == 0
    assert case["target"].read_bytes() == b"new dummy"
    assert case["target"].with_suffix(".exe.old").read_bytes() == b"original dummy"
    result = json.loads(case["result"].read_text(encoding="utf-8-sig"))
    assert result["state"] == "complete" and result["phase"] == "complete"
    assert result["package_retained"] is False
    assert not case["handoff"].defer_launch_during_update(scope=case["scope"])
    from adofai_publisher.single_instance import SingleInstanceGuard
    replacement = SingleInstanceGuard(case["scope"])
    try:
        assert replacement.acquire(), "guarded parent's GUI ownership must end with process exit"
    finally:
        replacement.close()


@NATIVE_UPDATE
@pytest.mark.parametrize("identity", ["parent", "bootloader"])
def test_native_identity_mismatch_never_replaces(native_update, identity):
    case = native_update
    if identity == "bootloader":
        process = case["child"]()
        case["payload"][identity] = case["handoff"]._process_identity(process.pid)
    case["payload"][identity]["created"] = "1"
    helper = case["launch"]()
    assert helper.wait(timeout=8) == 6
    # A helper that never takes the gate must not publish over the handoff.
    assert case["handoff"].read_install_result()["state"] == "handoff-starting"
    log_text = (case["home"].parent / "install.log").read_text(encoding="utf-8-sig")
    assert "identity mismatch" in log_text
    assert case["target"].read_bytes() == b"original dummy"
    assert case["package"].exists()
    assert not Path(case["payload"]["ready"]).exists()


@NATIVE_UPDATE
@pytest.mark.parametrize("commit_value", ["wrong-transaction", None])
def test_native_invalid_or_missing_commit_never_installs(native_update, commit_value):
    import json
    case = native_update
    helper = case["launch"]()
    case["ready"]()
    if commit_value is not None:
        path = Path(case["payload"]["commit"])
        staging = path.with_suffix(".tmp")
        staging.write_text(commit_value, encoding="ascii")
        staging.replace(path)
    case["finish_parent"]()
    assert helper.wait(timeout=8) == 6
    result = json.loads(case["result"].read_text(encoding="utf-8-sig"))
    assert result["state"] == "failed"
    assert case["target"].read_bytes() == b"original dummy"
    assert case["package"].exists()


@NATIVE_UPDATE
def test_native_late_aborted_helper_preserves_newer_result(native_update):
    case = native_update
    handoff = case["handoff"]
    newer = {"transaction": "newer", "state": "handoff-starting", "acknowledged": False}
    with handoff._ResultLock():
        handoff._write_json(case["home"] / handoff.CURRENT_NAME, {"transaction": "newer"})
        handoff._write_json(case["result"], newer)
    Path(case["payload"]["abort"]).write_text("aborted", encoding="ascii")
    helper = case["launch"]()
    assert helper.wait(timeout=8) == 6
    assert handoff.read_install_result() == newer
    assert case["target"].read_bytes() == b"original dummy"
    assert case["package"].exists()


@NATIVE_UPDATE
def test_native_helper_paused_before_publish_cannot_overwrite_new_attempt(native_update, tmp_path, monkeypatch):
    """Reproduce the stale-publish interleaving at a controlled point.

    The real helper pauses inside its publication critical section, after every
    ownership check and immediately before Move-Item. While it is paused, a
    competing thread records the GUI handoff failure and starts a new attempt.
    The lock must hold the retry until the stale move finishes, and the new
    transaction must remain the visible result.
    """
    import threading
    import time
    case = native_update
    handoff = case["handoff"]
    transaction_a = case["payload"]["transaction"]
    transaction_b = "txn-b-" + transaction_a[-8:]
    hook = tmp_path / "hook"
    hook.mkdir()
    monkeypatch.setenv("ADOFAI_UPDATE_RESULT_HOOK", str(hook))
    helper = case["launch"]()
    deadline = time.monotonic() + 10
    while not (hook / "entered").exists() and time.monotonic() < deadline:
        assert helper.poll() is None, (case["home"].parent / "install.log").read_text(encoding="utf-8-sig")
        time.sleep(0.02)
    assert (hook / "entered").exists(), "helper never reached the publication point"
    started, contended, done = threading.Event(), threading.Event(), threading.Event()

    def note_contention():
        contended.set()

    monkeypatch.setattr(handoff, "_lock_contention", note_contention, raising=False)

    def gui_failure_then_retry():
        started.set()
        handoff._abort_and_publish(transaction_a, Path(case["payload"]["abort"]), {
            "transaction": transaction_a, "state": "handoff-failed", "acknowledged": False,
        })
        handoff._begin_install_result(transaction_b, {
            "transaction": transaction_b, "state": "handoff-starting", "acknowledged": False,
        })
        done.set()

    thread = threading.Thread(target=gui_failure_then_retry)
    thread.start()
    assert started.wait(2)
    # Deterministic barrier: the competing writer must have actually hit the
    # helper-held lock (the callback fires only after a real sharing
    # violation), not merely been started and descheduled.
    assert contended.wait(5), "GUI failure never reached the helper-held result lock"
    assert not done.is_set(), "new attempt completed while the helper held the lock"
    (hook / "release").write_text("go", encoding="ascii")
    assert done.wait(10)
    thread.join(5)
    assert helper.wait(timeout=8) == 6
    assert handoff.read_install_result() == {
        "transaction": transaction_b, "state": "handoff-starting",
        "acknowledged": False, "revision": 1,
    }
    # A stale transaction can never publish after the new claim.
    assert not handoff.publish_install_result(transaction_a, {
        "transaction": transaction_a, "state": "complete",
    })
    assert case["target"].read_bytes() == b"original dummy"
    assert case["package"].exists()


@NATIVE_UPDATE
@pytest.mark.parametrize("outcome", ["complete", "failed"])
def test_native_terminal_result_survives_busy_result_lock(native_update, monkeypatch, outcome):
    """complete/Stop-Install results must not be lost to a busy result lock.

    The real helper's lock wait is shortened for the test; the lock is held
    while the helper finishes, so its only path is the durable fallback. The
    reader then adopts the terminal record and removes the fallback.
    """
    import json
    case = native_update
    handoff = case["handoff"]
    script = build_install_script().replace(
        "$lockDeadline = [DateTime]::UtcNow.AddSeconds(5)",
        "$lockDeadline = [DateTime]::UtcNow.AddSeconds(0.4)",
    )
    monkeypatch.setattr(self_update, "build_install_script", lambda: script)
    helper = case["launch"]()
    case["ready"]()
    lock = handoff._ResultLock()
    lock.__enter__()
    try:
        if outcome == "complete":
            case["commit"]()
            case["finish_parent"]()
            assert helper.wait(timeout=8) == 0
            expected_state, expected_target = "complete", b"new dummy"
            assert not case["package"].exists()
        else:
            path = Path(case["payload"]["commit"])
            staging = path.with_suffix(".tmp")
            staging.write_text("wrong-transaction", encoding="ascii")
            staging.replace(path)
            case["finish_parent"]()
            assert helper.wait(timeout=8) == 6
            expected_state, expected_target = "failed", b"original dummy"
            assert case["package"].exists()
        fallbacks = list(case["home"].glob(handoff.RESULT_NAME + ".helper-*.json"))
        assert len(fallbacks) == 1, (case["home"].parent / "install.log").read_text(encoding="utf-8-sig")
        fallback = json.loads(fallbacks[0].read_text(encoding="utf-8-sig"))
        assert fallback["transaction"] == case["payload"]["transaction"]
        assert fallback["state"] == expected_state
        # The canonical result still holds the earlier non-terminal record.
        stored = json.loads(case["result"].read_text(encoding="utf-8-sig"))
        assert stored["state"] == "waiting-for-exit"
    finally:
        lock.__exit__(None, None, None)
    effective = handoff.read_install_result()
    assert effective["state"] == expected_state
    assert effective["transaction"] == case["payload"]["transaction"]
    assert not list(case["home"].glob(handoff.RESULT_NAME + ".helper-*.json"))
    assert case["target"].read_bytes() == expected_target


@NATIVE_UPDATE
def test_native_successive_fallbacks_get_distinct_revisions(native_update, monkeypatch):
    """complete then restart-failed with the lock busy must both persist.

    Revisions must count unpromoted fallbacks: without that, both writes get
    rev3, the restart-failed file is overwritten or ignored as equal, and the
    user keeps seeing complete instead of restart-failed.
    """
    import json
    case = native_update
    handoff = case["handoff"]
    script = build_install_script().replace(
        "$lockDeadline = [DateTime]::UtcNow.AddSeconds(5)",
        "$lockDeadline = [DateTime]::UtcNow.AddSeconds(0.4)",
    ).replace(
        "if ($shouldReopen -and $handoff.restart -ne '') {",
        "if ($true) {",
    ).replace(
        "Start-Process -FilePath $handoff.restart; Write-Phase 'restart-requested'",
        "throw 'injected restart failure'",
    )
    monkeypatch.setattr(self_update, "build_install_script", lambda: script)
    helper = case["launch"]()
    case["ready"]()
    lock = handoff._ResultLock()
    lock.__enter__()
    try:
        case["commit"]()
        case["finish_parent"]()
        assert helper.wait(timeout=8) == 0
        fallbacks = [
            (path, json.loads(path.read_text(encoding="utf-8-sig")))
            for path in case["home"].glob(handoff.RESULT_NAME + ".helper-*.json")
        ]
        assert len(fallbacks) == 2, (case["home"].parent / "install.log").read_text(encoding="utf-8-sig")
        by_state = {record["state"]: (path, record) for path, record in fallbacks}
        assert set(by_state) == {"complete", "restart-failed"}
        assert by_state["complete"][1]["revision"] == 3
        assert by_state["restart-failed"][1]["revision"] == 4
        assert by_state["complete"][0] != by_state["restart-failed"][0]
        stored = json.loads(case["result"].read_text(encoding="utf-8-sig"))
        assert stored["state"] == "waiting-for-exit" and stored["revision"] == 2
    finally:
        lock.__exit__(None, None, None)
    effective = handoff.read_install_result()
    assert effective["state"] == "restart-failed" and effective["revision"] == 4
    assert case["target"].read_bytes() == b"new dummy"
    assert not by_state["restart-failed"][0].exists()
    assert by_state["complete"][0].exists()


@NATIVE_UPDATE
def test_native_revision_watermark_survives_promotion_window(native_update, monkeypatch, tmp_path):
    """Helper reads canonical rev2, reader promotes complete rev3 and deletes
    that fallback, then the helper scans. The in-process watermark must still
    produce restart-failed rev4 instead of an ignored rev3."""
    import json
    import time
    case = native_update
    handoff = case["handoff"]
    hook = tmp_path / "revision-hook"
    hook.mkdir()
    script = build_install_script().replace(
        "$lockDeadline = [DateTime]::UtcNow.AddSeconds(5)",
        "$lockDeadline = [DateTime]::UtcNow.AddSeconds(0.4)",
    ).replace(
        "if ($shouldReopen -and $handoff.restart -ne '') {",
        "if ($true) {",
    ).replace(
        "Start-Process -FilePath $handoff.restart; Write-Phase 'restart-requested'",
        "throw 'injected restart failure'",
    )
    monkeypatch.setattr(self_update, "build_install_script", lambda: script)
    monkeypatch.setenv("ADOFAI_UPDATE_REVISION_HOOK", str(hook))
    helper = case["launch"]()
    case["ready"]()
    lock = handoff._ResultLock()
    lock.__enter__()
    try:
        case["commit"]()
        case["finish_parent"]()
        deadline = time.monotonic() + 10
        while not (hook / "entered").exists() and time.monotonic() < deadline:
            assert helper.poll() is None, (case["home"].parent / "install.log").read_text(encoding="utf-8-sig")
            time.sleep(0.02)
        assert (hook / "entered").exists(), "helper never paused in the restart revision scan"
        complete = [
            path for path in case["home"].glob(handoff.RESULT_NAME + ".helper-*.json")
            if json.loads(path.read_text(encoding="utf-8-sig"))["state"] == "complete"
        ]
        assert len(complete) == 1
        candidate = json.loads(complete[0].read_text(encoding="utf-8-sig"))
        assert candidate["revision"] == 3
        # Reader promotion under the same lock, exactly while the helper is
        # paused after reading canonical rev2 and before scanning fallbacks.
        handoff._promote_fallback(case["home"], complete[0], candidate)
        assert not complete[0].exists()
        stored = json.loads(case["result"].read_text(encoding="utf-8-sig"))
        assert stored["state"] == "complete" and stored["revision"] == 3
        (hook / "release").write_text("go", encoding="ascii")
        assert helper.wait(timeout=10) == 0
        remaining = [
            (path, json.loads(path.read_text(encoding="utf-8-sig")))
            for path in case["home"].glob(handoff.RESULT_NAME + ".helper-*.json")
        ]
        assert len(remaining) == 1
        restart_path, restart = remaining[0]
        assert restart["state"] == "restart-failed"
        assert restart["revision"] == 4, "watermark lost after the fallback was promoted away"
    finally:
        lock.__exit__(None, None, None)
    effective = handoff.read_install_result()
    assert effective["state"] == "restart-failed" and effective["revision"] == 4
    assert not restart_path.exists()
    assert case["target"].read_bytes() == b"new dummy"


def test_result_publication_and_ack_only_for_current_transaction(handoff_home, tmp_path):
    handoff = handoff_home
    handoff._begin_install_result(
        "txn-a", {"transaction": "txn-a", "state": "handoff-starting"}
    )
    assert handoff.publish_install_result(
        "txn-a", {"transaction": "txn-a", "state": "complete"}
    )
    assert handoff.read_install_result()["state"] == "complete"
    handoff._begin_install_result(
        "txn-b", {"transaction": "txn-b", "state": "handoff-starting"}
    )
    assert not handoff.publish_install_result(
        "txn-a", {"transaction": "txn-a", "state": "failed"}
    )
    handoff.acknowledge_install_result("txn-a")
    current = handoff.read_install_result()
    assert current["transaction"] == "txn-b"
    assert not current.get("acknowledged")
    handoff.acknowledge_install_result("txn-b")
    assert handoff.read_install_result()["acknowledged"] is True


def test_abort_and_gui_failure_are_published_together_when_lock_available(handoff_home, tmp_path):
    handoff = handoff_home
    handoff._begin_install_result(
        "txn-a", {"transaction": "txn-a", "state": "handoff-starting"}
    )
    abort = tmp_path / "abort"
    handoff._abort_and_publish(
        "txn-a", abort,
        {"transaction": "txn-a", "state": "handoff-failed", "acknowledged": False},
    )
    assert abort.is_file()
    durable = handoff._read_json(handoff.base_dir() / handoff.ABORT_NAME)
    assert durable["transaction"] == "txn-a" and durable["state"] == "handoff-failed"
    assert handoff.read_install_result()["state"] == "handoff-failed"


def test_abort_survives_unavailable_result_lock(handoff_home, tmp_path):
    """Cancellation must not depend on the helper's publication lock.

    While another writer holds the lock, the abort marker and durable failure
    record are still written; the authoritative result is deferred, then
    reconciled on the next read instead of the handoff looking unconfirmed.
    """
    handoff = handoff_home
    home = handoff.base_dir()
    handoff._begin_install_result(
        "txn-a", {"transaction": "txn-a", "state": "handoff-starting"}
    )
    abort = tmp_path / "abort"
    with handoff._ResultLock():
        handoff._abort_and_publish(
            "txn-a", abort,
            {"transaction": "txn-a", "state": "handoff-failed",
             "message": "cancelled by test", "acknowledged": False},
            lock_timeout=0.05,
        )
        assert abort.is_file(), "the helper's tombstone must not wait for the lock"
        durable = handoff._read_json(home / handoff.ABORT_NAME)
        assert durable["transaction"] == "txn-a"
        assert durable["state"] == "handoff-failed"
        assert durable["message"] == "cancelled by test"
        # The locked publication was deferred, not silently reported as done.
        stored = handoff._read_json(home / handoff.RESULT_NAME)
        assert stored["state"] == "handoff-starting"
    effective = handoff.read_install_result()
    assert effective["transaction"] == "txn-a"
    assert effective["state"] == "handoff-failed"
    assert handoff._read_json(home / handoff.RESULT_NAME)["state"] == "handoff-failed"
    # Even with the pointer still naming this transaction, a late publisher is
    # rejected once the durable abort exists.
    assert not handoff.publish_install_result(
        "txn-a", {"transaction": "txn-a", "state": "complete"}
    )
    assert handoff.read_install_result()["state"] == "handoff-failed"


def test_read_promotes_terminal_helper_fallback(handoff_home):
    """A helper lock-timeout terminal record is adopted only for the pointer."""
    import json
    handoff = handoff_home
    home = handoff.base_dir()
    handoff._begin_install_result(
        "txn-a", {"transaction": "txn-a", "state": "waiting-for-exit", "revision": 1}
    )
    fallback = home / (handoff.RESULT_NAME + ".helper-4242.json")
    fallback.write_text(json.dumps({
        "transaction": "txn-a", "state": "complete", "revision": 2,
        "acknowledged": False, "phase": "complete",
    }), encoding="utf-8")
    stale = home / (handoff.RESULT_NAME + ".helper-9999.json")
    stale.write_text(json.dumps({
        "transaction": "old-attempt", "state": "failed", "revision": 9,
    }), encoding="utf-8")
    record = handoff.read_install_result()
    assert record["transaction"] == "txn-a"
    assert record["state"] == "complete" and record["revision"] == 2
    assert not fallback.exists(), "promoted fallback is folded into the result"
    assert stale.exists(), "a fallback for another transaction is never adopted"
    stored = handoff._read_json(home / handoff.RESULT_NAME)
    assert stored["state"] == "complete" and stored["revision"] == 2
    # A later terminal fallback with a higher revision supersedes an already
    # stored terminal record (complete -> restart-failed after gate release).
    later = home / (handoff.RESULT_NAME + ".helper-5252.json")
    later.write_text(json.dumps({
        "transaction": "txn-a", "state": "restart-failed", "revision": 3,
    }), encoding="utf-8")
    record = handoff.read_install_result()
    assert record["state"] == "restart-failed" and record["revision"] == 3
    assert not later.exists()
    # A stale lower-revision fallback can never roll the visible outcome back.
    stale_lower = home / (handoff.RESULT_NAME + ".helper-6363.json")
    stale_lower.write_text(json.dumps({
        "transaction": "txn-a", "state": "failed", "revision": 1,
    }), encoding="utf-8")
    record = handoff.read_install_result()
    assert record["state"] == "restart-failed" and record["revision"] == 3
    assert stale_lower.exists()


def test_reader_promotion_keeps_newer_fallback_written_mid_promotion(handoff_home, monkeypatch):
    """Reproduce the reader-reads-old / helper-writes-new promotion race.

    The reader selects complete/rev2, pauses, and restart-failed/rev3 lands on
    the same path. Promotion must write only what it read and must not unlink
    the newer record; the next read then promotes restart-failed.
    """
    import json
    import threading
    handoff = handoff_home
    home = handoff.base_dir()
    handoff._begin_install_result(
        "txn-a", {"transaction": "txn-a", "state": "waiting-for-exit"}
    )
    fallback = home / (handoff.RESULT_NAME + ".helper-4242-old.json")
    fallback.write_text(json.dumps({
        "transaction": "txn-a", "state": "complete", "revision": 2,
    }), encoding="utf-8")
    entered, release = threading.Event(), threading.Event()

    def gate():
        entered.set()
        assert release.wait(10)

    monkeypatch.setattr(handoff, "_promotion_gate", gate, raising=False)
    records = []

    def reader():
        records.append(handoff.read_install_result())

    thread = threading.Thread(target=reader)
    thread.start()
    try:
        assert entered.wait(5), "reader never reached promotion"
        staging = fallback.with_suffix(".tmp")
        staging.write_text(json.dumps({
            "transaction": "txn-a", "state": "restart-failed", "revision": 3,
        }), encoding="utf-8")
        staging.replace(fallback)
    finally:
        release.set()
    thread.join(10)
    assert records and records[0]["state"] == "complete" and records[0]["revision"] == 2
    assert fallback.exists(), "promotion deleted a record it had not read"
    final = handoff.read_install_result()
    assert final["state"] == "restart-failed" and final["revision"] == 3
    assert not fallback.exists()


def test_ack_only_accepts_the_displayed_revision(handoff_home):
    """Closing the old dialog must not acknowledge a newer same-transaction result."""
    handoff = handoff_home
    handoff._begin_install_result(
        "txn-a", {"transaction": "txn-a", "state": "handoff-starting"}
    )
    assert handoff.publish_install_result(
        "txn-a", {"transaction": "txn-a", "state": "complete"}
    )
    shown = handoff.read_install_result()
    assert shown["state"] == "complete" and shown["revision"] == 2
    # Same transaction, newer outcome while the result dialog is still open.
    assert handoff.publish_install_result(
        "txn-a", {"transaction": "txn-a", "state": "restart-failed"}
    )
    assert handoff.acknowledge_install_result("txn-a") is False
    current = handoff.read_install_result()
    assert current["state"] == "restart-failed"
    assert current["acknowledged"] is False
    # An explicit snapshot of the older revision is refused too.
    assert handoff.acknowledge_install_result(
        "txn-a", revision=shown["revision"], state="complete"
    ) is False
    assert handoff.acknowledge_install_result("txn-a") is True
    assert handoff.read_install_result()["acknowledged"] is True


@NATIVE_UPDATE
def test_native_parent_wait_is_bounded(native_update):
    import json
    case = native_update
    helper = case["launch"]()
    case["ready"]()
    case["commit"]()
    assert helper.wait(timeout=8) == 2
    result = json.loads(case["result"].read_text(encoding="utf-8-sig"))
    assert "parent process still running" in result["message"]
    assert case["target"].read_bytes() == b"original dummy"
    assert case["package"].exists()


@NATIVE_UPDATE
def test_native_waits_for_verified_bootloader(native_update):
    case = native_update
    boot = case["child"]()
    case["payload"]["bootloader"] = case["handoff"]._process_identity(boot.pid)
    helper = case["launch"]()
    case["ready"]()
    case["commit"]()
    case["finish_parent"]()
    assert helper.wait(timeout=8) == 2
    assert case["target"].read_bytes() == b"original dummy"
    assert case["package"].exists()


@NATIVE_UPDATE
@pytest.mark.parametrize("rollback_fails", [False, True])
def test_native_post_replace_failure_records_rollback(native_update, monkeypatch, rollback_fails):
    import json
    case = native_update
    script = build_install_script().replace("$actual = Get-Sha256Hex $TargetPath", "$actual = 'injected mismatch'")
    if rollback_fails:
        script = script.replace("Copy-Item -LiteralPath $backupPath -Destination $stagePath -Force",
                                "throw 'injected rollback failure'")
    monkeypatch.setattr(self_update, "build_install_script", lambda: script)
    helper = case["launch"]()
    case["ready"]()
    case["commit"]()
    case["finish_parent"]()
    assert helper.wait(timeout=8) == 1
    result = json.loads(case["result"].read_text(encoding="utf-8-sig"))
    assert result["state"] == "failed"
    assert result["rollback"] == ("failed" if rollback_fails else "complete")
    assert case["target"].read_bytes() == (b"new dummy" if rollback_fails else b"original dummy")
    assert case["package"].exists()


@NATIVE_UPDATE
def test_native_locked_target_is_untouched(native_update):
    import ctypes
    from ctypes import wintypes
    import json
    case = native_update
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                               ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    api.CreateFileW.restype = wintypes.HANDLE
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = api.CreateFileW(str(case["target"]), 0x80000000, 0, None, 3, 0, None)
    assert handle != ctypes.c_void_p(-1).value
    try:
        helper = case["launch"]()
        case["ready"]()
        case["commit"]()
        case["finish_parent"]()
        assert helper.wait(timeout=8) == 3
    finally:
        api.CloseHandle(handle)
    result = json.loads(case["result"].read_text(encoding="utf-8-sig"))
    assert result["phase"] == "waiting-for-target-unlock"
    assert case["target"].read_bytes() == b"original dummy"
    assert case["package"].exists()


@pytest.mark.parametrize("cancelled", [False, True])
def test_window_handoff_pumps_events_and_preserves_cancelled_package(tmp_path, monkeypatch, cancelled):
    from PySide6.QtWidgets import QApplication, QProgressDialog
    from adofai_publisher.config import Settings
    import adofai_publisher.ui.main_window as ui
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path / "profile"))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    app = QApplication.instance() or QApplication([])
    settings = Settings(tmp_path / "profile" / "settings.json")
    settings.set("auto_check_updates", False)
    window = ui.MainWindow(settings)
    package = tmp_path / "dummy.exe"
    package.write_bytes(b"synthetic package")
    pending = {"path": str(package), "sha256": sha256_file(package)}
    window._pending_update = pending
    monkeypatch.setattr(ui, "install_target", lambda: tmp_path / "target.exe")
    monkeypatch.setattr(window, "_verify_update_package", lambda _: True)
    observations = []
    def launch(target, package, digest, keep_waiting):
        observations.append(keep_waiting())
        dialogs = [widget for widget in app.topLevelWidgets()
                   if isinstance(widget, QProgressDialog) and widget.windowTitle() == "准备安装更新"]
        assert len(dialogs) == 1 and dialogs[0].isVisible()
        if cancelled:
            dialogs[0].cancel()
            assert not keep_waiting()
            raise SelfUpdateCancelled("cancelled by synthetic user action")
        return tmp_path / "helper.ps1"
    monkeypatch.setattr(ui, "launch_install_helper", launch)
    assert window._launch_pending_update_install() is not cancelled
    assert observations == [True]
    assert window._pending_update == pending
    assert package.is_file()
    assert not window._closing
    if cancelled:
        assert "已取消安装交接" in window.settings_page.update_status.text()


# -- Worker -----------------------------------------------------------------


def test_update_download_worker_emits_finished(tmp_path, monkeypatch):
    payload = {
        "path": str(tmp_path / "new.exe"),
        "sha256": "e" * 64,
        "checksum_verified": True,
    }
    monkeypatch.setattr(
        "adofai_publisher.workers.download_release_update",
        lambda *args, **kwargs: payload,
    )
    worker = UpdateDownloadWorker(
        {"name": "a.exe", "url": "https://example.com/a.exe"}, None
    )
    finished: list[dict] = []
    failed: list[str] = []
    worker.finished.connect(finished.append)
    worker.failed.connect(failed.append)

    worker.run()

    assert finished == [payload]
    assert failed == []


def test_update_download_worker_emits_progress_via_callback(tmp_path, monkeypatch):
    def fake_download(_exe, _checksum, *, progress=None, **kwargs):
        if progress is not None:
            progress(10, 20)
        return {"path": "x", "sha256": "e" * 64, "checksum_verified": True}

    monkeypatch.setattr(
        "adofai_publisher.workers.download_release_update", fake_download
    )
    worker = UpdateDownloadWorker({"name": "a.exe", "url": "u"}, None)
    seen: list[tuple[int, int]] = []
    worker.progress.connect(lambda done, total: seen.append((done, total)))

    worker.run()

    assert seen == [(10, 20)]


def test_update_download_worker_cancelled(monkeypatch):
    def fake_download(_exe, _checksum, *, cancel_event=None, **kwargs):
        raise SelfUpdateCancelled("下载已取消")

    monkeypatch.setattr(
        "adofai_publisher.workers.download_release_update", fake_download
    )
    worker = UpdateDownloadWorker({"name": "a.exe", "url": "u"}, None)
    messages: list[str] = []
    worker.cancelled.connect(messages.append)
    worker.cancel()

    worker.run()

    assert messages == ["下载已取消"]
    assert worker._cancel_event.is_set()


def test_update_download_worker_failed(monkeypatch):
    def fake_download(*args, **kwargs):
        raise SelfUpdateError("SHA256 校验失败")

    monkeypatch.setattr(
        "adofai_publisher.workers.download_release_update", fake_download
    )
    worker = UpdateDownloadWorker({"name": "a.exe", "url": "u"}, None)
    messages: list[str] = []
    worker.failed.connect(messages.append)

    worker.run()

    assert messages == ["SHA256 校验失败"]
