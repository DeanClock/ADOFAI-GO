"""UMM 更新完整性：只用合成 ZIP、假 HTTP 响应和临时目录，不下载真实 DLL。"""

from __future__ import annotations

import io
import json
import os
import struct
import zipfile
from pathlib import Path

import pytest

import adofai_publisher.umm as umm

SOURCES = ("official", "thunderstore", "local-official", "local-thunderstore")
MANAGER = b"new-manager RelativeModsDirectory"
PROXY = b"new-proxy"


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")

    def no_network(*args, **kwargs):
        raise AssertionError("test must not access the network")

    monkeypatch.setattr(umm, "_http_get", no_network)


def _archive(source: str, *, corrupt=False, empty=False, missing=False) -> bytes:
    thunderstore = "thunderstore" in source
    manager_name = "UMM/Core/UnityModManager.dll" if thunderstore else "UnityModManager.dll"
    proxy_name = "winhttp.dll" if thunderstore else "winhttp_x64.dll"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr(proxy_name, PROXY)
        if not missing:
            zf.writestr(manager_name, b"" if empty else MANAGER)
        zf.writestr("UMM/Core/dnlib.dll" if thunderstore else "dnlib.dll", b"new-dnlib")
    data = bytearray(buffer.getvalue())
    if corrupt:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            info = zf.getinfo(manager_name)
        # 只改变正文，保留本地头、中央目录与 CRC；确保是真的 CRC 失败。
        name_len, extra_len = struct.unpack_from("<HH", data, info.header_offset + 26)
        data[info.header_offset + 30 + name_len + extra_len] ^= 1
    return bytes(data)


class _Response:
    def __init__(self, data: bytes):
        self.data = data
        self.headers = {"content-length": str(len(data))}

    def raise_for_status(self):
        pass

    def json(self):
        return json.loads(self.data)

    def iter_content(self, chunk_size):
        yield self.data


def _snapshot(path: Path) -> dict[str, bytes]:
    return {
        str(file.relative_to(path)): file.read_bytes()
        for file in path.rglob("*") if file.is_file()
    } if path.exists() else {}


def _prepare(monkeypatch, source: str, data: bytes, existing: bool):
    target = umm.installer_dir()
    if existing:
        target.mkdir(parents=True)
        (target / "UnityModManager.dll").write_bytes(b"old-manager")
        (target / "winhttp_x64.dll").write_bytes(b"old-proxy")
        (target / "dnlib.dll").write_bytes(b"old-dnlib")
        (target / "ADOFAI" / "ExampleMod").mkdir(parents=True)
        (target / "ADOFAI" / "ExampleMod" / "mod.zip").write_bytes(b"keep-mod-package")
    if source.startswith("local"):
        target.mkdir(parents=True, exist_ok=True)
        (target / "umm_update.zip").write_bytes(data)
    else:
        def fake_get(url, **kwargs):
            if url == umm.THUNDERSTORE_UMM_PACKAGE_URL:
                return _Response(json.dumps({"latest": {
                    "version_number": "1.2.3", "download_url": "https://example.invalid/package.zip"
                }}).encode())
            if "Repository_beta_13" in url:
                return _Response(json.dumps({"Releases": [{
                    "Id": "UnityModManager", "Version": "0.33.3",
                    "DownloadUrl": "https://example.invalid/package.zip"
                }]}).encode())
            assert "example.invalid/package.zip" in url
            return _Response(data)
        monkeypatch.setattr(umm, "_http_get", fake_get)
    return target, _snapshot(target)


def _run(source: str, *, cancel=None):
    if source.startswith("local"):
        if cancel is None:
            return umm.install_local_update()
        return umm.install_local_update(cancel=cancel)
    if source == "official":
        return umm.fetch_umm_update(cancel=cancel)[1]
    return umm.fetch_umm_thunderstore(cancel=cancel)[1]


def _assert_unchanged(target, before, existing):
    assert _snapshot(target) == before
    assert umm.umm_installer_ready(target) is existing
    assert list(target.parent.glob(f".{target.name}.staging-*")) == []
    assert list(target.parent.glob(f".{target.name}.backup-*")) == []
    assert list((target.parent / "cache" / "umm").glob("*.zip")) == []


@pytest.mark.parametrize("source", SOURCES)
@pytest.mark.parametrize("existing", [False, True])
def test_crc_failure_keeps_old_installer_or_first_install_unready(monkeypatch, source, existing):
    data = _archive(source, corrupt=True)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert zf.testzip() is not None  # 复现样本的 CRC 确实坏了，且 ZIP 目录可读。
    target, before = _prepare(monkeypatch, source, data, existing)
    with pytest.raises(umm.UmmError, match="CRC"):
        _run(source)
    _assert_unchanged(target, before, existing)


