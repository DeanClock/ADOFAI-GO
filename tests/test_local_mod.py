"""本地模组后端使用临时合成游戏与仓内 Bridge DLL 的隔离副本，绝不执行。"""
from __future__ import annotations

import json
import os
import stat
import struct
import zipfile
from pathlib import Path

import pytest

from adofai_publisher import archive_extract as safe, local_mod, umm
from adofai_publisher.config import Settings
from adofai_publisher.umm import UmmError

BRIDGE_DLL = Path(__file__).resolve().parents[1] / "bridge_mod/bin/ADOFAIGOBridge.dll"


@pytest.fixture
def environment(tmp_path, monkeypatch):
    monkeypatch.setenv("ADOFAI_TUF_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ADOFAI_NO_AUTOLOGIN", "1")
    game = tmp_path / "game"
    game.mkdir()
    (game / umm.GAME_EXE).write_bytes(b"synthetic-game-not-executable")
    settings = Settings(tmp_path / "settings.json")
    settings.set("umm_game_dir", str(game))
    monkeypatch.setattr(umm, "default_game_dir", lambda: pytest.fail("must not autodiscover real games"))
    return game, settings


def _info(**changes):
    value = dict(Id="SyntheticMod", DisplayName="合成模组", Author="合成作者", Version="1.2.0",
                 AssemblyName="Main.dll", EntryMethod="Synthetic.Main.Load")
    value.update(changes)
    return value


def _files(info=None, prefix=""):
    return {prefix + "Info.json": json.dumps(info or _info(), ensure_ascii=False).encode(),
            prefix + "Main.dll": BRIDGE_DLL.read_bytes(),
            prefix + "assets/readme.txt": b"synthetic asset"}


def _zip(tmp_path, files=None):
    path = tmp_path / "mod.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in (files if files is not None else _files()).items():
            archive.writestr(name, content)
    return path


def _folder(tmp_path, files=None):
    root = tmp_path / "source"
    root.mkdir()
    for name, content in (files if files is not None else _files()).items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    return root


def _assert_clean(game):
    assert not (game / "Mods" / "SyntheticMod").exists()
    assert not list(game.glob(".adofai-local-mod-*"))


@pytest.mark.parametrize("kind", ["zip", "folder"])
@pytest.mark.parametrize("prefix", ["", "release/", "outer/release/"])
def test_install_layouts(environment, tmp_path, kind, prefix):
    game, settings = environment
    files = _files(prefix=prefix)
    if prefix:
        files["README.txt"] = b"wrapper metadata"
    source = (_zip if kind == "zip" else _folder)(tmp_path, files)
    result = local_mod.install_local_mod(settings, source)
    target = game / "Mods" / "SyntheticMod"
    assert result["id"] == "SyntheticMod"
    assert result["display_name"] == "合成模组"
    assert result["installed"] and result["enabled"]
    assert result["has_archive"] == (kind == "zip")
    assert result["source"] == str(target)
    assert result["archives"] == []
    assert result["warnings"]
    assert (target / "Info.json").is_file()
    assert (target / "Main.dll").read_bytes() == BRIDGE_DLL.read_bytes()
    assert (target / "assets/readme.txt").read_bytes() == b"synthetic asset"
    assert not (target / "README.txt").exists()
    assert not list(game.glob(".adofai-local-mod-*"))
    assert source.exists()


def test_return_shape_matches_umm(environment, tmp_path):
    _, settings = environment
    result = local_mod.install_local_mod(settings, _zip(tmp_path))
    assert set(result) == {"id", "display_name", "author", "version", "source", "installed",
                           "enabled", "has_archive", "archives", "description", "warnings"}


@pytest.mark.parametrize("field,value", [
    ("Id", "../outside"), ("Id", "CON"), ("Id", "NUL.dll"), ("Id", " trailing "),
    ("Id", "__hidden"), ("Id", ".hidden"), ("Id", "evil:ads"), ("Id", "x."),
    ("Id", "a/b"), ("Id", "x\\b"), ("Id", "x\x00y"), ("Id", "x\x85y"),
    ("Id", "Synthetic.DISABLED"), ("Version", ""), ("Version", 123), ("Version", "1\x00"),
    ("EntryMethod", "Load"), ("EntryMethod", "Bad Entry.Load"), ("EntryMethod", []),
    ("AssemblyName", "../Main.dll"), ("AssemblyName", "sub/Main.dll"), ("AssemblyName", "app.exe"),
    ("Requirements", "Dep"), ("Requirements", [42]), ("DisplayName", {}),
])
def test_invalid_manifest(environment, tmp_path, field, value):
    game, settings = environment
    info = _info()
    info[field] = value
    with pytest.raises(UmmError):
        local_mod.install_local_mod(settings, _zip(tmp_path, _files(info)))
    _assert_clean(game)


