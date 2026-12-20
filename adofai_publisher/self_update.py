"""应用内更新：下载安装包、校验 SHA256、退出后由独立 helper 替换 exe。

边界说明：

- 本模块不依赖 Qt，下载与 helper 脚本生成都可以离线单测；
- 下载目录固定在系统临时目录，绝不写用户数据目录（``%APPDATA%`` /
  portable 的 ``ADOFAI GO 数据``）；
- 运行中的 onefile exe 被锁，替换只能等进程退出后由独立 PowerShell
  helper 完成：等旧进程退出 → 备份 ``.old`` → 覆盖 → 失败回滚；
- ``ADOFAI_UPDATE_RELEASE_FILE`` 是本地验收开关（见 tools/update_demo.py），
  只有它指向的 Release 里的本地路径才允许直接读文件，正常更新只认 https。
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

import requests

from .config import base_dir

USER_AGENT = "ADOFAI-GO-Update-Downloader"
HTTP_TIMEOUT = (10.0, 60.0)
CHUNK_SIZE = 256 * 1024
DOWNLOAD_DIR_NAME = "ADOFAI GO Update"
RELEASE_FILE_ENV = "ADOFAI_UPDATE_RELEASE_FILE"
INSTALL_TARGET_ENV = "ADOFAI_UPDATE_INSTALL_TARGET"
HELPER_WAIT_SECONDS = 600
MAX_CHECKSUM_BYTES = 64 * 1024

_SHA256_RE = re.compile(r"\b([0-9a-fA-F]{64})\b")
_CHECKSUM_SUFFIXES = (".sha256", ".sha256.txt", ".sha256sum")

ProgressCallback = Callable[[int, int], None]


class SelfUpdateError(RuntimeError):
    """更新下载/安装失败，消息可直接展示给用户。"""


class SelfUpdateCancelled(SelfUpdateError):
    """用户取消下载。"""


# -- 资产挑选 ---------------------------------------------------------------


def pick_exe_asset(assets: Iterable[dict[str, Any]] | None) -> dict[str, Any] | None:
    """选择国内更新清单对应的 ZIP 或 GitHub 的 EXE，忽略普通 ZIP 附件。"""
    candidates: list[dict[str, Any]] = []
    for asset in assets or []:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "")
        url = str(asset.get("url") or "")
        if url and asset.get("source") == "cnb" and name.lower().endswith(".zip"):
            return asset
        if not url or not name.lower().endswith(".exe"):
            continue
        candidates.append(asset)
    if not candidates:
        return None
    for asset in candidates:
        if "adofai" in str(asset.get("name") or "").lower():
            return asset
    return candidates[0]


def find_checksum_asset(
    assets: Iterable[dict[str, Any]] | None,
    exe_asset: dict[str, Any],
) -> dict[str, Any] | None:
    """找与 exe 同名的 ``.sha256`` 资产（兼容大小写与常见后缀）。"""
    exe_name = str(exe_asset.get("name") or "").strip().lower()
    if not exe_name:
        return None
    wanted = {exe_name + suffix for suffix in _CHECKSUM_SUFFIXES}
    for asset in assets or []:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "").strip().lower()
        if name in wanted and str(asset.get("url") or ""):
            return asset
    return None


def parse_checksum(text: str) -> str | None:
    """从 ``<hash>  <filename>`` 一类文本里取出 64 位十六进制摘要。"""
    match = _SHA256_RE.search(text or "")
    return match.group(1).lower() if match else None


def sha256_file(path: str | Path, *, cancel_event: threading.Event | None = None) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise SelfUpdateCancelled("已取消更新包校验")
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def safe_download_name(asset: dict[str, Any]) -> str:
    name = Path(str(asset.get("name") or "")).name.strip()
    if not name.lower().endswith(".exe"):
        name = "ADOFAI_GO_update.exe"
    return name


def download_dir() -> Path:
    """下载与 helper 脚本都放系统临时目录，不碰用户数据目录。"""
    return Path(tempfile.gettempdir()) / DOWNLOAD_DIR_NAME


# -- 下载 -------------------------------------------------------------------


def local_asset_path(asset: dict[str, Any]) -> Path | None:
    """本地验收资产返回路径；正式更新资产返回 None。"""
    if not asset.get("local"):
        return None
    return Path(str(asset.get("url") or ""))


def _http_get(url: str, *, stream: bool, cancel_event=None, total_timeout=None):
    session = None
    scope = None
    from .lookup_transport import TransportCancelled, TransportError

    def close_scope():
        nonlocal scope, session
        if scope is not None:
            closing, scope = scope, None
            closing.__exit__(None, None, None)
        if session is not None:
            closing, session = session, None
            closing.close()

    try:
        get = requests.get
        if cancel_event is not None or total_timeout is not None:
            from .download_transport import download_session
            session = requests.Session()
            scope = download_session(
                session, cancel_event,
                sum(HTTP_TIMEOUT) if total_timeout is None else total_timeout,
            )
            scope.__enter__()
            get = session.get
        response = get(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/octet-stream",
            },
            timeout=HTTP_TIMEOUT,
            stream=stream,
            allow_redirects=True,
        )
    except TransportCancelled:
        close_scope()
        raise SelfUpdateCancelled("下载已取消") from None
    except TransportError as exc:
        close_scope()
        raise SelfUpdateError(str(exc)) from exc
    except requests.Timeout as exc:
        close_scope()
        if cancel_event is not None and cancel_event.is_set():
            raise SelfUpdateCancelled("下载已取消") from None
        raise SelfUpdateError("下载超时，请检查网络后重试") from exc
    except requests.RequestException as exc:
        close_scope()
        if cancel_event is not None and cancel_event.is_set():
            raise SelfUpdateCancelled("下载已取消") from None
        message = str(exc).splitlines()[0][:160]
        raise SelfUpdateError(f"网络不通，无法下载更新包：{message}") from exc
    except BaseException:
        close_scope()
        raise
    if scope is not None:
        original_close = response.close
        original_chunks = response.iter_content

        def chunks(*args, **kwargs):
            try:
                yield from original_chunks(*args, **kwargs)
            except TransportCancelled:
                raise SelfUpdateCancelled("下载已取消") from None
            except (TransportError, requests.RequestException) as exc:
                if cancel_event is not None and cancel_event.is_set():
                    raise SelfUpdateCancelled("下载已取消") from None
                raise SelfUpdateError(f"下载失败：{exc}") from exc

        def close_response():
            try:
                close_scope()
            finally:
                original_close()

        response.close = close_response
        response.iter_content = chunks
    if response.status_code == 403:
        _close_quietly(response)
        raise SelfUpdateError(
            "下载被 GitHub 拒绝（403，可能触发限流），请稍后重试或打开发布页手动下载"
        )
    if response.status_code == 404:
        _close_quietly(response)
        raise SelfUpdateError("下载地址不存在（404），发布可能已被替换，请重新检查更新")
    if response.status_code != 200:
        status = response.status_code
        _close_quietly(response)
        raise SelfUpdateError(f"下载失败：服务器返回 HTTP {status}")
    return response


def _close_quietly(response: Any) -> None:
    close = getattr(response, "close", None)
    if close is not None:
        try:
            close()
        except Exception:  # pragma: no cover - 关闭失败不影响用户提示
            pass


def download_file(
    asset: dict[str, Any],
    dest: str | Path,
    *,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
    total_timeout: float | None = None,
) -> int:
    """把资产下载到 ``dest``（先写 ``.part`` 再原子改名），返回字节数。"""
    url = str(asset.get("url") or "").strip()
    if not url:
        raise SelfUpdateError("更新包下载地址为空")
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    expected_size = max(0, int(asset.get("size") or 0))
    # A concurrent attempt or retained partial never belongs to this attempt.
    descriptor, temporary_path = tempfile.mkstemp(
        prefix=dest.name + ".", suffix=".part", dir=dest.parent,
    )
    os.close(descriptor)
    part = Path(temporary_path)
    received = 0
    handle = None
    response = None
    try:
        if asset.get("local"):
            source = Path(url)
            if not source.is_file():
                raise SelfUpdateError(f"本地测试更新包不存在：{source}")
            handle = source.open("rb")
            expected_size = source.stat().st_size or expected_size
            chunks = iter(lambda: handle.read(CHUNK_SIZE), b"")
            total = expected_size
        elif url.lower().startswith(("http://", "https://")):
            response = _http_get(url, stream=True, cancel_event=cancel_event,
                                 total_timeout=1800.0 if total_timeout is None else total_timeout)
            try:
                length = int(response.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                length = 0
            if length > 0:
                expected_size = length
            total = expected_size
            chunks = response.iter_content(chunk_size=CHUNK_SIZE)
        else:
            raise SelfUpdateError("更新包下载地址无效（仅支持 https 链接）")

        with part.open("wb") as target:
            for chunk in chunks:
                if cancel_event is not None and cancel_event.is_set():
                    raise SelfUpdateCancelled("下载已取消")
                if not chunk:
                    continue
                target.write(chunk)
                received += len(chunk)
                if progress is not None:
                    progress(received, total)
            target.flush()
            os.fsync(target.fileno())
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    finally:
        if handle is not None:
            handle.close()
        if response is not None:
            _close_quietly(response)

    if cancel_event is not None and cancel_event.is_set():
        # 最后一块写完后才点取消，也要按取消处理，不能当成下载完成。
        part.unlink(missing_ok=True)
        raise SelfUpdateCancelled("下载已取消")
    if received <= 0:
        part.unlink(missing_ok=True)
        raise SelfUpdateError("下载到的更新包为空，请重试")
    if expected_size > 0 and received < expected_size:
        part.unlink(missing_ok=True)
        raise SelfUpdateError(
            f"下载不完整（{received}/{expected_size} 字节），请重试"
        )
    try:
        os.replace(part, dest)
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    return received


def fetch_checksum(
    asset: dict[str, Any], *, cancel_event=None, total_timeout: float | None = None,
) -> str:
    """读取 SHA256 资产并解析出摘要；格式不对时报错。"""
    from .lookup_transport import TransportCancelled, TransportError
    url = str(asset.get("url") or "").strip()
    if not url:
        raise SelfUpdateError("SHA256 校验文件地址为空")
    deadline = time.monotonic() + (sum(HTTP_TIMEOUT) if total_timeout is None else total_timeout)

    def check_budget():
        if cancel_event is not None and cancel_event.is_set():
            raise SelfUpdateCancelled("下载已取消")
        if time.monotonic() >= deadline:
            raise SelfUpdateError("SHA256 校验文件请求超过总时间限制")

    def read_body(chunks):
        body = bytearray()
        for chunk in chunks:
            check_budget()
            if len(body) + len(chunk) > MAX_CHECKSUM_BYTES:
                raise SelfUpdateError("SHA256 校验文件过大，已拒绝解析")
            body.extend(chunk)
        check_budget()
        return body.decode("utf-8", errors="replace")

    check_budget()
    if asset.get("local"):
        path = Path(url)
        if not path.is_file():
            raise SelfUpdateError(f"SHA256 校验文件不存在：{path}")
        if path.stat().st_size > MAX_CHECKSUM_BYTES:
            raise SelfUpdateError("SHA256 校验文件过大，已拒绝解析")
        with path.open("rb") as source:
            text = read_body(iter(lambda: source.read(8192), b""))
    elif url.lower().startswith(("http://", "https://")):
        response = _http_get(url, stream=True, cancel_event=cancel_event,
                             total_timeout=max(.001, deadline - time.monotonic()))
        try:
            check_budget()
            try:
                length = int(response.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                length = 0
            if length > MAX_CHECKSUM_BYTES:
                raise SelfUpdateError("SHA256 校验文件过大，已拒绝解析")
            read1 = getattr(getattr(response, "raw", None), "read1", None)
            # read1 returns available decoded bytes instead of waiting to fill
            # a fixed chunk. Even cap+1 bytes followed by a stall is rejected.
            if callable(read1):
                chunks = iter(lambda: read1(8192, decode_content=True), b"")
            else:
                chunks = response.iter_content(chunk_size=8192)
            text = read_body(chunks)
        except TransportCancelled:
            raise SelfUpdateCancelled("下载已取消") from None
        except (TransportError, requests.RequestException) as exc:
            if cancel_event is not None and cancel_event.is_set():
                raise SelfUpdateCancelled("下载已取消") from None
            raise SelfUpdateError(f"SHA256 校验文件读取失败：{exc}") from exc
        finally:
            _close_quietly(response)
    else:
        raise SelfUpdateError("SHA256 校验文件地址无效")
    digest = parse_checksum(text)
    if digest is None:
        raise SelfUpdateError("SHA256 校验文件格式不正确，缺少 64 位摘要")
    return digest


def download_release_update(
    exe_asset: dict[str, Any],
    checksum_asset: dict[str, Any] | None,
    *,
    dest_dir: str | Path | None = None,
    progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
    on_stage: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """下载并返回供界面和替换助手使用的 EXE。国内 ZIP 路径必须通过双重校验。

    - 传统 EXE 渠道缺少校验文件时，``checksum_verified`` 为 False（界面警告）；
    - 校验不通过：删除下载文件并抛 ``SelfUpdateError``。
    """
    if exe_asset.get("source") in ("cnb", "official-github"):
        from .cnb_update import download
        return download(exe_asset, dest_dir=dest_dir, progress=progress,
                        cancel_event=cancel_event, on_stage=on_stage)
    folder = Path(dest_dir) if dest_dir is not None else download_dir()
    folder.mkdir(parents=True, exist_ok=True)
    if dest_dir is None:
        # Release 常复用同一个文件名；新下载失败不能覆盖/删除保留包。
        folder = Path(tempfile.mkdtemp(prefix="package-", dir=folder))
    dest = folder / safe_download_name(exe_asset)
    if on_stage is not None:
        on_stage("download")
    size = download_file(
        exe_asset,
        dest,
        progress=progress,
        cancel_event=cancel_event,
    )
    try:
        actual = sha256_file(dest, cancel_event=cancel_event)
        if cancel_event is not None and cancel_event.is_set():
            raise SelfUpdateCancelled("下载已取消")
        result: dict[str, Any] = {
            "path": str(dest),
            "size": size,
            "sha256": actual,
            "checksum_verified": False,
            "checksum_expected": "",
        }
        if checksum_asset is not None:
            if on_stage is not None:
                on_stage("checksum")
            expected = fetch_checksum(checksum_asset, cancel_event=cancel_event)
            if cancel_event is not None and cancel_event.is_set():
                raise SelfUpdateCancelled("下载已取消")
            if expected != actual:
                raise SelfUpdateError(
                    "SHA256 校验失败，安装包可能不完整或被篡改，已删除下载文件"
                )
            result["checksum_verified"] = True
            result["checksum_expected"] = expected
        # Cancellation before success is published is a cancellation even when
        # there is no sidecar or it arrived while the checksum request blocked.
        if cancel_event is not None and cancel_event.is_set():
            raise SelfUpdateCancelled("下载已取消")
        return result
    except SelfUpdateError:
        # 只清理本次下载；校验失败或取消不影响其他目录的保留更新包。
        dest.unlink(missing_ok=True)
        raise


# -- 退出后替换 -------------------------------------------------------------


def install_target() -> Path | None:
    """返回要替换的 exe；源码运行且没有显式测试目标时返回 None。

    ``ADOFAI_UPDATE_INSTALL_TARGET`` 只在非冻结（源码）模式生效，
    打包版永远替换自己，避免环境变量被滥用。数据目录内的路径一律拒绝。
    """
    if getattr(sys, "frozen", False):
        target = Path(sys.executable)
    else:
        raw = os.environ.get(INSTALL_TARGET_ENV, "").strip()
        if not raw:
            return None
        target = Path(raw)
    try:
        target = target.resolve()
    except OSError:
        return None
    try:
        data_root = base_dir().resolve()
    except OSError:
        data_root = None
    if data_root is not None and (target == data_root or data_root in target.parents):
        logging.getLogger("adofai").warning(
            "拒绝把更新安装到数据目录：%s", target
        )
        return None
    return target


INSTALL_SCRIPT = r"""param(
    [Parameter(Mandatory=$true)][int]$ParentPid,
    [Parameter(Mandatory=$true)][string]$TargetPath,
    [Parameter(Mandatory=$true)][string]$NewPath,
    [string]$ExpectedSha256 = "",
    [Parameter(Mandatory=$true)][string]$LogPath,
    [ValidateRange(1, 3600)][int]$WaitSeconds = 600,
    [ValidateRange(0, 300)][int]$UnlockSeconds = 60,
    [string]$HandoffPath = ""
)
$ErrorActionPreference = 'Stop'

