from __future__ import annotations

import base64
import json
import logging
import re
import time
from urllib.parse import quote, urlsplit
from pathlib import Path
from typing import Any

from .config import Settings, base_dir

logger = logging.getLogger(__name__)

ADOFAI_TOOLS_BASE = "https://www.adofaitools.top"
ADOFAI_TOOLS_LOGIN_URL = f"{ADOFAI_TOOLS_BASE}/#/auth/login"
ADOFAI_TOOLS_MODS_URL = f"{ADOFAI_TOOLS_BASE}/#/mods?resourceType=MOD"

RESOURCE_TYPES = {
    "MOD": "模组",
    "RESOURCEPACK": "资源包",
    "SHADER": "着色器",
    "PLUGIN": "插件",
    "LIBRARY": "库",
    "TOOL": "工具",
    "OTHER": "其他",
}


class AdofaiToolsError(Exception):
    """ADOFAI Tools 请求失败。"""


def token_path() -> Path:
    return base_dir() / "adofaitools_token.json"


def load_token(settings: Settings | None = None) -> str:
    configured = ""
    if settings is not None:
        configured = str(settings.get("adofaitools_token") or "").strip()
    if configured:
        if not token_expired(configured):
            return configured
        clear_token()
        settings.set("adofaitools_token", "")
        try:
            settings.save()
        except OSError:
            pass
        return ""
    path = token_path()
    if not path.is_file():
        return ""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if not isinstance(raw, dict):
        return ""
    token = str(raw.get("access_token") or "").strip()
    if token and token_expired(token):
        clear_token()
        return ""
    return token


def token_expired(token: str, *, leeway: int = 60) -> bool:
    """JWT 过期判断；无法解析时视为未过期，交给服务端判定。"""
    parts = (token or "").split(".")
    if len(parts) < 2:
        return False
    payload = parts[1]
    payload += "=" * (-len(payload) % 4)
    try:
        raw = json.loads(base64.urlsafe_b64decode(payload.encode("utf-8")))
    except Exception:
        return False
    exp = raw.get("exp") if isinstance(raw, dict) else None
    if not isinstance(exp, (int, float)):
        return False
    return float(exp) <= time.time() + leeway


def verify_token(token: str) -> bool:
    """Verify a candidate against the authenticated identity endpoint, not a public list.

    The site's client uses responseReturn='body': /users/me returns the user
    object directly. Also accept an explicit code=0/data envelope. Never include
    response bodies, identity details or transport exceptions in logs:
    they may contain credentials. Redirects must not carry our bearer elsewhere.
    """
    if not token or token_expired(token):
        return False
    import requests

    response = None
    try:
        response = requests.get(
            ADOFAI_TOOLS_BASE + "/api/users/me",
            headers=_headers(token),
            timeout=10.0,
            allow_redirects=False,
        )
        if response.status_code != 200:
            return False
        payload = response.json()
        if not isinstance(payload, dict):
            return False
        if "code" in payload:
            if type(payload["code"]) is not int or payload["code"] != 0:
                return False
            identity = payload.get("data")
        else:
            identity = payload
        if not isinstance(identity, dict):
            return False
        user_id = identity.get("id")
        username = identity.get("username")
        return (
            type(user_id) in (str, int) and bool(str(user_id).strip())
            and isinstance(username, str) and bool(username.strip())
            and not token_expired(token)
        )
    except Exception:
        return False
    finally:
        if response is not None:
            try:
                response.close()
            except Exception:
                pass


def save_token(token: str) -> None:
    path = token_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"access_token": token.strip()}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def clear_token() -> None:
    try:
        token_path().unlink(missing_ok=True)
    except OSError:
        pass