@pytest.mark.parametrize("missing", ["Id", "Version", "EntryMethod"])
def test_required_fields(environment, tmp_path, missing):
    game, settings = environment
    info = _info()
    del info[missing]
    with pytest.raises(UmmError):
        local_mod.install_local_mod(settings, _folder(tmp_path, _files(info)))
    _assert_clean(game)


@pytest.mark.parametrize("raw", [b"[]", b"null", b"{", b"\xff", b'{"Id":"a","Id":"b"}',
                                 b'{"Id":NaN}', b"[" * 2000])
def test_malformed_manifest(environment, tmp_path, raw):
    game, settings = environment
    files = _files()
    files["Info.json"] = raw
    with pytest.raises(UmmError):
        local_mod.install_local_mod(settings, _zip(tmp_path, files))
    _assert_clean(game)


@pytest.mark.parametrize("kind", ["zip", "folder"])
@pytest.mark.parametrize("mode", ["missing-info", "multiple-info", "missing-dll", "empty-dll", "oversize-info"])
def test_incomplete_or_ambiguous(environment, tmp_path, kind, mode, monkeypatch):
    game, settings = environment
    files = _files()
    if mode == "missing-info":
        del files["Info.json"]
    elif mode == "multiple-info":
        files["other/Info.json"] = files["Info.json"]
    elif mode == "missing-dll":
        del files["Main.dll"]
    elif mode == "empty-dll":
        files["Main.dll"] = b""
    else:
        monkeypatch.setattr(local_mod, "MAX_INFO_BYTES", 16)
    source = (_zip if kind == "zip" else _folder)(tmp_path, files)
    with pytest.raises(UmmError):
        local_mod.install_local_mod(settings, source)
    _assert_clean(game)


def test_bom_case_and_default_assembly(environment, tmp_path):
    game, settings = environment
    info = _info()
    del info["AssemblyName"]
    files = {"INFO.JSON": b"\xef\xbb\xbf" + json.dumps(info).encode(), "syntheticmod.DLL": BRIDGE_DLL.read_bytes()}
    result = local_mod.install_local_mod(settings, _zip(tmp_path, files))
    assert result["installed"]
    assert (game / "Mods/SyntheticMod/Info.json").exists()


@pytest.mark.parametrize("name", ["../escape", "/absolute", "C:/evil", "\\\\server\\share",
                                  "x/../evil", "x//evil", "x./evil", "CON.txt", "ads:stream",
                                      "aux.dll", "x/" + "d/" * 49 + "file"])
def test_unsafe_zip_member(environment, tmp_path, name):
    game, settings = environment
    files = _files()
    files[name] = b"bad"
    with pytest.raises(UmmError):
        local_mod.install_local_mod(settings, _zip(tmp_path, files))
    _assert_clean(game)
    assert not (tmp_path / "escape").exists()


@pytest.mark.parametrize("names", [["Main.dll", "MAIN.DLL"], ["assets", "assets/readme.txt"],
                                  ["Assets/a.txt", "assets/b.txt"]])
def test_zip_name_collisions(environment, tmp_path, names):
    game, settings = environment
    files = _files()
    for name in names:
        files[name] = b"collision"
    with pytest.raises(UmmError):
        local_mod.install_local_mod(settings, _zip(tmp_path, files))
    _assert_clean(game)


@pytest.mark.parametrize("mode", [stat.S_IFLNK, stat.S_IFIFO, stat.S_IFSOCK])
def test_zip_special_files(environment, tmp_path, mode):
    game, settings = environment
    source = _zip(tmp_path)
    entry = zipfile.ZipInfo("link")
    entry.create_system = 3
    entry.external_attr = (mode | 0o777) << 16
    with zipfile.ZipFile(source, "a") as archive:
        archive.writestr(entry, "../outside")
    with pytest.raises(UmmError):
        local_mod.install_local_mod(settings, source)
    _assert_clean(game)