function Write-UpdateLog([string]$message) {
    try {
        $line = "{0} {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $message
        Add-Content -LiteralPath $LogPath -Value $line -Encoding UTF8
    } catch { }
}

function Test-FileLocked([string]$path) {
    if (-not (Test-Path -LiteralPath $path)) { return $false }
    try {
        $stream = [System.IO.File]::Open(
            $path,
            [System.IO.FileMode]::Open,
            [System.IO.FileAccess]::ReadWrite,
            [System.IO.FileShare]::None
        )
        $stream.Close()
        return $false
    } catch {
        return $true
    }
}

# 用 .NET 直接算 SHA256：部分机器（含 GitHub Actions runner）的
# PowerShell 缺少 Get-FileHash 命令（模块未自动加载），不能用它。
function Get-Sha256Hex([string]$path) {
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $stream = [System.IO.File]::OpenRead($path)
        try {
            $bytes = $sha.ComputeHash($stream)
        } finally {
            $stream.Dispose()
        }
    } finally {
        $sha.Dispose()
    }
    return ([System.BitConverter]::ToString($bytes)).Replace("-", "").ToLowerInvariant()
}

$clock = [System.Diagnostics.Stopwatch]::StartNew()
$handoff = $null
$gate = $null
$reopen = $null
$gateOwned = $false
# Becomes true only for the helper that actually owns the install gate; a
# losing duplicate helper must never publish over the owner's result.
$canPublish = $false
$parent = $null
$bootloader = $null
$phase = 'helper-entered'
$rollback = 'not-needed'
# Monotonic in-process watermark: canonical + fallback files can change while
# Get-KnownRevision scans, so a revision this helper already persisted must
# never be forgotten (e.g. complete fallback promoted/deleted mid-scan).
$script:resultRevision = 0

