from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
import shiboken6
from PySide6.QtCore import QEventLoop, QThread, QTimer, QUrl
from PySide6.QtNetwork import (
    QNetworkAccessManager,
    QNetworkProxy,
    QNetworkReply,
    QNetworkRequest,
    QSsl,
    QSslCertificate,
    QSslConfiguration,
    QSslSocket,
)


class TransportError(RuntimeError):
    pass


class TransportCancelled(TransportError):
    pass


class TransportConfigurationError(TransportError):
    pass


@dataclass(frozen=True)
class LookupResponse:
    status_code: int
    content: bytes

    def json(self):
        return json.loads(self.content)


def _check_cancelled(cancel_event) -> None:
    if cancel_event.is_set():
        raise TransportCancelled("搜索已停止")


def _network_proxy(url: str, proxies: dict) -> QNetworkProxy:
    selected = requests.utils.select_proxy(url, proxies)
    if not selected:
        return QNetworkProxy(QNetworkProxy.ProxyType.NoProxy)
    try:
        normalized = requests.utils.prepend_scheme_if_needed(selected, "http")
        parsed = urlparse(normalized)
        scheme = parsed.scheme.lower()
        hostname = parsed.hostname
        port = parsed.port
        if port is None:
            port = 1080 if scheme.startswith("socks") else 80
        if not hostname or not 1 <= port <= 65535:
            raise ValueError
        username, password = requests.utils.get_auth_from_url(normalized)
    except (TypeError, ValueError):
        raise TransportConfigurationError("代理地址或端口无效") from None
    if scheme == "http":
        return QNetworkProxy(
            QNetworkProxy.ProxyType.HttpProxy, hostname, port, username, password
        )
    if scheme in ("socks5", "socks5h"):
        proxy = QNetworkProxy(
            QNetworkProxy.ProxyType.Socks5Proxy, hostname, port, username, password
        )
        capabilities = proxy.capabilities()
        hostname_lookup = QNetworkProxy.Capability.HostNameLookupCapability
        proxy.setCapabilities(
            capabilities | hostname_lookup if scheme == "socks5h"
            else capabilities & ~hostname_lookup
        )
        return proxy
    if scheme == "https":
        raise TransportConfigurationError("可取消搜索暂不支持 TLS 加密的代理连接")
    raise TransportConfigurationError("可取消搜索不支持此代理协议")


def _ssl_configuration(verify, cert) -> QSslConfiguration:
    if verify is False:
        raise TransportConfigurationError("可取消搜索必须验证 TLS 证书")
    if cert:
        raise TransportConfigurationError("可取消搜索暂不支持客户端证书")
    try:
        certificate_path = Path(
            requests.certs.where() if verify is True or verify is None else verify
        )
        if certificate_path.is_dir():
            raise TransportConfigurationError("可取消搜索暂不支持 CA 目录，请配置 PEM CA 文件")
        certificates = QSslCertificate.fromData(certificate_path.read_bytes(), QSsl.EncodingFormat.Pem)
    except (OSError, TypeError, ValueError):
        raise TransportConfigurationError("无法读取 TLS CA 文件") from None
    if not certificates:
        raise TransportConfigurationError("TLS CA 文件没有有效的 PEM 证书")
    if not QSslSocket.supportsSsl():
        raise TransportConfigurationError("当前 Qt TLS 后端不可用")
    configuration = QSslConfiguration.defaultConfiguration()
    configuration.setCaCertificates(certificates)
    configuration.setPeerVerifyMode(QSslSocket.PeerVerifyMode.VerifyPeer)
    configuration.setProtocol(QSsl.SslProtocol.TlsV1_2OrLater)
    return configuration