@pytest.mark.parametrize("mode", ["crc", "local-name", "truncated", "encrypted", "unknown-compression"])
def test_damaged_zip(environment, tmp_path, mode):
    game, settings = environment
    source = _zip(tmp_path)
    data = bytearray(source.read_bytes())
    if mode == "truncated":
        data = data[:-30]
    elif mode == "crc":
        with zipfile.ZipFile(source) as archive:
            member = archive.getinfo("Main.dll")
            offset = member.header_offset
            nlen, xlen = struct.unpack_from("<HH", data, offset + 26)
            data[offset + 30 + nlen + xlen] ^= 0x80
    elif mode == "local-name":
        data[30] ^= 0x01
    else:
        central = data.index(b"PK\x01\x02")
        if mode == "encrypted":
            struct.pack_into("<H", data, 6, 1)
            struct.pack_into("<H", data, central + 8, 1)
        else:
            struct.pack_into("<H", data, 8, 99)
            struct.pack_into("<H", data, central + 10, 99)
    source.write_bytes(data)
    with pytest.raises(UmmError):
        local_mod.install_local_mod(settings, source)
    _assert_clean(game)


@pytest.mark.parametrize("kind", ["zip", "folder"])
@pytest.mark.parametrize("limit,value", [("MAX_ARCHIVE_MEMBERS", 2), ("MAX_FILE_BYTES", 8), ("MAX_TOTAL_BYTES", 8)])
def test_resource_budgets(environment, tmp_path, monkeypatch, kind, limit, value):
    game, settings = environment
    source = (_zip if kind == "zip" else _folder)(tmp_path)
    monkeypatch.setattr(safe, limit, value)
    with pytest.raises(UmmError):
        local_mod.install_local_mod(settings, source)
    _assert_clean(game)


def test_zip_bomb_ratio(environment, tmp_path):
    game, settings = environment
    files = _files()
    files["bomb.bin"] = b"\0" * (2 * 1024 * 1024)
    with pytest.raises(UmmError, match="压缩比"):
        local_mod.install_local_mod(settings, _zip(tmp_path, files))
    _assert_clean(game)


@pytest.mark.parametrize("name,manifest_id", [("SyntheticMod", ""), ("syntheticmod", ""),
                                               ("SYNTHETICMOD.disabled", ""), ("other", "syntheticmod")])
def test_conflict_preserves_existing(environment, tmp_path, name, manifest_id):
    game, settings = environment
    existing = game / "Mods" / name
    existing.mkdir(parents=True)
    (existing / "keep").write_bytes(b"preserve")
    if manifest_id:
        (existing / "Info.json").write_text(json.dumps({"Id": manifest_id}), encoding="utf-8")
    with pytest.raises(UmmError, match="已存在"):
        local_mod.install_local_mod(settings, _zip(tmp_path))
    assert (existing / "keep").read_bytes() == b"preserve"
    assert not list(game.glob(".adofai-local-mod-*"))


def _dependency(game, version="2.0.0"):
    path = game / "Mods" / "DifferentFolder"
    path.mkdir(parents=True)
    (path / "Info.json").write_text(json.dumps(_info(Id="Dep", Version=version)), encoding="utf-8")
    (path / "Main.dll").write_bytes(BRIDGE_DLL.read_bytes())
    return path


@pytest.mark.parametrize("actual,required,success", [(None, "Dep", False), ("1.0", "Dep-2.0.0", False),
                                                     ("2.0", "Dep-2.0.0", True), ("2.10", "Dep-2.9", True),
                                                     ("v26w46b", "Dep-2.0", True)])
def test_dependencies(environment, tmp_path, actual, required, success):
    game, settings = environment
    if actual is not None:
        _dependency(game, actual)
    source = _zip(tmp_path, _files(_info(Requirements=[required])))
    if success:
        result = local_mod.install_local_mod(settings, source)
        assert result["installed"]
        if actual == "v26w46b":
            assert any("依赖 Dep" in warning for warning in result["warnings"])
    else:
        with pytest.raises(UmmError, match="依赖"):
            local_mod.install_local_mod(settings, source)
        _assert_clean(game)