def _headers(token: str) -> dict[str, str]:
    headers = {
        "Accept": "application/json",
        "User-Agent": "ADOFAI-GO",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _get(path: str, token: str, params: dict[str, Any] | None = None) -> Any:
    import requests

    try:
        response = requests.get(
            ADOFAI_TOOLS_BASE + path,
            headers=_headers(token),
            params=params or {},
            timeout=25.0,
        )
    except Exception as exc:
        raise AdofaiToolsError(f"无法连接 ADOFAI Tools：{exc}") from exc
    if response.status_code == 401:
        raise AdofaiToolsError("登录已失效，请重新登录 ADOFAI Tools")
    if response.status_code >= 400:
        raise AdofaiToolsError(f"请求失败（HTTP {response.status_code}）")
    try:
        return response.json()
    except ValueError as exc:
        raise AdofaiToolsError("返回内容不是合法 JSON") from exc


def list_mods(
    token: str,
    *,
    page: int = 1,
    page_size: int = 100,
    keyword: str = "",
    resource_type: str = "MOD",
) -> dict[str, Any]:
    params: dict[str, Any] = {"page": page, "pageSize": page_size}
    if keyword:
        params["keyword"] = keyword
        # Current website frontend uses `search`; keep the older keyword alias.
        params["search"] = keyword
    if resource_type:
        params["resourceType"] = resource_type
    payload = _get("/api/mods", token, params)
    return normalize_list(payload)


def normalize_list(payload: Any) -> dict[str, Any]:
    data = payload
    if isinstance(payload, dict):
        data = payload.get("data", payload)
    items: list[dict[str, Any]] = []
    total = 0
    total_known = False
    if isinstance(data, dict):
        raw_items = data.get("items") or data.get("list") or data.get("records") or []
        total_value = data.get("total")
        if total_value is None:
            total_value = data.get("count")
        total_known = total_value is not None
        total = int(total_value or 0)
        if isinstance(raw_items, list):
            items = [normalize_mod(item) for item in raw_items if isinstance(item, dict)]
        elif isinstance(data.get("data"), list):
            items = [normalize_mod(item) for item in data["data"] if isinstance(item, dict)]
    elif isinstance(data, list):
        items = [normalize_mod(item) for item in data if isinstance(item, dict)]
        total = len(items)
    return {"items": items, "total": total if total_known else len(items),
            "total_known": total_known}


def normalize_mod(raw: dict[str, Any]) -> dict[str, Any]:
    # Site latest pointers are not a recommendation. Downloads require an
    # explicit version and file selection in the detail dialog.
    return {
        "id": str(raw.get("id") or ""),
        "slug": str(raw.get("slug") or ""),
        "display_name": str(raw.get("displayName") or raw.get("name") or ""),
        "summary": str(raw.get("summary") or ""),
        "resource_type": str(raw.get("resourceType") or "MOD"),
        "version": "",
        "downloads": int(raw.get("downloadCount") or raw.get("downloads") or 0),
        "updated_at": str(raw.get("updatedAt") or raw.get("publishedAt") or ""),
        "icon_url": str(raw.get("iconUrl") or ""),
        "download_url": "",
        "file_name": "",
        "raw": raw,
    }


def version_items(detail: dict[str, Any]) -> list[dict[str, Any]]:
    """Use the site's author-defined versionType verbatim, never infer channels."""
    versions = detail.get("versions") or []
    if not isinstance(versions, list):
        return []
    return [{"id": str(v.get("id") or ""), "version": str(v.get("versionId") or ""),
             "version_type": str(v.get("versionType") or ""),
             "published_at": str(v.get("publishedAt") or v.get("createdAt") or ""),
             "changelog": str(v.get("changelog") or ""),
             "files": [f for f in (v.get("files") or []) if isinstance(f, dict)]}
            for v in versions if isinstance(v, dict)]


def resource_page_url(resource_type: str, slug: str) -> str:
    return ADOFAI_TOOLS_BASE + "/#" + resource_path(resource_type, slug).removeprefix("/api")


def resource_path(resource_type: str, slug: str) -> str:
    if (resource_type not in RESOURCE_TYPES or not slug.strip()
            or slug in {".", ".."} or any(c in slug for c in "/\\:%")
            or any(ord(c) < 32 for c in slug)):
        raise AdofaiToolsError("资源类型或标识无效")
    return f"/api/mods/{resource_type}/{quote(slug, safe='')}"


def same_package_version(manifest: str, selected: str) -> bool:
    """Validate selected package identity only; never order or recommend versions."""
    left, right = manifest.strip(), selected.strip()
    if not left or not right:
        return False
    if left == right:
        return True
    def numbers(value: str):
        if not re.fullmatch(r"[vV]?\d+(?:\.\d+)*", value):
            return None
        parts = [int(x) for x in value.lstrip("vV").split(".")]
        while len(parts) > 1 and parts[-1] == 0:
            parts.pop()
        return tuple(parts)
    a, b = numbers(left), numbers(right)
    return a is not None and b is not None and a == b


def installed_match(item: dict[str, Any], mods: list[dict[str, Any]], bindings: dict) -> dict[str, Any] | None:
    """Match only saved install provenance or exact UMM ID, never fuzzy names."""
    if item.get("resource_type", "MOD") != "MOD":
        return None
    slug = str(item.get("slug") or "")
    mod_id = bindings.get(f"MOD/{slug}") or slug
    matches = [m for m in mods if m.get("installed") and m.get("id") == mod_id]
    return matches[0] if len(matches) == 1 else None


def installed_mods(settings: Settings) -> list[dict[str, Any]]:
    """Read the actual installed manifest, never the installer's cached version."""
    from .umm import list_mods as local_mods
    result = []
    for item in local_mods(settings):
        if not item.get("installed"):
            continue
        try:
            info = json.loads((Path(item["source"]) / "Info.json").read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if isinstance(info, dict) and info.get("Id"):
            result.append({**item, "id": str(info["Id"]), "version": str(info.get("Version") or "")})
    return result


def mod_bindings(settings: Settings) -> dict[str, str]:
    bindings = settings.get("adofaitools_mod_bindings") or {}
    game = str(Path(str(settings.get("umm_game_dir") or "")).resolve()).casefold()
    scoped = bindings.get(game, {}) if isinstance(bindings, dict) else {}
    return dict(scoped) if isinstance(scoped, dict) else {}


def bind_installed_mod(settings: Settings, item: dict[str, Any], mod_id: str) -> None:
    bindings = dict(settings.get("adofaitools_mod_bindings") or {})
    game = str(Path(str(settings.get("umm_game_dir") or "")).resolve()).casefold()
    scoped = mod_bindings(settings)
    key = f"{item.get('resource_type', 'MOD')}/{item.get('slug', '')}"
    if mod_id:
        scoped[key] = mod_id
    else:
        scoped.pop(key, None)
    bindings[game] = scoped
    settings.set("adofaitools_mod_bindings", bindings)
    settings.save()


def replace_installed_mod(settings: Settings, mod_id: str, archive: Path,
                         expected_version: str, target_version: str) -> dict[str, Any]:
    """Stage a fresh package, preserve unmatched configs, retain a complete backup.

    Package ownership of arbitrary old files is unknown. Only common config-file
    formats are carried forward; all other old data stays in the full backup
    outside Mods, never mixed into the new runtime. UMM enable state is untouched.
    """
    import shutil
    import stat
    import tempfile
    from .umm import (_commit_staged_directory, _extract_zip_safe, _mods_dir,
                      _read_info_json, _safe_mod_dir, resolve_mod_dir)
    root = _mods_dir(settings)
    _safe_mod_dir(root, mod_id)
    target = resolve_mod_dir(settings, mod_id)
    if target is None or not target.resolve().is_relative_to(root.resolve()):
        raise AdofaiToolsError("找不到安全的已安装模组目录，请重新检查本地状态")
    current = _read_info_json(target)
    if str(current.get("Id") or "") != mod_id or str(current.get("Version") or "") != expected_version:
        raise AdofaiToolsError("本地模组已变化，请重新确认后再替换")
    # Refuse reparse points rather than follow user-data links during staging.
    for path in [target, *target.rglob("*")]:
        attrs = getattr(path.lstat(), "st_file_attributes", 0)
        if path.is_symlink() or attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 1024):
            raise AdofaiToolsError("模组目录含链接，无法安全替换；请手动处理")
    staged = Path(tempfile.mkdtemp(prefix=".online-mod-", dir=root))
    extracted = staged / "package"
    merged = staged / "merged"
    try:
        _extract_zip_safe(archive, extracted)
        info = _read_info_json(extracted)
        if str(info.get("Id") or "") != mod_id or not info.get("Version"):
            raise AdofaiToolsError("所选包的 UMM Id 不一致或缺少版本，已保留原模组")
        if not same_package_version(str(info["Version"]), target_version):
            raise AdofaiToolsError("所选包内版本与已确认的目标版本不一致或无法核对，已保留原模组")
        for path in extracted.rglob("*"):
            old = target / path.relative_to(extracted)
            if old.exists() and old.is_dir() != path.is_dir():
                raise AdofaiToolsError("所选包与本地文件 / 目录结构冲突，未替换原模组；请手动处理")
        shutil.copytree(extracted, merged)
        config_suffixes = {".json", ".xml", ".cfg", ".ini", ".yaml", ".yml", ".toml"}
        runtime_manifests = {"info.json", "manifest.json", "package.json", "package-lock.json"}
        for path in target.rglob("*"):
            if (not path.is_file() or path.suffix.lower() not in config_suffixes
                    or path.name.lower() in runtime_manifests
                    or path.name.lower().endswith((".deps.json", ".runtimeconfig.json"))):
                continue
            dest = merged / path.relative_to(target)
            if not dest.exists():
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, dest)
        backup_root = base_dir() / "backups" / "adofaitools"
        if backup_root.resolve().is_relative_to(root.resolve()):
            raise AdofaiToolsError("完整备份目录不能位于 Mods 内，未执行替换")
        backup_root.mkdir(parents=True, exist_ok=True)
        backup = Path(tempfile.mkdtemp(prefix="mod-", dir=backup_root))
        try:
            shutil.copytree(target, backup, dirs_exist_ok=True)
        except Exception:
            shutil.rmtree(backup, ignore_errors=True)
            raise
        # The full backup remains available even if commit/rollback encounters I/O errors.
        _commit_staged_directory(merged, target)
        return {"id": mod_id, "version": str(info["Version"]), "source": str(target),
                "backup": str(backup)}
    finally:
        shutil.rmtree(staged, ignore_errors=True)