class CancelableLookupTransport:
    def __init__(self, session: requests.Session, timeout: float = 20.0) -> None:
        self._session = session
        self._timeout = timeout
        self._owner_thread = QThread.currentThread()
        self._manager = QNetworkAccessManager()

    def _check_thread(self) -> None:
        if QThread.currentThread() is not self._owner_thread:
            raise TransportError("搜索网络资源必须在所属线程使用")

    def get(self, url: str, params, cancel_event) -> LookupResponse:
        self._check_thread()
        _check_cancelled(cancel_event)
        prepared = requests.Request("GET", url, params=params).prepare()
        current_url = prepared.url
        deadline = time.monotonic() + self._timeout
        for redirect_count in range(self._session.max_redirects + 1):
            _check_cancelled(cancel_event)
            if urlparse(current_url).scheme not in ("http", "https"):
                raise TransportConfigurationError("搜索地址必须使用 HTTP 或 HTTPS")
            settings = self._session.merge_environment_settings(current_url, {}, False, None, None)
            self._manager.setProxy(_network_proxy(current_url, settings["proxies"]))
            request = QNetworkRequest(QUrl(current_url))
            request.setAttribute(
                QNetworkRequest.Attribute.RedirectPolicyAttribute,
                QNetworkRequest.RedirectPolicy.ManualRedirectPolicy,
            )
            for header in ("User-Agent", "Accept", "Referer", "Origin"):
                value = self._session.headers.get(header)
                if value is not None:
                    request.setRawHeader(header.encode("ascii"), value.encode("latin-1"))
            if urlparse(current_url).scheme == "https":
                request.setSslConfiguration(_ssl_configuration(settings["verify"], settings["cert"]))
            _check_cancelled(cancel_event)
            response, location = self._request(request, cancel_event, deadline)
            if response.status_code not in (301, 302, 303, 307, 308) or not location:
                return response
            if redirect_count == self._session.max_redirects:
                raise TransportError("搜索请求重定向次数过多")
            current_url = urljoin(current_url, location)
        raise TransportError("搜索请求重定向次数过多")

    def _request(self, request, cancel_event, deadline) -> tuple[LookupResponse, str]:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TransportError("搜索请求超时")
        loop = QEventLoop()
        cancel_timer = QTimer(loop)
        deadline_timer = QTimer(loop)
        deadline_timer.setSingleShot(True)
        reason = {"value": ""}
        authentication_attempts = {"count": 0}
        reply = self._manager.get(request)

        def abort(kind):
            if not reason["value"]:
                reason["value"] = kind
            if not reply.isFinished():
                reply.abort()

        def check_cancelled():
            if cancel_event.is_set():
                abort("cancelled")

        def proxy_authentication_failed(proxy, authenticator):
            if proxy.user() and authentication_attempts["count"] == 0:
                authentication_attempts["count"] += 1
                authenticator.setUser(proxy.user())
                authenticator.setPassword(proxy.password())
            else:
                abort("proxy_authentication")

        cancel_timer.timeout.connect(check_cancelled)
        deadline_timer.timeout.connect(lambda: abort("timeout"))
        self._manager.proxyAuthenticationRequired.connect(proxy_authentication_failed)
        reply.finished.connect(loop.quit)
        try:
            cancel_timer.start(50)
            deadline_timer.start(max(1, int(remaining * 1000)))
            check_cancelled()
            if not reply.isFinished():
                loop.exec()
            _check_cancelled(cancel_event)
            if reason["value"] == "timeout":
                raise TransportError("搜索请求超时")
            if reason["value"] == "proxy_authentication":
                raise TransportError("代理认证失败")
            if not reply.isFinished():
                raise TransportError("搜索请求在完成前停止")
            status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
            status = int(status) if status is not None else 0
            if status == 407:
                raise TransportError("代理认证失败")
            if reply.error() != QNetworkReply.NetworkError.NoError and (not status or status == 200):
                raise TransportError(
                    "搜索网络请求失败，请检查网络、代理或 TLS 证书"
                    f"（{reply.error().name}）"
                )
            content = bytes(reply.readAll())
            location = bytes(reply.rawHeader("Location")).decode("latin-1")
            _check_cancelled(cancel_event)
            return LookupResponse(status, content), location
        finally:
            cancel_timer.stop()
            deadline_timer.stop()
            self._manager.proxyAuthenticationRequired.disconnect(proxy_authentication_failed)
            if not reply.isFinished():
                reply.abort()
            shiboken6.delete(reply)
            shiboken6.delete(loop)

    def close(self) -> None:
        self._check_thread()
        if self._manager is not None:
            self._manager.clearConnectionCache()
            shiboken6.delete(self._manager)
            self._manager = None
