from __future__ import annotations

import os
import re
import shutil
import time
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import urlparse

import requests

from .lookup_transport import TransportCancelled, TransportError

from .archive_extract import (
    ARCHIVE_SUFFIXES,
    is_package_file,
    MAX_ARCHIVE_BYTES,
    ArchiveDestinationConflict,
    ArchiveExtractionCancelled,
    ArchiveExtractionError,
    extract_chart_archive,
    is_archive_candidate,
    is_chart_archive,
)
from .chart_formats import package_suffix
from .ard_parser import _decode_chart_payload
from .level_paths import chart_folder
from .models import LevelInfo

BASE_URL = "https://api.tuforums.com"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)

FALLBACK_FILENAME = "{song} - {charter} ({tuf_id}).ard"
CHART_SUFFIXES = (".ard", ".adofai", *ARCHIVE_SUFFIXES)

# 在线谱面 JSON 正常只有几十 KB；超过 20 MB 直接放弃，避免把异常响应读进内存。
MAX_CHART_JSON_BYTES = 20 * 1024 * 1024

# 服务端单页上限是 100 条；工作台默认就按上限取，避免只看到前 8 条。
DEFAULT_SEARCH_LIMIT = 100
MAX_SEARCH_LIMIT = 100

# TUF /v2/database/levels 支持的字段语法（来自 tuforums.com/levels 的「搜索帮助」）。
ADVANCED_TEXT_FIELDS = ("song", "artist", "creator", "charter", "vfxer", "team", "comment")
ADVANCED_NUMERIC_FIELDS = ("bpm", "tilecount", "time", "likes", "clears")
ADVANCED_ID_FIELDS = ("id", "dlLink", "workshopLink", "legacyDllink", "videolink")
ADVANCED_FIELDS = ADVANCED_TEXT_FIELDS + ADVANCED_NUMERIC_FIELDS + ADVANCED_ID_FIELDS

# 字段名必须落在 token 边界上，否则曲名里的「Re:End」之类会被误判成语法。
_ADVANCED_FIELD_RE = re.compile(
    r"(?<![\w])(?:" + "|".join(re.escape(field) for field in ADVANCED_FIELDS) + r")\s*[:=]",
    re.IGNORECASE,
)
_ADVANCED_ID_RE = re.compile(r"(?<![\w])#\d+(?![\w])")
_ADVANCED_NOT = "\\!"


class LookupError(RuntimeError):
    pass


class LookupNetworkError(LookupError):
    pass


class LookupServerError(LookupError):
    pass


class LookupResponseError(LookupError):
    pass


def _search_hit(item: Any) -> LevelInfo:
    """在后台校验候选，防止坏编号被当成空结果或进入绑定列表。"""
    if not isinstance(item, dict):
        raise ValueError("无效候选")
    raw = item["level"] if isinstance(item.get("level"), dict) else item
    identity = raw.get("id")
    if isinstance(identity, str) and identity.isascii() and identity.isdecimal():
        identity = int(identity)
    if isinstance(identity, bool) or not isinstance(identity, int) or identity <= 0:
        raise ValueError("无效 TUF 编号")
    difficulty = raw.get("difficulty")
    label = difficulty.get("name") if isinstance(difficulty, dict) else None
    if any(s is not None and not isinstance(s, str) for s in (raw.get("song"), label)):
        raise ValueError("无效候选字段")
    level = LevelInfo.from_tuf(item)
    level.tuf_id = identity
    return level


class LookupCancelled(LookupError):
    pass


class LookupConfigurationError(LookupError):
    pass


def is_advanced_query(query: str) -> bool:
    """判断输入是否用了 TUF 的字段语法；用了就不再本地拆词回退重搜。

    只认 token 边界上的 ``字段:`` / ``字段=``、``#编号``、``\\!`` 与 ``|``；
    普通曲名里的冒号、逗号（如 ``Re:End``、``Song, Part 2``）不算。
    纯数字仍由 :meth:`LevelLookup.search` 当编号处理，``#123`` / ``id=123``
    走正常的列表查询。
    """
    text = (query or "").strip()
    if not text:
        return False
    if _ADVANCED_NOT in text or "|" in text:
        return True
    if _ADVANCED_ID_RE.search(text):
        return True
    return _ADVANCED_FIELD_RE.search(text) is not None