@pytest.mark.parametrize("source", SOURCES)
@pytest.mark.parametrize("existing", [False, True])
def test_cancel_during_staged_write_discards_partial_files(monkeypatch, source, existing):
    target, before = _prepare(monkeypatch, source, _archive(source), existing)
    cancelled = False
    copy = umm._copy_umm_zip_member

    def cancel_after_partial_write(src, out, cancel):
        nonlocal cancelled
        out.write(b"partial")
        cancelled = True
        copy(src, out, cancel)

    monkeypatch.setattr(umm, "_copy_umm_zip_member", cancel_after_partial_write)
    with pytest.raises(umm.UmmCancelled):
        _run(source, cancel=lambda: cancelled)
    _assert_unchanged(target, before, existing)


@pytest.mark.parametrize("source", SOURCES)
def test_cancel_after_validation_and_extraction_prevents_commit(monkeypatch, source):
    target, before = _prepare(monkeypatch, source, _archive(source), True)
    original = umm._write_thunderstore_files if "thunderstore" in source else umm._extract_zip_safe
    cancelled = False

    def cancel_after_extraction(*args, **kwargs):
        nonlocal cancelled
        original(*args, **kwargs)
        cancelled = True

    name = "_write_thunderstore_files" if "thunderstore" in source else "_extract_zip_safe"
    monkeypatch.setattr(umm, name, cancel_after_extraction)
    with pytest.raises(umm.UmmCancelled):
        _run(source, cancel=lambda: cancelled)
    _assert_unchanged(target, before, True)


@pytest.mark.parametrize("source", SOURCES)
@pytest.mark.parametrize("existing", [False, True])
def test_write_failure_discards_partial_staging(monkeypatch, source, existing):
    target, before = _prepare(monkeypatch, source, _archive(source), existing)

    def fail_write(src, out, cancel):
        out.write(b"partial")
        raise OSError("injected write failure")

    monkeypatch.setattr(umm, "_copy_umm_zip_member", fail_write)
    with pytest.raises(umm.UmmError, match="injected write failure"):
        _run(source)
    _assert_unchanged(target, before, existing)


@pytest.mark.parametrize("source", SOURCES)
@pytest.mark.parametrize("existing", [False, True])
def test_commit_failure_rolls_back_or_leaves_first_install_unready(monkeypatch, source, existing):
    target, before = _prepare(monkeypatch, source, _archive(source), existing)
    replace = os.replace
    calls = []

    def fail_commit(src, dst):
        calls.append((Path(src), Path(dst)))
        if ".staging-" in Path(src).name:
            raise PermissionError("injected commit failure")
        return replace(src, dst)

    monkeypatch.setattr(umm.os, "replace", fail_commit)
    with pytest.raises(umm.UmmError, match="injected commit failure"):
        _run(source)
    assert any(".staging-" in src.name for src, _ in calls)
    if before:
        assert any(".backup-" in src.name and dst == target for src, dst in calls)
    _assert_unchanged(target, before, existing)


@pytest.mark.parametrize("source", SOURCES)
def test_failure_to_move_live_directory_keeps_it_untouched(monkeypatch, source):
    target, before = _prepare(monkeypatch, source, _archive(source), True)
    replace = os.replace

    def fail_backup(src, dst):
        if Path(src) == target:
            raise PermissionError("injected directory in use")
        return replace(src, dst)

    monkeypatch.setattr(umm.os, "replace", fail_backup)
    with pytest.raises(umm.UmmError, match="injected directory in use"):
        _run(source)
    _assert_unchanged(target, before, True)


@pytest.mark.parametrize("source", SOURCES)
def test_failed_rollback_retains_complete_backup_and_reports_its_path(monkeypatch, source):
    target, before = _prepare(monkeypatch, source, _archive(source), True)
    replace = os.replace

    def fail_commit_and_rollback(src, dst):
        if Path(dst) == target:
            raise PermissionError("injected commit/restore failure")
        return replace(src, dst)

    monkeypatch.setattr(umm.os, "replace", fail_commit_and_rollback)
    with pytest.raises(umm.UmmError) as error:
        _run(source)
    backups = list(target.parent.glob(f".{target.name}.backup-*"))
    assert len(backups) == 1
    assert str(backups[0]) in str(error.value)
    assert _snapshot(backups[0]) == before
    assert not umm.umm_installer_ready(target)
    assert list(target.parent.glob(f".{target.name}.staging-*")) == []


@pytest.mark.parametrize("source", SOURCES)
@pytest.mark.parametrize("invalid", ["empty", "missing"])
def test_new_package_cannot_borrow_required_files_from_old_installer(monkeypatch, source, invalid):
    data = _archive(source, empty=invalid == "empty", missing=invalid == "missing")
    target, before = _prepare(monkeypatch, source, data, True)
    with pytest.raises(umm.UmmError):
        _run(source)
    _assert_unchanged(target, before, True)


