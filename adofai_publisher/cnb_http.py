"""CNB 公开更新源的无凭据传输。"""
from __future__ import annotations

from contextlib import contextmanager, ExitStack
from collections.abc import Iterator
import re
import time
from urllib.parse import urlsplit

import requests

from .cnb_manifest import package_url, validate_version
from .self_update import SelfUpdateCancelled, SelfUpdateError


MANIFEST_URL = "https://cnb.cool/DeanClock/ADOFAI-GO/-/git/raw/main/update.json"
_ASSET_HOST = "asset.cnb.cool"
_GITHUB_HOSTS = ("release-assets.githubusercontent.com", "objects.githubusercontent.com")
_REDIRECT_STATUSES = frozenset((302, 307))
_MAX_ASSET_URL_LENGTH = 8192

_INVALID_SOURCE = "更新地址无效，已拒绝访问"
_INVALID_REDIRECT = "更新服务返回了不受信任的跳转，已停止访问"
_NETWORK_FAILURE = "无法连接更新服务，请检查网络后重试"


class CnbUnavailable(SelfUpdateError):
    """仅传输不可用时可换源。地址或内容校验失败必须停止。"""


def _valid_percent_escapes(value: str) -> bool:
    index = 0
    while True:
        index = value.find("%", index)
        if index < 0:
            return True
        escape = value[index + 1:index + 3]
        if len(escape) != 2 or any(char not in "0123456789abcdefABCDEF" for char in escape):
            return False
        index += 3


def _source_kind(url: str) -> str | None:
    if not isinstance(url, str):
        return None
    if url == MANIFEST_URL:
        return "manifest"
    match = re.search(r"/v([0-9.]+)/[^/]+\Z", url)
    if match:
        try:
            if url == package_url(match[1]):
                return "attachment"
        except ValueError:
            return None
    return None


def _asset_location(response: requests.Response, hosts: tuple[str, ...]) -> str | None:
    headers = getattr(response, "headers", None)
    if headers is None or not hasattr(headers, "items"):
        return None
    location = None
    for name, value in headers.items():
        if str(name).lower() == "location":
            if location is not None:
                return None
            location = value
    if not isinstance(location, str) or not location:
        return None
    if len(location) > _MAX_ASSET_URL_LENGTH or not location.startswith("https://"):
        return None
    if any(ord(char) <= 0x20 or ord(char) >= 0x7F or char == "\\" for char in location):
        return None
    if not _valid_percent_escapes(location):
        return None
    try:
        parsed = urlsplit(location)
        port = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme != "https"
        or parsed.netloc not in hosts
        or parsed.hostname not in hosts
        or parsed.username is not None
        or parsed.password is not None
        or port is not None
        or parsed.fragment
        or "#" in location
        or not parsed.path.startswith("/")
    ):
        return None
    return location


def _status_message(status: object) -> str:
    if status == 403:
        return "更新服务拒绝访问，请稍后重试"
    if status == 404:
        return "更新文件不存在或尚未发布"
    if status == 429:
        return "更新服务请求过于频繁，请稍后重试"
    if isinstance(status, int) and 300 <= status < 400:
        return _INVALID_REDIRECT
    if isinstance(status, int) and 500 <= status < 600:
        return "更新服务暂时不可用，请稍后重试"
    return "更新请求未成功，请稍后重试"


def _new_anonymous_session() -> requests.Session:
    session = requests.Session()
    session.trust_env = False
    session.auth = None
    session.proxies = {}
    session.max_redirects = 0
    # requests 在 allow_redirects=False 时仍会构造 response.next 并读取跳转正文。
    # 完全接管跳转，避免 max_redirects=0 让合法的首跳触发 TooManyRedirects。
    session.get_redirect_target = lambda response: None
    cookies = getattr(session, "cookies", None)
    if cookies is not None:
        cookies.clear()
    return session


def _close_quietly(response: object | None, session: object | None) -> None:
    for resource in (response, session):
        if resource is not None:
            try:
                resource.close()
            except Exception:
                pass


def open_public(url: str, *, timeout: object, cancel_event=None,
                total_timeout: float | None = None):
    """打开严格白名单内的 CNB 公开资源，仅将最终 200 响应交给调用方。"""
    kind = _source_kind(url)
    if kind is None:
        raise SelfUpdateError(_INVALID_SOURCE)
    return _open_checked(url, (_ASSET_HOST,) if kind == "attachment" else (),
                         timeout, cancel_event, total_timeout)


def github_exe_url(version: str) -> str:
    validate_version(version)
    return ("https://github.com/DeanClock/ADOFAI-GO/releases/download/"
            f"v{version}/ADOFAI-GO-v{version}.exe")


def open_github_mirror(version: str, *, timeout, cancel_event, total_timeout, checksum=False):
    """只允许同版官方 EXE 和校验文件，绝不使用清单提供的任意 URL。"""
    url = github_exe_url(version) + (".sha256" if checksum else "")
    return _open_checked(url, _GITHUB_HOSTS, timeout, cancel_event, total_timeout)


@contextmanager
def _open_checked(url, hosts, timeout, cancel_event, total_timeout) -> Iterator[requests.Response]:
    if cancel_event is not None and total_timeout is None:
        total_timeout = 1800
    deadline = time.monotonic() + total_timeout if total_timeout is not None else None
    for hop in range(2):
        if cancel_event is not None and cancel_event.is_set():
            raise SelfUpdateCancelled("下载已取消")
        with ExitStack() as stack:
            try:
                session = _new_anonymous_session()
                stack.callback(_close_quietly, None, session)
                if deadline is not None:
                    from .download_transport import download_session
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise CnbUnavailable("下载超时")
                    stack.enter_context(download_session(session, cancel_event, remaining))
                response = session.get(url, timeout=timeout, stream=True, allow_redirects=False)
                stack.callback(_close_quietly, response, None)
            except SelfUpdateError:
                raise
            except Exception:
                if cancel_event is not None and cancel_event.is_set():
                    raise SelfUpdateCancelled("下载已取消") from None
                raise CnbUnavailable(_NETWORK_FAILURE) from None
            status = response.status_code
            if cancel_event is not None and cancel_event.is_set():
                raise SelfUpdateCancelled("下载已取消")
            if status == 200:
                yield response
                return
            if 300 <= status < 400:
                if hop == 0 and hosts and status in _REDIRECT_STATUSES:
                    target = _asset_location(response, hosts)
                    if target is not None:
                        url = target
                        continue
                raise SelfUpdateError(_INVALID_REDIRECT)
            if status in (401, 403, 404, 408, 410, 429) or 500 <= status < 600:
                raise CnbUnavailable(_status_message(status))
            raise SelfUpdateError(_status_message(status))
