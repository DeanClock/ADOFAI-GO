"""官方 CNB 版本清单、分发 ZIP 及同版 GitHub EXE 回退。"""
from __future__ import annotations

import json
from pathlib import Path
import re
import tempfile
import time

import requests

from . import cnb_http, self_update
from .cnb_manifest import MAX_MANIFEST_BYTES, package_url, parse_manifest
from .lookup_transport import TransportCancelled, TransportError
from .self_update import SelfUpdateCancelled, SelfUpdateError
from .tool_update_zip import extract_verified_exe

REPO = "DeanClock/ADOFAI-GO"
RELEASES = f"https://cnb.cool/{REPO}/-/releases"
_MAX_EXE = 256 * 1024**2


def _check(event):
    if event is not None and event.is_set():
        raise SelfUpdateCancelled("下载已取消")


def _chunks(response, cancel_event=None, block_size=self_update.CHUNK_SIZE):
    try:
        for chunk in response.iter_content(chunk_size=block_size):
            _check(cancel_event)
            if chunk:
                yield chunk
        _check(cancel_event)
    except TransportCancelled:
        raise SelfUpdateCancelled("下载已取消") from None
    except (TransportError, requests.RequestException, OSError):
        _check(cancel_event)
        raise cnb_http.CnbUnavailable("更新包传输中断") from None


def fetch_manifest(*, timeout: float) -> dict:
    data = bytearray()
    with cnb_http.open_public(cnb_http.MANIFEST_URL, timeout=timeout,
                              total_timeout=timeout) as response:
        for chunk in _chunks(response, block_size=8192):
            if len(data) + len(chunk) > MAX_MANIFEST_BYTES:
                raise SelfUpdateError("更新清单超过大小限制")
            data.extend(chunk)
    return parse_manifest(bytes(data))


def github_assets(tag, assets, raw_assets):
    """清单不可用时，仅允许由同版官方 Release 独立提供校验依据的 EXE。"""
    if not tag.startswith("v"):
        return []
    version = tag[1:]
    try:
        url = cnb_http.github_exe_url(version)
    except ValueError:
        return []
    name = url.rsplit("/", 1)[1]
    files = [a for a in assets if a["name"] == name]
    sides = [a for a in assets if a["name"] == name + ".sha256"]
    if len(files) != 1 or files[0]["url"] != url or not 0 < files[0]["size"] <= _MAX_EXE:
        return []
    if sides and (len(sides) != 1 or sides[0]["url"] != url + ".sha256"):
        return []
    raw = next(a for a in raw_assets if isinstance(a, dict) and a.get("name") == name)
    value = raw.get("digest")
    if value is not None and not re.fullmatch(r"sha256:[0-9a-f]{64}", str(value)):
        return []
    if not value and not sides:
        return []
    return [dict(files[0], source="official-github", version=version,
                 exe_sha256=value[7:] if value else None, sidecar=bool(sides))]


def _github_digest(asset, cancel_event):
    version = asset["version"]
    url = cnb_http.github_exe_url(version)
    if asset["url"] != url:
        raise SelfUpdateError("GitHub 更新地址不匹配")
    expected = asset.get("exe_sha256")
    if asset.get("sidecar"):
        data = bytearray()
        with cnb_http.open_github_mirror(version, timeout=self_update.HTTP_TIMEOUT, checksum=True,
                                         cancel_event=cancel_event, total_timeout=70) as response:
            for block in _chunks(response, cancel_event, 4096):
                if len(data) + len(block) > 4096:
                    raise SelfUpdateError("GitHub 校验文件过大")
                data.extend(block)
        pattern = rb"([a-fA-F0-9]{64}) [ *]" + re.escape(url.rsplit("/", 1)[1].encode()) + rb"\r?\n?"
        match = re.fullmatch(pattern, data)
        if not match:
            raise SelfUpdateError("GitHub 校验文件与目标程序不匹配")
        checksum = match[1].decode().lower()
        if expected and checksum != expected:
            raise SelfUpdateError("GitHub 提供的两份 SHA256 不一致")
        expected = checksum
    if not expected or not re.fullmatch("[a-f0-9]{64}", expected):
        raise SelfUpdateError("GitHub 缺少可信的程序摘要")
    return expected