@pytest.mark.parametrize("source", SOURCES)
def test_success_publishes_new_files_without_old_runtime_and_preserves_mods(monkeypatch, source):
    target, before = _prepare(monkeypatch, source, _archive(source), True)
    (target / "UnityModManager.exe").write_bytes(b"old-official-exe")
    (target / "UnityModManagerConfig.xml").write_bytes(b"old-official-config")
    (target / "Ionic.Zip.dll").write_bytes(b"old-runtime")
    (target / "notes.txt").write_bytes(b"keep-user-notes")
    (target / "lib").mkdir()
    (target / "lib" / "UnityModManager.dll").write_bytes(b"old-lib-runtime")
    assert _run(source) == target
    assert umm.umm_installer_ready(target)
    assert (target / "UnityModManager.dll").read_bytes() == MANAGER
    assert (target / "winhttp_x64.dll").read_bytes() == PROXY
    assert (target / "dnlib.dll").read_bytes() == b"new-dnlib"
    assert not (target / "Ionic.Zip.dll").exists()
    assert not (target / "UnityModManager.exe").exists()
    assert not (target / "UnityModManagerConfig.xml").exists()
    assert not (target / "lib").exists()
    assert (target / "notes.txt").read_bytes() == b"keep-user-notes"
    assert (target / "ADOFAI" / "ExampleMod" / "mod.zip").read_bytes() == b"keep-mod-package"
    if source.startswith("local"):
        assert (target / "umm_update.zip").read_bytes() == before["umm_update.zip"]
    assert list(target.parent.glob(f".{target.name}.*-*")) == []


@pytest.mark.parametrize("arch", ["x86", "x64"])
@pytest.mark.parametrize("layout", ["", "lib"])
@pytest.mark.parametrize("runtime", [b"official-manager", b"fork RelativeModsDirectory"])
def test_ready_keeps_both_runtime_and_architecture_layouts(tmp_path, arch, layout, runtime):
    source = tmp_path / "installer"
    directory = source / layout
    directory.mkdir(parents=True)
    (directory / "UnityModManager.dll").write_bytes(runtime)
    (directory / f"winhttp_{arch}.dll").write_bytes(b"proxy")
    assert umm.umm_installer_ready(source)


@pytest.mark.parametrize("bad_name", ["UnityModManager.dll", "winhttp_x64.dll"])
@pytest.mark.parametrize("kind", ["empty", "directory", "unreadable"])
def test_ready_rejects_bad_required_files(tmp_path, monkeypatch, bad_name, kind):
    source = tmp_path / "installer"
    source.mkdir()
    for name in ("UnityModManager.dll", "winhttp_x64.dll"):
        (source / name).write_bytes(b"content")
    bad_file = source / bad_name
    if kind == "empty":
        bad_file.write_bytes(b"")
    elif kind == "directory":
        bad_file.unlink()
        bad_file.mkdir()
    else:
        open_path = Path.open

        def deny_read(self, *args, **kwargs):
            if self == bad_file:
                raise PermissionError("injected read failure")
            return open_path(self, *args, **kwargs)
        monkeypatch.setattr(Path, "open", deny_read)
    assert not umm.umm_installer_ready(source)


def test_root_mod_and_single_dependencies_directory_are_not_flattened(tmp_path):
    archive = tmp_path / "mod.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("Info.json", '{"Id":"RootMod"}')
        zf.writestr("mod.dll", b"root-dll")
        zf.writestr("deps/Info.json", '{"Id":"Dependency"}')
        zf.writestr("deps/mod.dll", b"dependency-dll")
    target = tmp_path / "target"
    umm._extract_zip_safe(archive, target)
    assert (target / "Info.json").read_text() == '{"Id":"RootMod"}'
    assert (target / "mod.dll").read_bytes() == b"root-dll"
    assert (target / "deps" / "Info.json").read_text() == '{"Id":"Dependency"}'
    assert (target / "deps" / "mod.dll").read_bytes() == b"dependency-dll"


def test_true_wrapper_with_nested_name_conflict_is_not_partially_flattened(tmp_path):
    wrapper = tmp_path / "target" / "Wrapper"
    (wrapper / "Wrapper").mkdir(parents=True)
    (wrapper / "Info.json").write_text('{"Id":"Wrapper"}')
    (wrapper / "Wrapper" / "dependency.dll").write_bytes(b"dependency")
    before = _snapshot(wrapper.parent)
    umm._flatten_single_top_dir(wrapper.parent)
    assert _snapshot(wrapper.parent) == before