def mod_detail(token: str, resource_type: str, slug: str) -> dict[str, Any]:
    payload = _get(resource_path(resource_type, slug), token)
    data = payload.get("data", payload) if isinstance(payload, dict) else payload
    return data if isinstance(data, dict) else {}


def download_mod_file(
    token: str,
    resource_type: str,
    slug: str,
    download_url: str,
    dest_dir: Path,
    *,
    file_name: str = "",
    progress=None,
) -> Path:
    import requests

    resource_path(resource_type, slug)
    name = file_name or f"{slug}.zip"
    if (name in {".", ".."} or any(c in name for c in "/\\:")
            or any(ord(c) < 32 for c in name)):
        raise AdofaiToolsError("站点返回了不安全的文件名")
    dest_dir.mkdir(parents=True, exist_ok=True)
    url = download_url or ""
    if url.startswith("/"):
        url = ADOFAI_TOOLS_BASE + url
    if not url:
        raise AdofaiToolsError("该资源没有可下载的文件")
    parsed = urlsplit(url)
    if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password:
        raise AdofaiToolsError("下载地址无效")
    target = dest_dir / name
    if not target.name.lower().endswith((".zip", ".adozip", ".dll")):
        target = dest_dir / f"{slug}.zip"
    received, total = _download_with_resume(url, token, target, progress=progress)
    if total and received < total:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        raise AdofaiToolsError("下载不完整，请重试")
    logger.info("ADOFAI Tools 下载完成：%s", target)
    return target