def search_candidates(query: str) -> list[str]:
    """把用户输入拆成按召回优先排序的候选词：原文 → 去括号内容 → 去标点。

    批量绑定（``ui/batch_bind.py``）与工作台共用这一套顺序，避免各写一份。
    """
    text = (query or "").strip()
    if not text:
        return []
    candidates = [text]
    without_paren = re.sub(r"\([^)]*\)|（[^）]*）", " ", text)
    without_paren = re.sub(r"\s+", " ", without_paren).strip(" -_·")
    if without_paren and without_paren not in candidates:
        candidates.append(without_paren)
    cleaned = re.sub(r"[^\w一-鿿]+", " ", text).strip()
    if cleaned and cleaned not in candidates:
        candidates.append(cleaned)
    return candidates


class DownloadCancelled(LookupError):
    pass


class LevelLookup:
    def __init__(self, timeout: float = 20.0) -> None:
        self.timeout = timeout
        self._cancelable_transport = None
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": USER_AGENT,
                "Accept": "application/json",
                "Referer": "https://tuforums.com/",
                "Origin": "https://tuforums.com",
            }
        )

    def _search_response(self, url: str, params=None, cancel_event=None):
        if cancel_event is None:
            options = {"timeout": self.timeout}
            if params is not None:
                options["params"] = params
            return self.session.get(url, **options)
        from .lookup_transport import (
            CancelableLookupTransport,
            TransportCancelled,
            TransportConfigurationError,
            TransportError,
        )

        try:
            if cancel_event.is_set():
                raise LookupCancelled("搜索已停止")
            if self._cancelable_transport is None:
                self._cancelable_transport = CancelableLookupTransport(self.session, self.timeout)
            response = self._cancelable_transport.get(url, params, cancel_event)
            if cancel_event.is_set():
                raise LookupCancelled("搜索已停止")
            return response
        except TransportCancelled:
            raise LookupCancelled("搜索已停止") from None
        except TransportConfigurationError as exc:
            raise LookupConfigurationError(str(exc)) from None
        except TransportError as exc:
            raise LookupNetworkError(str(exc)) from None

    def close(self) -> None:
        if self._cancelable_transport is not None:
            self._cancelable_transport.close()
            self._cancelable_transport = None
        self.session.close()

    def search(
        self, query: str, limit: int = DEFAULT_SEARCH_LIMIT, *, cancel_event=None
    ) -> list[LevelInfo]:
        if cancel_event is not None and cancel_event.is_set():
            raise LookupCancelled("搜索已停止")
        query = (query or "").strip()
        if not query:
            return []
        if query.isdigit():
            try:
                level = (
                    self.get(int(query)) if cancel_event is None
                    else self.get(int(query), cancel_event=cancel_event)
                )
                return [level]
            except (LookupCancelled, LookupConfigurationError):
                raise
            except LookupError:
                pass
        try:
            response = self._search_response(
                f"{BASE_URL}/v2/database/levels",
                params={"query": query, "limit": max(1, min(limit, MAX_SEARCH_LIMIT))},
                cancel_event=cancel_event,
            )
        except requests.RequestException as exc:
            raise LookupNetworkError(f"网络请求失败：{exc}") from exc
        if response.status_code != 200:
            raise LookupServerError(f"TUF 返回 {response.status_code}")
        try:
            payload = response.json()
            results = payload.get("results") if isinstance(payload, dict) else None
            if not isinstance(results, list):
                raise ValueError("缺少候选列表")
            return [_search_hit(item) for item in results]
        except (ValueError, TypeError, AttributeError, OverflowError) as exc:
            raise LookupResponseError("TUF 返回了无法解析的数据") from exc

    def search_with_fallback(
        self, query: str, limit: int = DEFAULT_SEARCH_LIMIT
    ) -> list[LevelInfo]:
        """按候选词依次检索，命中为空或只有 1 条时换下一个候选词。

        谱面名带括号、标点时 TUF 的关键词匹配会漏；原文拿到 0 或 1 条就退一步再查，
        只要某个候选词拿到多条结果就立即返回。所有候选词都只有 ≤1 条时，
        返回第一次拿到的非空结果，保证「1 条唯一命中」不会被回退弄丢。
        用了字段语法时由服务器解析，拆括号/去标点会破坏运算符，只发原查询一次。
        """
        if is_advanced_query(query):
            return self.search(query, limit=limit)
        best: list[LevelInfo] = []
        for candidate in search_candidates(query):
            results = self.search(candidate, limit=limit)
            if len(results) > 1:
                return results
            if results and not best:
                best = results
        return best

    def get(self, level_id: int, *, cancel_event=None) -> LevelInfo:
        try:
            response = self._search_response(
                f"{BASE_URL}/v2/database/levels/{int(level_id)}",
                cancel_event=cancel_event,
            )
        except requests.RequestException as exc:
            raise LookupError(f"网络请求失败：{exc}") from exc
        if response.status_code == 404:
            raise LookupError(f"没有找到 TUF 关卡 {level_id}")
        if response.status_code != 200:
            raise LookupError(f"TUF 返回 {response.status_code}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise LookupError("TUF 返回了无法解析的数据") from exc
        level = payload.get("level") if isinstance(payload, dict) else None
        if not isinstance(level, dict):
            raise LookupError("TUF 没有返回关卡数据")
        return LevelInfo.from_tuf(level)

    def fetch_chart_json(self, level_id: int) -> tuple[dict[str, Any] | None, str]:
        """读取公开的在线谱面 JSON：``/v2/database/levels/{id}/level.adofai``。

        不需要登录，也不用下载整个谱面包。返回 ``(谱面对象, 错误信息)``：
        404、HTML 页面、超大响应、JSON 解析失败都只返回错误字符串，不抛异常。
        """
        number = int(level_id)
        url = f"{BASE_URL}/v2/database/levels/{number}/level.adofai"
        try:
            response = self.session.get(url, timeout=self.timeout)
        except requests.RequestException as exc:
            return None, f"网络请求失败：{exc}"

        status = int(getattr(response, "status_code", 0) or 0)
        if status == 404:
            return None, f"没有找到 TUF 关卡 {number} 的在线谱面"
        if status != 200:
            return None, f"TUF 返回 {status}"

        headers = getattr(response, "headers", None) or {}
        try:
            declared = int(headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            declared = 0
        if declared > MAX_CHART_JSON_BYTES:
            return None, "在线谱面文件过大（超过 20 MB），已取消分析"

        raw = getattr(response, "content", None)
        if not isinstance(raw, (bytes, bytearray)):
            raw = str(getattr(response, "text", "") or "").encode("utf-8", "ignore")
        raw = bytes(raw)
        if len(raw) > MAX_CHART_JSON_BYTES:
            return None, "在线谱面文件过大（超过 20 MB），已取消分析"
        if not raw:
            return None, "在线谱面文件为空"
        head = raw.decode("utf-8-sig", "replace").lstrip()
        if head.startswith("<"):
            return None, "TUF 返回的不是谱面 JSON（可能是 HTML 页面）"

        data, error = _decode_chart_payload(raw)
        if data is None:
            return None, error
        return _unwrap_chart_payload(data), ""

    def download_level(
        self,
        level_id: int,
        dest_dir,
        filename_template: str = "",
        level: LevelInfo | None = None,
        organize: bool = True,
        extract: bool = False,
        progress=None,
        stage=None,
        cancel_event=None,
        total_timeout=None,
    ) -> Path:
        """Download with an optional total budget (default at least 30 minutes).

        The lookup/session has one owner. With no Qt application, cancellation
        polls the response body; initial headers still use requests' timeout.
        """
        dest = Path(dest_dir)
        _raise_if_cancelled(cancel_event)
        if level is None:
            level = self.get(level_id)
        _raise_if_cancelled(cancel_event)
        link = level.dl_link
        if not link:
            raise LookupError("该谱面没有可下载文件")
        target: Path | None = None
        completed = False
        response = None
        transport_scope = None
        try:
            from .download_transport import download_session
            transport_scope = download_session(
                self.session, cancel_event,
                max(1800.0, self.timeout) if total_timeout is None else total_timeout,
            )
            transport_scope.__enter__()
            response = self.session.get(
                link,
                timeout=self.timeout,
                allow_redirects=True,
                stream=True,
            )
            _raise_if_cancelled(cancel_event)
            if response.status_code in (401, 403):
                raise LookupError("下载被拒绝：该谱面可能需要登录")
            if response.status_code != 200:
                raise LookupError(f"TUF 下载返回 {response.status_code}")
            total_bytes = 0
            try:
                total_bytes = int(getattr(response, "headers", {}).get("Content-Length") or 0)
            except (TypeError, ValueError):
                total_bytes = 0
            if callable(stage):
                stage("download")
            _raise_if_cancelled(cancel_event)
            chunks = response.iter_content(chunk_size=65536)
            first = b""
            while True:
                _raise_if_cancelled(cancel_event)
                piece = next(chunks, None)
                if piece is None:
                    break
                if piece:
                    first += piece
                    if len(first) >= 8:
                        break
            suffix = _download_suffix(response, first)
            archive_candidate = suffix in ARCHIVE_SUFFIXES or first.startswith(b"PK") or Path(
                urlparse(str(getattr(response, "url", ""))).path,
            ).suffix.lower() in ARCHIVE_SUFFIXES
            limited = (extract and archive_candidate) or bool(package_suffix(first))
            if limited and max(total_bytes, len(first)) > MAX_ARCHIVE_BYTES:
                raise LookupError("压缩包文件大小超过安全限制")
            if extract and archive_candidate:
                base = _extraction_base(dest, level, organize)
                base.parent.mkdir(parents=True, exist_ok=True)
                if total_bytes > shutil.disk_usage(base.parent).free:
                    raise LookupError("下载目录空间不足，请释放空间后重试。")
                candidate = base.parent / _safe_filename(
                    _render_filename(filename_template or FALLBACK_FILENAME, level),
                    level,
                    suffix=suffix or ".zip",
                )
            else:
                candidate = build_level_path(
                    dest,
                    level,
                    filename_template,
                    organize=organize,
                    package_suffix=suffix,
                )
            # 候选路径可能已被另一下载占用；独占创建成功后才拥有清理权限。
            target, handle = _reserve_download_file(candidate)
            total = 0
            last_report = 0.0
            with handle:
                _raise_if_cancelled(cancel_event)
                if first:
                    total += len(first)
                    handle.write(first)
                for chunk in chunks:
                    _raise_if_cancelled(cancel_event)
                    if chunk:
                        total += len(chunk)
                        if limited and total > MAX_ARCHIVE_BYTES:
                            raise LookupError("压缩包文件大小超过安全限制")
                        handle.write(chunk)
                    now = time.monotonic()
                    if callable(progress) and (
                        now - last_report >= 0.08
                        or (total_bytes > 0 and total >= total_bytes)
                    ):
                        progress(total, total_bytes)
                        last_report = now
            _raise_if_cancelled(cancel_event)
            if callable(progress):
                progress(total, total)
            _raise_if_cancelled(cancel_event)
            if total == 0:
                raise LookupError("下载成功但文件为空")
            with open(target, "rb") as handle:
                head = handle.read(8)
            if head[:3] == b"\xef\xbb\xbf":
                head = head[3:]
            valid_head = package_suffix(head) or head.startswith((b"PK", b"{", b"["))
            if not valid_head and not (extract and archive_candidate):
                raise LookupError("下载内容不是有效的谱面文件")
            if extract and (archive_candidate or is_chart_archive(target)):
                _raise_if_cancelled(cancel_event)
                if callable(stage):
                    stage("extract")
                completed = True
                extracted = extract_level_to_library(
                    target,
                    dest,
                    level,
                    organize=organize,
                    cancel_event=cancel_event,
                )
                if callable(stage):
                    stage("done")
                return extracted
            completed = True
            if callable(stage):
                stage("done")
            return target
        except TransportCancelled:
            raise DownloadCancelled("下载已取消") from None
        except (requests.RequestException, TransportError) as exc:
            _raise_if_cancelled(cancel_event)
            raise LookupError(f"下载失败：{exc}") from exc
        except OSError as exc:
            _raise_if_cancelled(cancel_event)
            raise LookupError(f"无法写入谱面文件：{exc}") from exc
        finally:
            if transport_scope is not None:
                transport_scope.__exit__(None, None, None)
            if response is not None:
                close = getattr(response, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception:
                        pass
            if not completed and target is not None:
                try:
                    target.unlink()
                except OSError:
                    pass


def _looks_like_chart(value: Any) -> bool:
    return isinstance(value, dict) and any(
        key in value for key in ("angleData", "pathData", "settings", "actions")
    )


def _unwrap_chart_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """兼容 ``{"level": {...}}`` / ``{"data": {...}}`` 包裹，裸谱面对象原样返回。"""
    if _looks_like_chart(payload):
        return payload
    for key in ("level", "data"):
        inner = payload.get(key)
        if _looks_like_chart(inner):
            return inner
    return payload


def _download_suffix(response: Any, first: bytes) -> str:
    if detected := package_suffix(first):
        return detected
    url_suffix = Path(urlparse(str(getattr(response, "url", ""))).path).suffix.lower()
    if first.startswith(b"PK"):
        if url_suffix in (".ard", ".zip", ".adozip"):
            return url_suffix
        return ".zip"
    if first[:3] == b"\xef\xbb\xbf":
        first = first[3:]
    if first.startswith((b"{", b"[")):
        if url_suffix in (".ard", ".adofai"):
            return url_suffix
    return ""


def _raise_if_cancelled(cancel_event: Any) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise DownloadCancelled("下载已取消")


def _safe_filename(name: str, level: LevelInfo, suffix: str = ".ard") -> str:
    keep = "-_.()[]（） "
    cleaned = "".join(ch if ch.isalnum() or ch in keep else "_" for ch in (name or "").strip())
    cleaned = cleaned.strip("._")[:80]
    current_suffix = next(
        (item for item in CHART_SUFFIXES if cleaned.lower().endswith(item)),
        "",
    )
    if not cleaned:
        cleaned = f"level_{level.tuf_id or 'unknown'}{suffix or '.ard'}"
    elif suffix:
        if current_suffix:
            cleaned = cleaned[: -len(current_suffix)] + suffix
        else:
            cleaned = f"{cleaned}{suffix}"
    elif not current_suffix:
        cleaned = f"{cleaned}.ard"
    return cleaned


def _render_filename(template: str, level: LevelInfo) -> str:
    values = {
        "song": (level.song or "").strip(),
        "artist": (level.artist or "").strip(),
        "charter": (level.charter or "").strip(),
        "difficulty": (level.difficulty or "").strip(),
        "tuf_id": str(level.tuf_id or "").strip(),
    }
    rendered = template or "level_{tuf_id}.ard"
    for key, value in values.items():
        rendered = rendered.replace("{" + key + "}", value)
    return rendered


def _unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    counter = 1
    while True:
        candidate = path.with_name(f"{path.stem}-{counter}{path.suffix}")
        if not candidate.exists():
            return candidate
        counter += 1


def _reserve_download_file(path: Path) -> tuple[Path, BinaryIO]:
    """原子占用文件名，并保留同一写入句柄，避免检查后重开造成覆盖。"""
    candidate = path
    counter = 1
    while True:
        try:
            return candidate, candidate.open("xb")
        except FileExistsError:
            candidate = path.with_name(f"{path.stem}-{counter}{path.suffix}")
            counter += 1


def build_level_path(
    dest_dir,
    level: LevelInfo,
    filename_template: str = "",
    organize: bool = True,
    package_suffix: str = "",
) -> Path:
    dest = Path(dest_dir)
    if organize:
        dest = chart_folder(dest, level)
    try:
        dest.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise LookupError("无法写入目标目录") from exc
    name = _safe_filename(
        _render_filename(filename_template or FALLBACK_FILENAME, level),
        level,
        suffix=package_suffix or ".ard",
    )
    return _unique_path(dest / name)


def save_level_file(
    source,
    dest_dir,
    level: LevelInfo,
    filename_template: str = "",
    organize: bool = True,
) -> Path:
    source_path = Path(source)
    suffix = ""
    if source_path.suffix.lower() in ARCHIVE_SUFFIXES and is_package_file(source_path):
        suffix = source_path.suffix.lower()
    target = build_level_path(
        dest_dir,
        level,
        filename_template,
        organize=organize,
        package_suffix=suffix,
    )
    try:
        shutil.copyfile(source, target)
    except OSError as exc:
        raise LookupError("无法保存谱面文件") from exc
    return target


def install_level_file(
    source,
    dest_dir,
    level: LevelInfo,
    filename_template: str = "",
    organize: bool = True,
    extract: bool = False,
) -> Path:
    """把预览缓存中的谱面安装到本地库，压缩包可按设置解压。"""
    source_path = Path(source)
    if extract and is_archive_candidate(source_path):
        return extract_level_to_library(
            source_path,
            dest_dir,
            level,
            organize=organize,
        )
    return save_level_file(
        source_path,
        dest_dir,
        level,
        filename_template,
        organize=organize,
    )


def extract_level_to_library(
    source,
    dest_dir,
    level: LevelInfo,
    organize: bool = True,
    cancel_event=None,
) -> Path:
    """把压缩包解压到归类后的谱面文件夹，返回主 .adofai 路径。"""
    _raise_if_cancelled(cancel_event)
    source_path = Path(source)
    if not is_archive_candidate(source_path):
        return source_path
    base = _extraction_base(Path(dest_dir), level, organize)
    for counter in range(10_001):
        _raise_if_cancelled(cancel_event)
        folder = base if counter == 0 else base.with_name(f"{base.name}-{counter}")
        if os.path.lexists(folder):
            continue
        try:
            return extract_level_archive(source_path, folder, cancel_event=cancel_event)
        except ArchiveDestinationConflict:
            continue
    raise LookupError("找不到可用的解压目录")


def _extraction_base(dest_root: Path, level: LevelInfo, organize: bool) -> Path:
    if organize:
        return chart_folder(dest_root, level)
    return dest_root / _safe_folder_name(level.song or f"level_{level.tuf_id or 'unknown'}")


def extract_level_archive(source, destination, cancel_event=None) -> Path:
    """用统一安全核心解压，保留下载层的错误与取消语义。"""
    try:
        return extract_chart_archive(
            source, destination=destination, cancel_event=cancel_event,
        ).main_path
    except ArchiveExtractionCancelled as exc:
        raise DownloadCancelled("下载已取消") from exc
    except ArchiveDestinationConflict:
        raise
    except ArchiveExtractionError as exc:
        raise LookupError(str(exc)) from exc


def _safe_folder_name(value: str) -> str:
    keep = "-_.()[]（） "
    cleaned = "".join(ch if ch.isalnum() or ch in keep else "_" for ch in value.strip())
    return cleaned.strip(" .")[:80] or "未命名谱面"


def cookies_to_dict(raw: Any) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        domain = str(item.get("domain") or "")
        if "tuforums.com" not in domain:
            continue
        name = item.get("name")
        value = item.get("value")
        if name and value is not None:
            result[str(name)] = str(value)
    return result