def _params(game, mod_id):
    managed = game / f"{umm.GAME_FOLDER_NAME}_Data" / "Managed"
    manager = managed / umm.UMM_MANAGER_DIR_NAME
    manager.mkdir(parents=True)
    path = manager / umm.UMM_PARAMS_FILENAME
    path.write_text(f'<Param><ModParams><Mod Id="{mod_id}" Enabled="false" /></ModParams></Param>', encoding="utf-8")
    return path


def test_disabled_dependency(environment, tmp_path):
    game, settings = environment
    _dependency(game)
    params = _params(game, "Dep")
    before = params.read_bytes()
    with pytest.raises(UmmError, match="禁用"):
        local_mod.install_local_mod(settings, _zip(tmp_path, _files(_info(Requirements=["dep"]))))
    assert params.read_bytes() == before
    _assert_clean(game)


def test_preserves_prior_disabled_state(environment, tmp_path):
    game, settings = environment
    params = _params(game, "SyntheticMod")
    before = params.read_bytes()
    result = local_mod.install_local_mod(settings, _zip(tmp_path))
    assert not result["enabled"]
    assert any("禁用" in warning for warning in result["warnings"])
    assert params.read_bytes() == before


@pytest.mark.parametrize("actual,success", [((0, 33, 0, 0), True), ((0, 32, 0, 0), False), (None, True)])
def test_manager_compatibility(environment, tmp_path, monkeypatch, actual, success):
    game, settings = environment
    params = _params(game, "Other")
    (params.parent / "UnityModManager.dll").write_bytes(b"fake-manager")
    monkeypatch.setattr(umm, "_manager_dll_version", lambda path: actual)
    source = _zip(tmp_path, _files(_info(ManagerVersion="0.33")))
    if success:
        result = local_mod.install_local_mod(settings, source)
        assert result["installed"]
        if actual is None:
            assert any("UMM版本" in warning for warning in result["warnings"])
    else:
        with pytest.raises(UmmError, match="UMM文件版本"):
            local_mod.install_local_mod(settings, source)
        _assert_clean(game)


def test_game_version_is_advisory(environment, tmp_path, monkeypatch):
    game, settings = environment
    monkeypatch.setattr(umm, "_manager_dll_version", lambda path: (2, 6, 0, 0))
    result = local_mod.install_local_mod(settings, _zip(tmp_path, _files(_info(GameVersion="2.7.0"))))
    assert result["installed"]
    assert any("可靠的 ADOFAI 版本" in warning for warning in result["warnings"])


def test_commit_failure_leaves_no_partial_install(environment, tmp_path, monkeypatch):
    game, settings = environment
    def fail(source, target):
        assert source.parent == game
        assert source.parent != target.parent
        assert (source / "Info.json").exists()
        raise PermissionError("synthetic denied")
    monkeypatch.setattr(safe, "_rename_no_replace", fail)
    with pytest.raises(UmmError, match="synthetic denied"):
        local_mod.install_local_mod(settings, _zip(tmp_path))
    _assert_clean(game)


def test_concurrent_target_not_overwritten(environment, tmp_path, monkeypatch):
    game, settings = environment
    original = safe._rename_no_replace
    def race(source, target):
        target.mkdir()
        (target / "keep").write_bytes(b"concurrent install")
        original(source, target)
    monkeypatch.setattr(safe, "_rename_no_replace", race)
    with pytest.raises(UmmError):
        local_mod.install_local_mod(settings, _zip(tmp_path))
    assert (game / "Mods/SyntheticMod/keep").read_bytes() == b"concurrent install"
    assert not list(game.glob(".adofai-local-mod-*"))


def test_folder_changes_during_copy(environment, tmp_path, monkeypatch):
    game, settings = environment
    source = _folder(tmp_path)
    original = local_mod._folder_snapshot
    calls = 0
    def snapshot(root):
        nonlocal calls
        calls += 1
        if calls == 2:
            (root / "new.txt").write_text("concurrent change", encoding="utf-8")
        return original(root)
    monkeypatch.setattr(local_mod, "_folder_snapshot", snapshot)
    with pytest.raises(UmmError, match="发生变化"):
        local_mod.install_local_mod(settings, source)
    _assert_clean(game)