def _download_with_resume(
    url: str,
    token: str,
    target: Path,
    *,
    progress=None,
    max_attempts: int = 40,
) -> tuple[int, int]:
    """分段续传下载：服务器会中途断流，用 Range 从断点继续直到拿全。"""
    import requests

    received = target.stat().st_size if target.is_file() else 0
    total = 0
    attempts = 0
    while attempts < max_attempts:
        attempts += 1
        headers = _headers(token if urlsplit(url).netloc == urlsplit(ADOFAI_TOOLS_BASE).netloc
                           and urlsplit(url).scheme == "https" else "")
        headers["Accept-Encoding"] = "identity"
        if received:
            headers["Range"] = f"bytes={received}-"
        try:
            response = requests.get(
                url,
                headers=headers,
                timeout=120.0,
                stream=True,
                allow_redirects=True,
            )
        except Exception:
            if attempts >= max_attempts:
                raise AdofaiToolsError("下载失败：网络连接反复中断，请稍后重试")
            continue
        try:
            if response.status_code == 401:
                raise AdofaiToolsError("登录已失效，请重新登录 ADOFAI Tools")
            if response.status_code == 416 and received:
                content_range = response.headers.get("content-range") or ""
                total = _total_from_content_range(content_range) or received
                break
            if response.status_code >= 400:
                raise AdofaiToolsError(f"下载失败（HTTP {response.status_code}）")
            if received and response.status_code != 206:
                received = 0
                try:
                    target.unlink(missing_ok=True)
                except OSError:
                    pass
            if not total:
                content_range = response.headers.get("content-range") or ""
                total = _total_from_content_range(content_range)
                if not total:
                    try:
                        total = int(response.headers.get("content-length") or 0)
                    except (TypeError, ValueError):
                        total = 0
            mode = "ab" if received else "wb"
            interrupted = False
            with target.open(mode) as out:
                try:
                    for chunk in response.iter_content(chunk_size=131072):
                        if not chunk:
                            continue
                        out.write(chunk)
                        received += len(chunk)
                        if progress is not None and total:
                            progress(received, total)
                except Exception:
                    interrupted = True
        finally:
            try:
                response.close()
            except Exception:
                pass
        if total and received >= total:
            break
        if not interrupted and total and received < total:
            interrupted = True
        if not interrupted:
            break
    return received, total


def _total_from_content_range(value: str) -> int:
    marker = value.rsplit("/", 1)
    if len(marker) == 2:
        try:
            return int(marker[1])
        except (TypeError, ValueError):
            return 0
    return 0
