"""本地 UMM 模组安装。调用方先确认来源可信，并在后台调用本模块。

这里只读清单、复制文件，不加载 DLL、不执行入口、不联网、不修改 UMM 开关。
返回结构兼容 umm.install_mod_archive，额外 warnings 用于展示静态检查边界。
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import stat
import struct
import tempfile
import zipfile
import zlib
from pathlib import Path
from typing import Any

from . import archive_extract as safe
from . import umm
from .config import Settings
from .umm import UmmError

MAX_INFO_BYTES = 1024 * 1024
MAX_DEPTH = 48
# 本地模组维持独立的安装容量限制。
MAX_MOD_TOTAL_BYTES = 512 * 1024**2
MAX_MOD_ARCHIVE_BYTES = 529 * 1024**2


def _ordinary(path: Path, *, directory: bool = False) -> os.stat_result:
    safe._check_ancestors(path)
    value = path.lstat()
    expected_type = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected_type(value.st_mode):
        raise UmmError("本地模组包含链接或非普通文件")
    if not directory and value.st_nlink > 1:
        raise UmmError("本地模组不能包含硬链接")
    return value


def _parts(name: str, directory: bool = False) -> tuple[str, ...]:
    parts = safe._validate_parts(name, directory)
    if len(parts) > MAX_DEPTH:
        raise UmmError("本地模组目录层数超过安全限制")
    return parts


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise UmmError("Info.json 包含重复字段")
        result[key] = value
    return result


def _invalid_number(value: str) -> None:
    raise ValueError(value)


def _info(raw: bytes) -> dict[str, Any]:
    if len(raw) > MAX_INFO_BYTES:
        raise UmmError("Info.json 超过 1 MiB 安全限制")
    try:
        value = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_object,
                           parse_constant=_invalid_number)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise UmmError("Info.json 不是有效的 UTF-8 JSON 清单") from exc
    if not isinstance(value, dict):
        raise UmmError("Info.json 必须是 UMM 模组对象")
    for name in ("Id", "Version", "EntryMethod"):
        if not isinstance(value.get(name), str) or not value[name].strip():
            raise UmmError(f"Info.json 缺少有效的 {name}")
    for name in ("Id", "Version", "EntryMethod", "AssemblyName", "ManagerVersion",
                 "GameVersion", "DisplayName", "Author"):
        if name in value and (not isinstance(value[name], str) or len(value[name]) > 4096):
            raise UmmError(f"Info.json 的 {name} 类型或长度无效")
        if name in value and any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in value[name]):
            raise UmmError(f"Info.json 的 {name} 包含控制字符")
    mod_id = value["Id"]
    if (mod_id != mod_id.strip() or len(_parts(mod_id)) != 1 or mod_id.startswith((".", "__"))
            or mod_id.casefold().endswith(".disabled")):
        raise UmmError("Info.json 的 Id 不能作为 UMM 模组目录名")
    if len(value["Version"]) > 128 or value["Version"] != value["Version"].strip():
        raise UmmError("Info.json 的 Version 版本格式无效")
    entry = value["EntryMethod"]
    if not re.fullmatch(r"[^\W\d]\w*(?:[.+][^\W\d]\w*)*\.[^\W\d]\w*", entry):
        raise UmmError("Info.json 的 EntryMethod 必须是类型名和方法名")
    assembly = value.get("AssemblyName") or f"{mod_id}.dll"
    assembly_parts = _parts(assembly)
    if len(assembly_parts) != 1 or not assembly.lower().endswith(".dll"):
        raise UmmError("Info.json 的 AssemblyName 必须是模组根目录内的 DLL 文件名")
    value["AssemblyName"] = assembly
    requirements = value.get("Requirements", [])
    if not isinstance(requirements, list) or len(requirements) > 256 or any(
        not isinstance(item, str) or not item.strip() or len(item) > 4096 for item in requirements
    ):
        raise UmmError("Info.json 的 Requirements 必须是有限的依赖字符串列表")
    return value


def _version(value: str) -> tuple[int, ...] | None:
    # UMM 常见数字版本及预发布后缀。后缀不能用于确定最低版本，交给警告说明。
    if not re.fullmatch(r"\d{1,9}(?:\.\d{1,9}){0,3}(?:[-+][\w.-]{1,80})?", value):
        return None
    return tuple(int(part) for part in re.split("[-+]", value, maxsplit=1)[0].split("."))


def _older(actual: tuple[int, ...], required: tuple[int, ...]) -> bool:
    size = max(len(actual), len(required))
    return actual + (0,) * (size - len(actual)) < required + (0,) * (size - len(required))


def _managed_dll(path: Path) -> None:
    """只读验证 PE DLL、CLR 头与元数据流。无法证明 IL、签名或入口方法可用。"""
    before = _ordinary(path)
    fingerprint = safe._fingerprint(before)
    with path.open("rb") as handle:
        def read(offset, size):
            if offset < 0 or size < 0 or offset + size > before.st_size:
                raise UmmError("模组 DLL 的 PE/CLR 结构被截断")
            handle.seek(offset)
            data = handle.read(size)
            if len(data) != size:
                raise UmmError("模组 DLL 的 PE/CLR 内容被截断")
            return data

        if safe._fingerprint(os.fstat(handle.fileno())) != fingerprint:
            raise UmmError("模组 DLL 在打开时发生变化")
        if read(0, 2) != b"MZ":
            raise UmmError("模组 DLL 缺少有效 PE 文件头")
        pe = struct.unpack("<I", read(0x3C, 4))[0]
        if pe < 64 or read(pe, 4) != b"PE\0\0":
            raise UmmError("模组 DLL 的 PE 签名无效")
        machine, sections, _, _, _, optional_size, flags = struct.unpack("<HHIIIHH", read(pe + 4, 20))
        if machine not in (0x14C, 0x8664, 0xAA64) or not 1 <= sections <= 96 or not flags & 0x2000:
            raise UmmError("模组 DLL 的 PE 类型无效")
        optional = pe + 24
        magic = struct.unpack("<H", read(optional, 2))[0]
        directory_offset = {0x10B: 96, 0x20B: 112}.get(magic)
        if directory_offset is None or optional_size < directory_offset + 15 * 8:
            raise UmmError("模组 DLL 缺少 CLR 数据目录")
        count = struct.unpack("<I", read(optional + directory_offset - 4, 4))[0]
        if count < 15:
            raise UmmError("模组 DLL 未声明 CLR 头")
        section_table = optional + optional_size
        ranges = []
        for index in range(sections):
            header = read(section_table + index * 40, 40)
            virtual_size, rva, raw_size, raw = struct.unpack_from("<IIII", header, 8)
            if raw_size and raw + raw_size > before.st_size:
                raise UmmError("模组 DLL 的 PE 节超出文件")
            ranges.append((rva, max(virtual_size, raw_size), raw, raw_size))

        def mapped(rva, size):
            matches = [raw + rva - base for base, length, raw, raw_size in ranges
                       if base <= rva and rva + size <= base + length and rva - base + size <= raw_size]
            if len(matches) != 1:
                raise UmmError("模组 DLL 的 CLR 地址不能映射到唯一 PE 节")
            return matches[0]

        clr_rva, clr_size = struct.unpack("<II", read(optional + directory_offset + 14 * 8, 8))
        if clr_size < 72:
            raise UmmError("模组 DLL 缺少完整 CLR 头")
        clr = read(mapped(clr_rva, clr_size), 72)
        header_size, _, _, metadata_rva, metadata_size = struct.unpack_from("<IHHII", clr)
        if header_size < 72 or header_size > clr_size or metadata_size < 20:
            raise UmmError("模组 DLL 的 CLR 元数据头无效")
        metadata = mapped(metadata_rva, metadata_size)
        if read(metadata, 4) != b"BSJB":
            raise UmmError("模组 DLL 缺少托管元数据签名")
        version_length = struct.unpack("<I", read(metadata + 12, 4))[0]
        if not 1 <= version_length <= 256 or 16 + version_length + 4 > metadata_size:
            raise UmmError("模组 DLL 的元数据版本字段无效")
        cursor = metadata + 16 + ((version_length + 3) & ~3)
        _, streams = struct.unpack("<HH", read(cursor, 4))
        cursor += 4
        if not 1 <= streams <= 64:
            raise UmmError("模组 DLL 的元数据流数量无效")
        names = set()
        stream_ranges = []
        for _ in range(streams):
            if cursor + 8 > metadata + metadata_size:
                raise UmmError("模组 DLL 的元数据流头越界")
            offset, size = struct.unpack("<II", read(cursor, 8))
            cursor += 8
            available = min(32, metadata + metadata_size - cursor)
            name_bytes = read(cursor, available)
            nul = name_bytes.find(b"\0")
            if nul < 1 or offset + size > metadata_size:
                raise UmmError("模组 DLL 的元数据流无效")
            name = name_bytes[:nul]
            if name in names:
                raise UmmError("模组 DLL 的元数据流名称重复")
            names.add(name)
            cursor += (nul + 1 + 3) & ~3
            stream_ranges.append((offset, size))
        if not ({b"#~", b"#-"} & names) or b"#Strings" not in names:
            raise UmmError("模组 DLL 缺少托管类型和字符串元数据流")
        if any(metadata + offset < cursor for offset, size in stream_ranges if size):
            raise UmmError("模组 DLL 的元数据流与头部重叠")
        if (safe._fingerprint(os.fstat(handle.fileno())) != fingerprint
                or safe._fingerprint(_ordinary(path)) != fingerprint):
            raise UmmError("模组 DLL 在静态检查时发生变化")


def _folder_snapshot(root: Path) -> dict[tuple[str, ...], os.stat_result]:
    _ordinary(root, directory=True)
    result = {}
    pending = [root]
    names = set()
    total = 0
    while pending:
        current = pending.pop()
        _ordinary(current, directory=True)
        with os.scandir(current) as children:
            for child in children:
                path = Path(child.path)
                value = path.lstat()
                directory = stat.S_ISDIR(value.st_mode)
                _ordinary(path, directory=directory)
                parts = _parts(path.relative_to(root).as_posix(), directory)
                safe._check_path_length(path)
                key = tuple(part.casefold() for part in parts)
                if key in names:
                    raise UmmError("模组文件夹包含大小写冲突的文件名")
                names.add(key)
                result[parts] = value
                if len(result) > safe.MAX_ARCHIVE_MEMBERS:
                    raise UmmError("模组文件数量超过安全限制")
                if directory:
                    pending.append(path)
                else:
                    if value.st_size > safe.MAX_FILE_BYTES:
                        raise UmmError("模组单文件大小超过安全限制")
                    total += value.st_size
                    if total > min(MAX_MOD_TOTAL_BYTES, safe.MAX_TOTAL_BYTES):
                        raise UmmError("模组总大小超过安全限制")
    return result


def _read_file(path: Path, limit: int) -> bytes:
    before = _ordinary(path)
    if before.st_size > limit:
        raise UmmError("模组清单文件大小超过安全限制")
    with path.open("rb") as handle:
        if safe._fingerprint(os.fstat(handle.fileno())) != safe._fingerprint(before):
            raise UmmError("模组文件在读取前发生变化")
        data = handle.read(limit + 1)
        if (len(data) > limit or safe._fingerprint(os.fstat(handle.fileno())) != safe._fingerprint(before)
                or safe._fingerprint(_ordinary(path)) != safe._fingerprint(before)):
            raise UmmError("模组文件在读取时发生变化")
    return data


def _select(files: list[tuple[str, ...]]) -> tuple[str, ...]:
    infos = [parts for parts in files if parts[-1].casefold() == "info.json"]
    if len(infos) != 1:
        raise UmmError("请选择只包含一个 UMM Info.json 的模组 ZIP 或文件夹")
    return infos[0]


def _relative(parts: tuple[str, ...], info_parts: tuple[str, ...]) -> tuple[str, ...] | None:
    prefix = info_parts[:-1]
    if parts[:len(prefix)] != prefix or len(parts) <= len(prefix):
        return None
    relative = parts[len(prefix):]
    return ("Info.json",) if parts == info_parts else relative


def _destination(owned, parts, manifest, *, directory=False):
    safe._check_staging_identity(owned)
    path = owned.path.joinpath(*parts)
    safe._check_path_length(path)
    for depth in range(1, len(parts)):
        manifest["/".join(parts[:depth])] = ("directory",)
    safe._make_staging_directories(owned, parts if directory else parts[:-1])
    if directory:
        manifest["/".join(parts)] = ("directory",)
    return path


def _copy_folder(source: Path, owned, manifest, warnings) -> dict:
    root_before = safe._fingerprint(_ordinary(source, directory=True))
    snapshot = _folder_snapshot(source)
    info_parts = _select([parts for parts, value in snapshot.items() if stat.S_ISREG(value.st_mode)])
    info = _info(_read_file(source.joinpath(*info_parts), MAX_INFO_BYTES))
    outside = False
    for parts, value in snapshot.items():
        relative = _relative(parts, info_parts)
        if relative is None:
            outside |= stat.S_ISREG(value.st_mode)
            continue
        directory = stat.S_ISDIR(value.st_mode)
        target = _destination(owned, relative, manifest, directory=directory)
        if directory:
            continue
        path = source.joinpath(*parts)
        expected = safe._fingerprint(value)
        if safe._fingerprint(_ordinary(path)) != expected:
            raise UmmError("模组来源文件在复制前发生变化")
        count = 0
        digest = hashlib.sha256()
        with path.open("rb") as reader, target.open("xb") as writer:
            safe._remember_staging_entry(owned, target, "file", os.fstat(writer.fileno()))
            if safe._fingerprint(os.fstat(reader.fileno())) != expected:
                raise UmmError("模组来源文件在打开时发生变化")
            while True:
                chunk = reader.read(safe.COPY_CHUNK_BYTES)
                if not chunk:
                    break
                count += len(chunk)
                if count > value.st_size:
                    raise UmmError("模组来源文件在复制时增大")
                writer.write(chunk)
                digest.update(chunk)
            if (count != value.st_size or safe._fingerprint(os.fstat(reader.fileno())) != expected
                    or safe._fingerprint(_ordinary(path)) != expected):
                raise UmmError("模组来源文件在复制时发生变化")
        manifest["/".join(relative)] = ("file", count, digest.hexdigest())
    after = _folder_snapshot(source)
    if (root_before != safe._fingerprint(_ordinary(source, directory=True))
            or {key: safe._fingerprint(value) for key, value in snapshot.items()}
            != {key: safe._fingerprint(value) for key, value in after.items()}):
        raise UmmError("模组来源文件夹在安装期间发生变化")
    if outside:
        warnings.append("只安装 Info.json 所在目录，外层附带文件未安装。")
    return info


def _copy_zip(source: Path, owned, manifest, warnings) -> dict:
    before = _ordinary(source)
    if before.st_size > min(MAX_MOD_ARCHIVE_BYTES, safe.MAX_ARCHIVE_BYTES):
        raise UmmError("模组 ZIP 大小超过安全限制")
    fingerprint = safe._fingerprint(before)
    with source.open("rb") as handle:
        if safe._fingerprint(os.fstat(handle.fileno())) != fingerprint:
            raise UmmError("模组 ZIP 在读取前发生变化")
        digest = safe._digest_handle(handle, None)
        end = zipfile._EndRecData(handle)
        if end is None:
            raise UmmError("模组 ZIP 目录损坏或被截断")
        if (end[zipfile._ECD_ENTRIES_TOTAL] > safe.MAX_ARCHIVE_MEMBERS
                or end[zipfile._ECD_SIZE] > safe.MAX_CENTRAL_DIRECTORY_BYTES):
            raise UmmError("模组 ZIP 目录规模超过安全限制")
        with zipfile.ZipFile(handle) as archive:
            members = safe._read_members(archive, None, total_limit=MAX_MOD_TOTAL_BYTES)
            for member in members:
                _parts("/".join(member.parts), member.directory)
            info_parts = _select([member.parts for member in members if not member.directory and not member.ignored])
            info_member = next(member for member in members if member.parts == info_parts)
            if info_member.info.file_size > MAX_INFO_BYTES:
                raise UmmError("Info.json 超过 1 MiB 安全限制")
            buffer = io.BytesIO()
            safe._stream_member(archive, handle, info_member, buffer, [0], None, total_limit=MAX_MOD_TOTAL_BYTES)
            info = _info(buffer.getvalue())
            budget = [0]
            outside = False
            for member in members:
                relative = None if member.ignored else _relative(member.parts, info_parts)
                if relative is None:
                    safe._stream_member(archive, handle, member, None, budget, None, total_limit=MAX_MOD_TOTAL_BYTES)
                    outside |= not member.directory and not member.ignored
                    continue
                target = _destination(owned, relative, manifest, directory=member.directory)
                if member.directory:
                    safe._stream_member(archive, handle, member, None, budget, None, total_limit=MAX_MOD_TOTAL_BYTES)
                    continue
                with target.open("xb") as writer:
                    safe._remember_staging_entry(owned, target, "file", os.fstat(writer.fileno()))
                    size, file_digest = safe._stream_member(archive, handle, member, writer, budget, None, total_limit=MAX_MOD_TOTAL_BYTES)
                manifest["/".join(relative)] = ("file", size, file_digest)
        if (safe._fingerprint(os.fstat(handle.fileno())) != fingerprint
                or safe._fingerprint(_ordinary(source)) != fingerprint
                or safe._digest_handle(handle, None) != digest
                or safe._fingerprint(os.fstat(handle.fileno())) != fingerprint):
            raise UmmError("模组 ZIP 在安装期间发生变化")
    if outside:
        warnings.append("只安装 Info.json 所在目录，外层附带文件未安装。")
    return info


def _installed(mods: Path) -> dict[str, tuple[Path, dict]]:
    result = {}
    if not mods.exists():
        return result
    _ordinary(mods, directory=True)
    with os.scandir(mods) as children:
        for index, child in enumerate(children):
            if index >= safe.MAX_ARCHIVE_MEMBERS:
                raise UmmError("已安装模组目录数量超过安全限制")
            path = Path(child.path)
            value = path.lstat()
            if stat.S_ISLNK(value.st_mode) or safe._is_reparse(value):
                raise UmmError("Mods 内存在链接或重解析点，拒绝安装")
            name = path.name
            base = name[:-9] if name.casefold().endswith(".disabled") else name
            result.setdefault(base.casefold(), (path, {}))
            if stat.S_ISDIR(value.st_mode) and (path / "Info.json").exists():
                try:
                    info = json.loads(_read_file(path / "Info.json", MAX_INFO_BYTES).decode("utf-8-sig"))
                except (ValueError, UnicodeError, RecursionError):
                    info = {}
                if isinstance(info, dict) and isinstance(info.get("Id"), str):
                    result[info["Id"].casefold()] = (path, info)
    return result


def _check_compatibility(game: Path, mods: Path, info: dict, warnings: list[str]) -> bool:
    installed = _installed(mods)
    mod_id = info["Id"]
    if mod_id.casefold() in installed:
        raise UmmError(f"模组 {mod_id} 或同名目录已存在，请先卸载，不覆盖已有内容")
    managed = umm._managed_dir(game)
    if managed is not None:
        safe._check_ancestors(managed)
        safe._check_ancestors(managed / umm.UMM_MANAGER_DIR_NAME / umm.UMM_PARAMS_FILENAME)
    states = umm._read_umm_mod_states(managed)
    for requirement in info.get("Requirements", []):
        match = re.fullmatch(r"(.+?)-([vV]?\d[\w.+-]{0,127})", requirement)
        dep_id, minimum = match.groups() if match else (requirement, "")
        if len(_parts(dep_id)) != 1:
            raise UmmError("依赖 Id 格式无效")
        dependency = installed.get(dep_id.casefold())
        if dependency is None:
            raise UmmError(f"缺少依赖模组 {dep_id}，请先安装依赖")
        path, dependency_info = dependency
        if (path.name.casefold().endswith(".disabled") or not dependency_info
                or path.name.startswith((".", "__"))):
            raise UmmError(f"依赖模组 {dep_id} 未有效安装或处于 .disabled 目录")
        try:
            dependency_info = _info(_read_file(path / "Info.json", MAX_INFO_BYTES))
            assembly = next((entry for entry in path.iterdir()
                             if entry.name.casefold() == dependency_info["AssemblyName"].casefold()), None)
            if assembly is None:
                raise UmmError("缺少 DLL")
            _managed_dll(assembly)
        except (UmmError, OSError) as exc:
            raise UmmError(f"依赖模组 {dep_id} 的清单或托管 DLL 无效：{exc}") from exc
        if not umm._mod_state_enabled(states, dep_id):
            raise UmmError(f"依赖模组 {dep_id} 已禁用，请先启用")
        if minimum:
            actual = _version(dependency_info["Version"])
            required = _version(minimum)
            if actual is None or required is None:
                warnings.append(f"无法确认依赖 {dep_id} 的版本是否满足 {minimum}。")
            elif _older(actual, required):
                raise UmmError(f"依赖模组 {dep_id} 版本低于要求 {minimum}")
            elif "-" in minimum or "+" in minimum:
                warnings.append(f"依赖 {dep_id} 含预发布版本要求，仅比较了数字版本。")
    manager = managed / umm.UMM_MANAGER_DIR_NAME / "UnityModManager.dll" if managed else None
    minimum = info.get("ManagerVersion", "")
    if minimum and minimum != "0.0.0":
        required = _version(minimum)
        if manager is not None and manager.exists():
            _ordinary(manager)
            actual = umm._manager_dll_version(manager)
        else:
            actual = None
        if required is None or actual is None:
            warnings.append(f"无法确认 UMM版本是否满足 {minimum}，请核对作者说明。")
        elif _older(actual, required):
            raise UmmError(f"UMM文件版本低于模组要求的 {minimum}，请先更新 UMM。")
        elif "-" in minimum or "+" in minimum:
            warnings.append("模组要求特定的 UMM 预发布版本，仅比较了版本号中的数字。")
    if manager is None or not manager.exists():
        warnings.append("未检测到 UMM，请在本页上方点击「一键安装 UMM」。")
    if info.get("GameVersion"):
        warnings.append(f"模组声明游戏版本 {info['GameVersion']}，未取得可靠的 ADOFAI 版本信息，请核对作者说明。")
    if _version(info["Version"]) is None:
        warnings.append(f"模组版本 {info['Version']} 无法按数字比较，已保留作者原始版本。")
    enabled = umm._mod_state_enabled(states, mod_id)
    if not enabled:
        warnings.append("该模组之前已禁用。要使用它，请在下方列表点击「启用」。")
    warnings.append("文件结构检查已通过。请在游戏中确认模组能否正常加载。")
    return enabled


def install_local_mod(settings: Settings, source_path: Path) -> dict[str, Any]:
    """安全安装单个本地 UMM 模组，失败统一抛 UmmError，已有内容始终不覆盖。

    来源必须是 ZIP 或普通文件夹，可有多层包装目录。Info.json 的必填字段为
    Id、Version、EntryMethod，AssemblyName 缺省为 <Id>.dll。暂存位于游戏根目录
    的隐藏随机目录（不进入 Mods 扫描范围），完整核验后以无覆盖重命名提交。
    """
    owned = None
    try:
        configured = settings.get("umm_game_dir")
        if not configured or not Path(configured).is_absolute():
            raise UmmError("请先明确指定 ADOFAI 游戏目录的绝对路径")
        game = Path(os.path.abspath(configured))
        _ordinary(game, directory=True)
        if not umm.is_valid_game_dir(game):
            raise UmmError("指定的游戏目录无效，缺少 ADOFAI 游戏程序")
        _ordinary(game / umm.GAME_EXE)
        mods = game / umm.MODS_DIR_NAME
        safe._check_ancestors(mods)
        source = Path(os.path.abspath(source_path))
        safe._check_ancestors(source)
        value = source.lstat()
        directory = stat.S_ISDIR(value.st_mode)
        _ordinary(source, directory=directory)
        if directory and game.is_relative_to(source):
            raise UmmError("不能将游戏目录或其上级目录作为模组来源")
        if not directory and source.suffix.casefold() != ".zip":
            raise UmmError("本地模组只支持 ZIP 文件或文件夹")
        stage = Path(tempfile.mkdtemp(prefix=".adofai-local-mod-", dir=game))
        identity = safe._fingerprint(stage.lstat())
        owned = safe._StagingOwnership(stage, game, identity, identity, {})
        warnings: list[str] = []
        manifest = {}
        info = (_copy_folder if directory else _copy_zip)(source, owned, manifest, warnings)
        # 清单本身也须与预检查时一致，防止源文件夹在首次读取后改换 Id。
        if _info(_read_file(stage / "Info.json", MAX_INFO_BYTES)) != info:
            raise UmmError("模组清单在安装期间发生变化")
        assembly = next((entry for entry in stage.iterdir() if entry.name.casefold() == info["AssemblyName"].casefold()), None)
        if assembly is None or _ordinary(assembly).st_size == 0:
            raise UmmError(f"模组缺少非空 DLL 文件 {info['AssemblyName']}")
        _managed_dll(assembly)
        target = umm._safe_mod_dir(mods, info["Id"])
        safe._check_path_length(target)
        for relative in manifest:
            safe._check_path_length(target.joinpath(*relative.split("/")))
        _check_compatibility(game, mods, info, [])
        safe._check_staging_identity(owned)
        safe._check_ancestors(mods)
        mods.mkdir(exist_ok=True)
        _ordinary(mods, directory=True)
        # 在重命名之前再次检查同 Id、大小写冲突及安装依赖。
        enabled = _check_compatibility(game, mods, info, warnings)
        if os.path.lexists(target):
            raise UmmError("模组目标已存在，拒绝覆盖")
        safe._check_staging_identity(owned)
        if not safe._tree_matches(stage, manifest, None):
            raise UmmError("模组暂存内容在提交前发生变化")
        safe._check_ancestors(mods)
        safe._rename_no_replace(stage, target)
        owned = None
        return {
            "id": info["Id"], "display_name": info.get("DisplayName") or info["Id"],
            "author": info.get("Author") or "", "version": info["Version"],
            "source": str(target), "installed": True, "enabled": enabled,
            "has_archive": not directory, "archives": [],
            "description": umm._MOD_DESCRIPTIONS.get(info["Id"], ""),
            "warnings": warnings,
        }
    except UmmError:
        raise
    except (OSError, ValueError, TypeError, UnicodeError, RuntimeError, RecursionError, struct.error,
            zipfile.BadZipFile, zlib.error, safe.ArchiveExtractionError) as exc:
        raise UmmError(f"本地模组安装失败：{exc}") from exc
    finally:
        if owned is not None:
            safe._cleanup_staging(owned)