def test_folder_hardlink_rejected(environment, tmp_path):
    game, settings = environment
    source = _folder(tmp_path)
    try:
        os.link(source / "Main.dll", source / "hardlink.dll")
    except OSError as exc:
        pytest.skip(f"系统不允许合成硬链接：{exc}")
    with pytest.raises(UmmError, match="硬链接"):
        local_mod.install_local_mod(settings, source)
    _assert_clean(game)


@pytest.mark.parametrize("location", ["source", "source-file", "mods", "game"])
def test_symlinks_rejected(environment, tmp_path, location):
    game, settings = environment
    source = _folder(tmp_path)
    destination = tmp_path / "outside"
    destination.mkdir()
    try:
        if location == "source":
            link = tmp_path / "linked-source"
            link.symlink_to(source, target_is_directory=True)
            source = link
        elif location == "source-file":
            (source / "link").symlink_to(destination, target_is_directory=True)
        elif location == "mods":
            (game / "Mods").symlink_to(destination, target_is_directory=True)
        else:
            link = tmp_path / "linked-game"
            link.symlink_to(game, target_is_directory=True)
            settings.set("umm_game_dir", str(link))
    except OSError as exc:
        pytest.skip(f"系统不允许合成符号链接：{exc}")
    with pytest.raises(UmmError):
        local_mod.install_local_mod(settings, source)
    assert list(destination.iterdir()) == []
    assert not list(game.glob(".adofai-local-mod-*"))


def test_requires_explicit_game_no_autodiscovery(environment, tmp_path):
    game, settings = environment
    settings.set("umm_game_dir", "")
    with pytest.raises(UmmError, match="明确指定"):
        local_mod.install_local_mod(settings, _zip(tmp_path))
    _assert_clean(game)


def test_nul_member_on_disk(environment, tmp_path):
    game, settings = environment
    files = _files()
    files["xXignored"] = b"bad"
    source = _zip(tmp_path, files)
    # zipfile.writestr 会截断 NUL，需要修改真实落盘的本地头和中央目录名称。
    data = source.read_bytes()
    assert data.count(b"xXignored") == 2
    source.write_bytes(data.replace(b"xXignored", b"x\0ignored"))
    with zipfile.ZipFile(source) as archive:
        assert archive.infolist()[-1].orig_filename == "x\0ignored"
    with pytest.raises(UmmError):
        local_mod.install_local_mod(settings, source)
    _assert_clean(game)


@pytest.mark.parametrize("value", ["game", ".", "C:game"])
def test_relative_game_path_rejected(environment, tmp_path, value):
    game, settings = environment
    settings.set("umm_game_dir", value)
    with pytest.raises(UmmError, match="绝对路径"):
        local_mod.install_local_mod(settings, _zip(tmp_path))
    _assert_clean(game)


def test_game_validation_function_required(environment, tmp_path, monkeypatch):
    game, settings = environment
    monkeypatch.setattr(umm, "is_valid_game_dir", lambda path: False)
    with pytest.raises(UmmError, match="游戏目录无效"):
        local_mod.install_local_mod(settings, _zip(tmp_path))
    _assert_clean(game)


def test_nonstandard_version_preserved(environment, tmp_path):
    _, settings = environment
    result = local_mod.install_local_mod(settings, _zip(tmp_path, _files(_info(Version="v26w46b"))))
    assert result["version"] == "v26w46b"
    assert any("无法按数字比较" in warning for warning in result["warnings"])


@pytest.mark.parametrize("mode", ["text", "mz-only", "pe-signature", "clr-missing", "metadata-signature", "truncated"])
def test_invalid_managed_dll(environment, tmp_path, mode):
    game, settings = environment
    dll = bytearray(BRIDGE_DLL.read_bytes())
    pe = struct.unpack_from("<I", dll, 0x3C)[0]
    optional = pe + 24
    if mode == "text":
        dll = b"arbitrary nonempty text"
    elif mode == "mz-only":
        dll = b"MZ"
    elif mode == "pe-signature":
        dll[pe] ^= 0x10
    elif mode == "clr-missing":
        struct.pack_into("<II", dll, optional + 96 + 14 * 8, 0, 0)
    elif mode == "metadata-signature":
        index = dll.index(b"BSJB")
        dll[index] ^= 0x10
    else:
        dll = dll[:256]
    files = _files()
    files["Main.dll"] = dll
    with pytest.raises(UmmError):
        local_mod.install_local_mod(settings, _zip(tmp_path, files))
    _assert_clean(game)