function Write-Phase([string]$phase) {
    $script:phase = $phase
    Write-UpdateLog ("phase={0} elapsed_ms={1} helper_pid={2}" -f $phase, $clock.ElapsedMilliseconds, $PID)
}
function Open-VerifiedProcess($identity) {
    $process = $null
    try {
        try { $process = [Diagnostics.Process]::GetProcessById([int]$identity.pid) }
        catch [ArgumentException] { return $null }
        $null = $process.Handle
        $created = $process.StartTime.ToUniversalTime().ToFileTimeUtc().ToString()
        $image = $process.MainModule.FileName
        if ($created -ne $identity.created -or -not [String]::Equals(
            [IO.Path]::GetFullPath($image), [IO.Path]::GetFullPath($identity.image),
            [StringComparison]::OrdinalIgnoreCase)) {
            throw 'process identity mismatch; no files replaced'
        }
        Write-UpdateLog ("verified-process pid={0} created={1} image={2}" -f $identity.pid, $created, $image)
        return $process
    } catch {
        if ($null -ne $process) { $process.Dispose() }
        throw
    }
}
function Close-Coordination {
    if ($gateOwned) { $gate.ReleaseMutex(); $script:gateOwned = $false }
    # Keep the event alive until AFTER release. A launch signals then rechecks
    # the gate; either it proceeds itself or this helper observes its request.
    $requested = $null -ne $reopen -and $reopen.WaitOne(0)
    if ($null -ne $gate) { $gate.Dispose() }
    if ($null -ne $reopen) { $reopen.Dispose() }
    if ($null -ne $parent) { $parent.Dispose() }
    if ($null -ne $bootloader) { $bootloader.Dispose() }
    return $requested
}
function Read-SharedText([string]$path) {
    # A fallback read happens when another writer holds the result lock, so it
    # must not deny that writer's atomic replace. FILE_SHARE_DELETE is required
    # for MoveFileEx/ReplaceFile to succeed while this handle is open.
    $share = [IO.FileShare]::ReadWrite -bor [IO.FileShare]::Delete
    $stream = [IO.File]::Open($path, [IO.FileMode]::Open, [IO.FileAccess]::Read, $share)
    try {
        $reader = [IO.StreamReader]::new($stream, [Text.Encoding]::UTF8, $true)
        try { return $reader.ReadToEnd() } finally { $reader.Dispose() }
    } finally { $stream.Dispose() }
}
function Get-KnownRevision([string]$State = '') {
    # Revisions must account for fallbacks that have not been promoted yet;
    # otherwise two successive fallback writes both get the same number and a
    # newer restart-failed can be ignored as equal to a promoted complete.
    # The in-process watermark also survives a promotion that deletes a
    # fallback between the canonical read and the directory scan below.
    $max = [int]$script:resultRevision
    try {
        if ([IO.File]::Exists($handoff.result)) {
            $current = Read-SharedText $handoff.result | ConvertFrom-Json
            if ($current.transaction -eq $handoff.transaction) {
                $max = [Math]::Max($max, [int]$current.revision)
            }
        }
    } catch { }
    # Test-only deterministic seam for the promotion-window race: pause after
    # the canonical read, before the fallback scan. Unset in production.
    if ($State -eq 'restart-failed' -and $env:ADOFAI_UPDATE_REVISION_HOOK) {
        $hookDir = $env:ADOFAI_UPDATE_REVISION_HOOK
        [IO.File]::WriteAllText((Join-Path $hookDir 'entered'), [string]$PID)
        $hookDeadline = [DateTime]::UtcNow.AddSeconds(15)
        while (-not [IO.File]::Exists((Join-Path $hookDir 'release'))) {
            if ([DateTime]::UtcNow -ge $hookDeadline) { break }
            Start-Sleep -Milliseconds 20
        }
    }
    try {
        $dir = [IO.Path]::GetDirectoryName($handoff.result)
        $leaf = [IO.Path]::GetFileName($handoff.result)
        foreach ($path in [IO.Directory]::GetFiles($dir, "$leaf.helper-*.json")) {
            try {
                $record = Read-SharedText $path | ConvertFrom-Json
                if ($record.transaction -eq $handoff.transaction -and [int]$record.revision -gt $max) {
                    $max = [int]$record.revision
                }
            } catch { }
        }
    } catch { }
    return $max
}
function Write-FallbackResult([string]$state, [string]$message) {
    # The shared result lock was unavailable. Keep a transaction-scoped
    # terminal record that readers only adopt while the pointer still names
    # this transaction, so a stale or aborted helper can never change the
    # displayed outcome through this path.
    if ($null -eq $handoff) { return $false }
    if (-not $canPublish) { return $false }
    if ($state -notin @('complete', 'failed', 'restart-failed')) { return $false }
    if ($handoff.abort -and [IO.File]::Exists($handoff.abort)) { return $false }
    $pointerPath = Join-Path ([IO.Path]::GetDirectoryName($handoff.result)) 'update-install-current.json'
    # A fresh immutable path per write: a reader that already selected an older
    # record can never delete a newer write that landed at the same path.
    $fallbackPath = "$($handoff.result).helper-$PID-$([Guid]::NewGuid().ToString('N')).json"
    try {
        if (-not [IO.File]::Exists($pointerPath)) { return $false }
        $pointer = Read-SharedText $pointerPath | ConvertFrom-Json
        if ($pointer.transaction -ne $handoff.transaction) { return $false }
        $existingRevision = Get-KnownRevision $state
        $record = @{ transaction=$handoff.transaction; state=$state; message=$message; log=$LogPath; acknowledged=$false;
            phase=$phase; elapsed_ms=$clock.ElapsedMilliseconds; helper_pid=$PID; rollback=$rollback;
            target=$TargetPath; package=$NewPath; package_retained=[IO.File]::Exists($NewPath);
            revision=($existingRevision + 1) }
        $temp = "$fallbackPath.tmp"
        [IO.File]::WriteAllText($temp, ($record | ConvertTo-Json -Compress), [Text.UTF8Encoding]::new($false))
        # Best-effort re-check; readers repeat the authoritative validation
        # under the lock, so a race here cannot misattribute a result.
        if ($handoff.abort -and [IO.File]::Exists($handoff.abort)) { [IO.File]::Delete($temp); return $false }
        $pointer = Read-SharedText $pointerPath | ConvertFrom-Json
        if ($pointer.transaction -ne $handoff.transaction) { [IO.File]::Delete($temp); return $false }
        Move-Item -LiteralPath $temp -Destination $fallbackPath -Force
        $script:resultRevision = [Math]::Max([int]$script:resultRevision, [int]$record.revision)
        Write-UpdateLog ('result lock unavailable; terminal result kept as fallback: ' + $state)
        return $true
    } catch {
        Write-UpdateLog ('fallback result publication failed: ' + $_.Exception.Message)
        return $false
    }
}
function Write-Result([string]$state, [string]$message) {
    if ($null -eq $handoff) { return $true }
    # Only the helper that took the install gate may publish. A second helper
    # failing that gate must not overwrite the owning helper's later result.
    if (-not $canPublish) { return $false }
    # Serialize ownership check and result publication with GUI failure/new
    # transaction publication and startup acknowledgement. Abort alone is not
    # a CAS: it may be created after a check but before the replace.
    $lockPath = $handoff.result + '.lock'
    $lock = $null
    $lockDeadline = [DateTime]::UtcNow.AddSeconds(5)
    try {
        while ($null -eq $lock) {
            try {
                $lock = [IO.File]::Open($lockPath, [IO.FileMode]::OpenOrCreate,
                    [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
            } catch {
                if ([DateTime]::UtcNow -ge $lockDeadline) {
                    Write-UpdateLog 'result lock unavailable; writing durable fallback'
                    $null = Write-FallbackResult $state $message
                    return $false
                }
                Start-Sleep -Milliseconds 20
            }
        }
        if ($handoff.abort -and [IO.File]::Exists($handoff.abort)) { return $false }
        $pointerPath = Join-Path ([IO.Path]::GetDirectoryName($handoff.result)) 'update-install-current.json'
        if (-not [IO.File]::Exists($pointerPath)) { return $false }
        $pointer = [IO.File]::ReadAllText($pointerPath) | ConvertFrom-Json
        if ($pointer.transaction -ne $handoff.transaction) { return $false }
        $existingRevision = Get-KnownRevision $state
        $record = @{ transaction=$handoff.transaction; state=$state; message=$message; log=$LogPath; acknowledged=$false;
            phase=$phase; elapsed_ms=$clock.ElapsedMilliseconds; helper_pid=$PID; rollback=$rollback;
            target=$TargetPath; package=$NewPath; package_retained=[IO.File]::Exists($NewPath);
            revision=($existingRevision + 1) }
        $temp = "$($handoff.result).$PID.tmp"
        [IO.File]::WriteAllText($temp, ($record | ConvertTo-Json -Compress), [Text.UTF8Encoding]::new($false))
        if ($handoff.abort -and [IO.File]::Exists($handoff.abort)) { [IO.File]::Delete($temp); return $false }
        $pointer = [IO.File]::ReadAllText($pointerPath) | ConvertFrom-Json
        if ($pointer.transaction -ne $handoff.transaction) { [IO.File]::Delete($temp); return $false }
        # Test-only deterministic seam: pause here (inside the lock, after all
        # ownership checks) so an automated race test can prove a concurrent
        # failure/retry cannot interleave before this move. Unset in production.
        if ($env:ADOFAI_UPDATE_RESULT_HOOK) {
            $hookDir = $env:ADOFAI_UPDATE_RESULT_HOOK
            [IO.File]::WriteAllText((Join-Path $hookDir 'entered'), [string]$PID)
            $hookDeadline = [DateTime]::UtcNow.AddSeconds(15)
            while (-not [IO.File]::Exists((Join-Path $hookDir 'release'))) {
                if ([DateTime]::UtcNow -ge $hookDeadline) { break }
                Start-Sleep -Milliseconds 20
            }
        }
        Move-Item -LiteralPath $temp -Destination $handoff.result -Force
        $script:resultRevision = [Math]::Max([int]$script:resultRevision, [int]$record.revision)
        try {
            $dir = [IO.Path]::GetDirectoryName($handoff.result)
            $leaf = [IO.Path]::GetFileName($handoff.result)
            $prefix = "$leaf.helper-$PID-"
            foreach ($path in [IO.Directory]::GetFiles($dir, "$leaf.helper-*.json")) {
                if ([IO.Path]::GetFileName($path).StartsWith($prefix, [StringComparison]::Ordinal)) {
                    try { [IO.File]::Delete($path) } catch { }
                }
            }
        } catch { Write-UpdateLog 'could not remove own fallback results' }
        return $true
    } catch {
        Write-UpdateLog ('result publication failed: ' + $_.Exception.Message)
        $null = Write-FallbackResult $state $message
        return $false
    } finally {
        if ($null -ne $lock) { $lock.Dispose() }
    }
}
function Stop-Install([int]$code, [string]$message) {
    Write-UpdateLog $message
    if ($null -ne $handoff) {
        try { $null = Write-Result 'failed' $message } catch { Write-UpdateLog 'could not persist installation result' }
    }
    $null = Close-Coordination
    exit $code
}
Write-Phase 'helper-entered'
# Retain verified process HANDLES before acknowledging readiness; never wait
# on reusable PIDs. Source-only legacy tests without a handoff retain a handle.
try {
    if ($HandoffPath -ne '') {
        $handoff = [IO.File]::ReadAllText($HandoffPath) | ConvertFrom-Json
        if ($handoff.abort -and [IO.File]::Exists($handoff.abort)) { Stop-Install 6 'handoff aborted before helper startup' }
        if ([int]$handoff.parent.pid -ne $ParentPid) { throw 'parent PID does not match handoff' }
        $parent = Open-VerifiedProcess $handoff.parent
        if ($null -ne $handoff.bootloader) {
            $bootloader = Open-VerifiedProcess $handoff.bootloader
        }
        $gate = [Threading.Mutex]::OpenExisting($handoff.gate)
        try { $gateOwned = $gate.WaitOne(0) } catch [Threading.AbandonedMutexException] { $gateOwned = $true }
        if (-not $gateOwned) { Stop-Install 5 'another installation is already in progress; abort' }
        $canPublish = $true
        $reopen = [Threading.EventWaitHandle]::OpenExisting($handoff.reopen)
        if ($null -eq $parent) { Stop-Install 6 'parent exited before handoff acknowledgement; abort' }
        $null = Write-Result 'waiting-for-exit' '安装助手已接管，等待应用退出'
        $notice = @{ transaction=$handoff.transaction; pid=$PID } | ConvertTo-Json -Compress
        [IO.File]::WriteAllText($handoff.ready, $notice, [Text.UTF8Encoding]::new($false))
        Write-Phase 'ready'
        $commitDeadline = [DateTime]::UtcNow.AddSeconds(20)
        while (-not [IO.File]::Exists($handoff.commit)) {
            if ($handoff.abort -and [IO.File]::Exists($handoff.abort)) {
                Stop-Install 6 'handoff aborted; no files replaced'
            }
            # The GUI commits before exiting. It can do both after the loop's
            # probe, so re-read commit after observing exit/deadline before
            # rejecting a legitimate handoff. The transaction is checked below.
            if (([DateTime]::UtcNow -ge $commitDeadline -or $parent.HasExited) -and
                -not [IO.File]::Exists($handoff.commit)) {
                Stop-Install 6 'handoff was not committed; no files replaced'
            }
            Start-Sleep -Milliseconds 25
        }
        if ($handoff.abort -and [IO.File]::Exists($handoff.abort)) {
            Stop-Install 6 'handoff aborted; no files replaced'
        }
        if ([IO.File]::ReadAllText($handoff.commit) -ne $handoff.transaction) {
            Stop-Install 6 'invalid handoff commit; abort'
        }
        Write-Phase 'commit-received'
    } else {
        try {
            $parent = [Diagnostics.Process]::GetProcessById($ParentPid)
            $null = $parent.Handle
        } catch [ArgumentException] { $parent = $null }
    }
    $exitClock = [Diagnostics.Stopwatch]::StartNew()
    if ($null -ne $parent -and -not $parent.WaitForExit($WaitSeconds * 1000)) {
        Stop-Install 2 "parent process still running after $WaitSeconds seconds; abort"
    }
    Write-Phase 'parent-exited'
    if ($null -ne $bootloader) {
        $remaining = [Math]::Max(0, $WaitSeconds * 1000 - $exitClock.ElapsedMilliseconds)
        if (-not $bootloader.WaitForExit([int]$remaining)) {
            Stop-Install 2 'verified onefile bootloader still running; no files replaced'
        }
        Write-Phase 'bootloader-exited'
    }
} catch { Stop-Install 6 ("handoff failed: " + $_.Exception.Message) }

# File locking has an independent bounded wait. Do not infer the lock owner.
Write-Phase 'waiting-for-target-unlock'
$unlockDeadline = (Get-Date).AddSeconds($UnlockSeconds)
while ((Test-FileLocked $TargetPath) -and ((Get-Date) -lt $unlockDeadline)) {
    Start-Sleep -Milliseconds 500
}
if (Test-FileLocked $TargetPath) {
    Stop-Install 3 'target executable is still locked (another old instance, pre-entry bootloader or external file user); close it and retry; no replacement performed'
}
Write-Phase 'target-unlocked'
if (-not (Test-Path -LiteralPath $NewPath)) {
    Stop-Install 4 'downloaded update file is missing; abort'
}

$backupPath = "$TargetPath.old"
$stagePath = Join-Path ([IO.Path]::GetDirectoryName($TargetPath)) ('.adofai-update-' + [Guid]::NewGuid().ToString('N') + '.tmp')
$hadBackup = $false
$replaced = $false
try {
    if (Test-Path -LiteralPath $TargetPath) {
        Copy-Item -LiteralPath $TargetPath -Destination $backupPath -Force
        $backupSha256 = Get-Sha256Hex $backupPath
        $hadBackup = $true
        Write-UpdateLog "backup written: $backupPath"
        Write-Phase 'backup-created'
    }
    Copy-Item -LiteralPath $NewPath -Destination $stagePath
    if ($ExpectedSha256 -ne '' -and (Get-Sha256Hex $stagePath) -ne $ExpectedSha256.ToLowerInvariant()) {
        throw 'sha256 mismatch in staged package'
    }
    Write-Phase 'staged-hash-verified'
    # Never overwrite a running image in-place after a racy unlock probe. A
    # same-directory atomic replace either installs the whole file or fails.
    if ($hadBackup) { [IO.File]::Replace($stagePath, $TargetPath, [NullString]::Value) }
    else { [IO.File]::Move($stagePath, $TargetPath) }
    $replaced = $true
    Write-Phase 'target-replaced'
    if ($ExpectedSha256 -ne '') {
        $actual = Get-Sha256Hex $TargetPath
        if ($actual -ne $ExpectedSha256.ToLowerInvariant()) { throw 'sha256 mismatch after copy' }
    }
    Write-Phase 'installed-hash-verified'
    try { Remove-Item -LiteralPath $NewPath -Force -ErrorAction Stop } catch { Write-UpdateLog 'installed; could not remove downloaded package' }
} catch {
    $failure = "install failed: " + $_.Exception.GetType().FullName + ': ' + $_.Exception.Message
    Write-UpdateLog $failure
    if ($hadBackup -and $replaced) {
        try {
            Copy-Item -LiteralPath $backupPath -Destination $stagePath -Force
            [IO.File]::Replace($stagePath, $TargetPath, [NullString]::Value)
            if ((Get-Sha256Hex $TargetPath) -ne $backupSha256) { throw 'restored file hash mismatch' }
            $rollback = 'complete'
            $failure += '; rollback completed; original file restored'
            Write-UpdateLog 'rollback completed'
            Write-Phase 'rollback-completed'
        } catch {
            $rollback = 'failed'
            $failure += '; rollback failed: ' + $_.Exception.Message
            Write-Phase 'rollback-failed'
        }
    }
    Stop-Install 1 $failure
} finally {
    if ([IO.File]::Exists($stagePath)) {
        try { [IO.File]::Delete($stagePath) } catch { Write-UpdateLog 'could not remove owned staging file' }
    }
}
Write-UpdateLog 'update installed successfully'
Write-Phase 'complete'
try { $null = Write-Result 'complete' '更新安装成功，可重新打开程序' } catch { Write-UpdateLog 'could not persist successful result' }
$shouldReopen = Close-Coordination
if ($shouldReopen -and $handoff.restart -ne '') {
    try { Start-Process -FilePath $handoff.restart; Write-Phase 'restart-requested' }
    catch {
        Write-Phase 'restart-failed'
        Write-UpdateLog ('restart failed: ' + $_.Exception.Message)
        try { $null = Write-Result 'restart-failed' ('更新已安装，但重新打开失败，请手动打开程序：' + $_.Exception.Message) } catch { }
    }
}
exit 0
"""


def build_install_script() -> str:
    return INSTALL_SCRIPT


def _powershell_path() -> str:
    root = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
    candidate = (
        Path(root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    )
    return str(candidate) if candidate.is_file() else "powershell.exe"


def launch_install_helper(
    target: str | Path,
    new_file: str | Path,
    expected_sha256: str = "",
    *,
    parent_pid: int | None = None,
    wait_seconds: int = HELPER_WAIT_SECONDS,
    unlock_seconds: int = 60,
    log_path: str | Path | None = None,
    handoff: dict[str, Any] | None = None,
    process_out: list | None = None,
) -> Path:
    """启动独立 PowerShell helper，等当前进程退出后替换 exe。

    返回脚本路径，便于日志排查；helper 完全脱离本进程，窗口关闭不受影响。
    """
    if sys.platform != "win32":
        raise SelfUpdateError("自动替换仅支持 Windows")
    target = Path(target)
    new_file = Path(new_file)
    if not new_file.is_file():
        raise SelfUpdateError("更新包不存在，无法启动替换")
    folder = download_dir()
    folder.mkdir(parents=True, exist_ok=True)
    import uuid
    stamp = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:12]
    script = folder / f"install-update-{stamp}.ps1"
    script.write_text(build_install_script(), encoding="utf-8-sig", newline="\r\n")
    log = Path(log_path) if log_path is not None else folder / f"install-update-{stamp}.log"
    args = [
        _powershell_path(),
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script),
        "-ParentPid",
        str(int(parent_pid if parent_pid is not None else os.getpid())),
        "-TargetPath",
        str(target),
        "-NewPath",
        str(new_file),
        "-ExpectedSha256",
        str(expected_sha256 or ""),
        "-LogPath",
        str(log),
        "-WaitSeconds",
        str(int(wait_seconds)),
        "-UnlockSeconds",
        str(int(unlock_seconds)),
    ]
    if handoff:
        request = script.with_suffix(".json")
        import json
        request.write_text(json.dumps(handoff), encoding="utf-8-sig")
        args.extend(["-HandoffPath", str(request)])
    logging.getLogger(__name__).info("update phase=script-written script=%s parent_pid=%s", script, parent_pid or os.getpid())
    creationflags = 0
    if os.name == "nt":
        # CREATE_NO_WINDOW：不弹窗。不要加 DETACHED_PROCESS——PowerShell 5.1
        # 在完全没有控制台时会直接退出（返回 0 但脚本不执行），helper 就失效了。
        # 子进程本身不随父进程退出，窗口关闭后仍会继续等待并替换。
        creationflags = 0x08000000
    from .child_process import clean_child_env, clean_dll_search_path
    env = clean_child_env()
    # The independent helper/restart must not inherit onefile's process level
    # or unpack-directory identity. Its DLL search path is cleaned as for OBS.
    for key in list(env):
        if key.startswith("_PYI_"):
            env.pop(key)
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    with clean_dll_search_path():
        logging.getLogger(__name__).info("update phase=popen-start script=%s", script)
        popen_started = time.monotonic()
        process = subprocess.Popen(
            args,
            close_fds=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
            env=env,
        )
        popen_elapsed_ms = (time.monotonic() - popen_started) * 1000
    logging.getLogger(__name__).info(
        "update phase=popen-returned script=%s popen_elapsed_ms=%.1f",
        script, popen_elapsed_ms,
    )
    if process_out is not None:
        process_out.append(process)
    return script


def release_asset_local_path(base: str | Path, raw_url: str) -> Path | None:
    """把本地 Release 里的相对路径 / file:// URL 解析成绝对路径。"""
    text = (raw_url or "").strip()
    if not text:
        return None
    lowered = text.lower()
    if lowered.startswith("file://"):
        parsed = urlparse(text)
        path = Path(url2pathname(unquote(parsed.path)))
    elif lowered.startswith(("http://", "https://")):
        return None
    else:
        path = Path(text)
    if not path.is_absolute():
        path = Path(base) / path
    try:
        return path.resolve()
    except OSError:
        return path