def _copy(response, dest, *, expected, cancel_event, progress):
    try:
        length = int(response.headers.get("Content-Length", 0))
    except (ValueError, TypeError):
        raise SelfUpdateError("更新包长度无效") from None
    limit = expected or _MAX_EXE
    if length < 0 or length > limit or (expected and length and expected != length):
        raise SelfUpdateError("更新包长度与预期不符")
    received = 0
    for chunk in _chunks(response, cancel_event):
        received += len(chunk)
        if received > limit:
            raise SelfUpdateError("更新包超过大小限制")
        dest.write(chunk)
        if progress:
            progress(received, expected or length)
    if not received or ((expected or length) and received != (expected or length)):
        raise SelfUpdateError("下载的更新包不完整")
    return received


def download(asset, *, dest_dir=None, progress=None, cancel_event=None, on_stage=None):
    """只有网络不可用才换源，校验失败、地址异常和取消不再尝试。"""
    _check(cancel_event)
    direct = asset.get("source") == "official-github"
    try:
        if direct:
            version = asset["version"]
            expected = _github_digest(asset, cancel_event)
        else:
            manifest = parse_manifest(json.dumps(asset["manifest"], ensure_ascii=False).encode())
            version, expected = manifest["version"], manifest["exe_sha256"]
            url = package_url(version)
            if asset["url"] != url:
                raise ValueError
    except (KeyError, ValueError, TypeError, RecursionError):
        raise SelfUpdateError("更新信息无效，请重新检查更新") from None

    def stage(name):
        if on_stage:
            on_stage(name)
        _check(cancel_event)

    folder = Path(dest_dir) if dest_dir is not None else self_update.download_dir()
    folder.mkdir(parents=True, exist_ok=True)
    stage("download")
    deadline = time.monotonic() + 1800
    source = "github" if direct else "cnb"
    with tempfile.TemporaryFile(dir=folder) as archive:
        if not direct:
            try:
                with cnb_http.open_public(url, timeout=self_update.HTTP_TIMEOUT,
                                          cancel_event=cancel_event, total_timeout=1800) as response:
                    _copy(response, archive, expected=manifest["size"],
                          cancel_event=cancel_event, progress=progress)
            except cnb_http.CnbUnavailable:
                _check(cancel_event)
                source = "github"
        _check(cancel_event)
        # 始终使用独立暂存目录，不覆盖用户上次保留的包或任何安装目录文件。
        target = Path(tempfile.mkdtemp(prefix="package-", dir=folder)) / "ADOFAI GO.exe"
        output = target.open("xb")
        try:
            with output:
                if source == "cnb":
                    stage("checksum")
                    info = extract_verified_exe(
                        archive, output, expected_size=manifest["size"],
                        expected_sha256=manifest["sha256"], cancel_event=cancel_event,
                    )
                    if info["sha256"] != expected:
                        raise SelfUpdateError("包内程序与版本清单的 SHA256 不一致")
                    size = info["size"]
                else:
                    if not direct:
                        stage("github")
                    with cnb_http.open_github_mirror(
                        version, timeout=self_update.HTTP_TIMEOUT,
                        cancel_event=cancel_event, total_timeout=deadline - time.monotonic(),
                    ) as response:
                        size = _copy(response, output, expected=asset["size"] if direct else None,
                                     cancel_event=cancel_event, progress=progress)
                    stage("checksum")
            actual = self_update.sha256_file(target, cancel_event=cancel_event)
            _check(cancel_event)
            if target.stat().st_size != size or actual != expected:
                raise SelfUpdateError("更新程序写入后 SHA256 校验失败，已停止安装")
            return dict(path=str(target), size=size, sha256=actual, checksum_verified=True,
                        checksum_expected=expected, source=source)
        except BaseException:
            target.unlink(missing_ok=True)
            raise