@pytest.mark.parametrize("mode", ["empty-dir", "file", "disabled", "missing-dll", "fake-dll", "empty-version"])
def test_invalid_dependency_cannot_satisfy_requirement(environment, tmp_path, mode):
    game, settings = environment
    if mode == "empty-dir":
        (game / "Mods/Dep").mkdir(parents=True)
    elif mode == "file":
        (game / "Mods").mkdir()
        (game / "Mods/Dep").write_text("empty dependency", encoding="utf-8")
    else:
        path = _dependency(game, version="" if mode == "empty-version" else "2.0")
        if mode == "disabled":
            path.rename(path.with_name(path.name + ".disabled"))
        elif mode == "missing-dll":
            (path / "Main.dll").unlink()
        elif mode == "fake-dll":
            (path / "Main.dll").write_bytes(b"fake")
    with pytest.raises(UmmError, match="依赖"):
        local_mod.install_local_mod(settings, _zip(tmp_path, _files(_info(Requirements=["Dep"]))))
    _assert_clean(game)


def test_zip_source_changes_during_install(environment, tmp_path, monkeypatch):
    game, settings = environment
    source = _zip(tmp_path)
    original = safe._stream_member
    changed = False
    def mutate(*args, **kwargs):
        nonlocal changed
        result = original(*args, **kwargs)
        if not changed:
            changed = True
            with source.open("ab") as writer:
                writer.write(b"concurrent modification")
        return result
    monkeypatch.setattr(safe, "_stream_member", mutate)
    with pytest.raises(UmmError, match="发生变化"):
        local_mod.install_local_mod(settings, source)
    _assert_clean(game)


def test_zip_reparse_member(environment, tmp_path):
    game, settings = environment
    source = _zip(tmp_path)
    entry = zipfile.ZipInfo("junction")
    entry.external_attr = 0x400
    with zipfile.ZipFile(source, "a") as archive:
        archive.writestr(entry, b"synthetic reparse")
    with pytest.raises(UmmError, match="重解析"):
        local_mod.install_local_mod(settings, source)
    _assert_clean(game)


def test_source_reparse_attribute_without_symlink_privilege(environment, tmp_path, monkeypatch):
    game, settings = environment
    source = _folder(tmp_path)
    original = safe._is_reparse
    identity = source.lstat().st_ino
    monkeypatch.setattr(safe, "_is_reparse", lambda value: value.st_ino == identity or original(value))
    with pytest.raises(UmmError, match="重解析"):
        local_mod.install_local_mod(settings, source)
    _assert_clean(game)


@pytest.mark.parametrize("tamper_call", [1, 2])
def test_staging_content_change_before_commit(environment, tmp_path, monkeypatch, tamper_call):
    game, settings = environment
    original = local_mod._check_compatibility
    calls = 0
    def tamper(*args):
        nonlocal calls
        result = original(*args)
        calls += 1
        if calls == tamper_call:
            stage = next(game.glob(".adofai-local-mod-*"))
            (stage / "Main.dll").write_bytes(b"synthetic replacement")
        return result
    monkeypatch.setattr(local_mod, "_check_compatibility", tamper)
    with pytest.raises(UmmError, match="提交前发生变化"):
        local_mod.install_local_mod(settings, _zip(tmp_path))
    _assert_clean(game)


@pytest.mark.parametrize("limit", ["MAX_ARCHIVE_BYTES", "MAX_CENTRAL_DIRECTORY_BYTES"])
def test_zip_directory_and_file_resource_limit(environment, tmp_path, monkeypatch, limit):
    game, settings = environment
    source = _zip(tmp_path)
    monkeypatch.setattr(safe, limit, 1)
    with pytest.raises(UmmError, match="安全限制"):
        local_mod.install_local_mod(settings, source)
    _assert_clean(game)


@pytest.mark.parametrize("kind", ["missing", "unsupported", "game-as-source"])
def test_invalid_source(environment, tmp_path, kind):
    game, settings = environment
    source = tmp_path / "missing"
    if kind == "unsupported":
        source = tmp_path / "mod.7z"
        source.write_bytes(b"not-zip")
    elif kind == "game-as-source":
        source = game
    with pytest.raises(UmmError):
        local_mod.install_local_mod(settings, source)
    _assert_clean(game)
