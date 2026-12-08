"""Owner-thread streaming adapter with a cancellation and total-time budget.

Requests still prepares requests and handles redirects, cookies and credential
stripping. Qt owns only the actual I/O; no thread closes another thread's socket.
"""
from __future__ import annotations

import select
import ssl
import time
from contextlib import contextmanager
from http.client import HTTPMessage
from types import SimpleNamespace

import requests
import shiboken6
from PySide6.QtCore import QCoreApplication, QEventLoop, QThread, QTimer, QUrl
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from .lookup_transport import (
    TransportCancelled, TransportConfigurationError, TransportError,
    _network_proxy, _ssl_configuration,
)


class _Stream:
    def __init__(self, adapter, reply, connect_timeout, read_timeout):
        self.adapter = adapter
        self.reply = reply
        self.closed = False
        self.read_timeout = read_timeout
        self.idle_timeout = connect_timeout
        self.last_activity = time.monotonic()
        self._original_response = SimpleNamespace(msg=HTTPMessage())
        reply.requestSent.connect(self._read_phase)
        reply.metaDataChanged.connect(self._read_phase)
        reply.readyRead.connect(self._read_phase)

    def _read_phase(self):
        self.idle_timeout = self.read_timeout
        self.last_activity = time.monotonic()

    def _idle_expired(self):
        return (self.idle_timeout is not None and not self.reply.isFinished()
                and not self.reply.bytesAvailable()
                and time.monotonic() - self.last_activity >= self.idle_timeout)

    def check(self):
        self.adapter.check()
        if self._idle_expired():
            raise TransportError("下载连接或读取超时")

    def _wait(self, predicate):
        self.check()
        if predicate():
            return
        loop = QEventLoop()
        timer = QTimer(loop)
        timer.setInterval(25)

        def wake():
            if predicate() or self.adapter.stopped() or self._idle_expired():
                loop.quit()

        timer.timeout.connect(wake)
        self.reply.readyRead.connect(wake)
        self.reply.metaDataChanged.connect(wake)
        self.reply.finished.connect(wake)
        try:
            timer.start()
            wake()
            if not predicate() and not self.adapter.stopped() and not self._idle_expired():
                loop.exec()
            self.check()
            if not predicate():
                raise TransportError("下载请求在完成前停止")
        finally:
            timer.stop()
            self.reply.readyRead.disconnect(wake)
            self.reply.metaDataChanged.disconnect(wake)
            self.reply.finished.disconnect(wake)
            shiboken6.delete(loop)

    def stream(self, amount=65536, decode_content=True):
        # Qt decompresses its own negotiated gzip/deflate coding before read().
        while not self.closed:
            self._wait(lambda: self.reply.bytesAvailable() > 0 or self.reply.isFinished())
            if self.reply.bytesAvailable():
                content = bytes(self.reply.read(max(1, amount or 65536)))
                self.last_activity = time.monotonic()
                yield content
            elif self.reply.isFinished():
                if self.reply.error() != QNetworkReply.NetworkError.NoError:
                    raise TransportError(
                        "下载网络请求失败，请检查网络、代理或 TLS 证书"
                        f"（{self.reply.error().name}）"
                    )
                break

    def read(self, amount=None, decode_content=True):
        if amount is None:
            return b"".join(self.stream(65536, decode_content))
        return self.read1(amount, decode_content)

    def read1(self, amount=65536, decode_content=True):
        return next(self.stream(amount, decode_content), b"")

    def close(self):
        if self.closed:
            return
        self.adapter.check_thread()
        self.closed = True
        callback = getattr(self, "authentication_callback", None)
        if callback is not None:
            self.adapter.manager.proxyAuthenticationRequired.disconnect(callback)
        if not self.reply.isFinished():
            self.reply.abort()
        shiboken6.delete(self.reply)
        self.adapter.streams.remove(self)

    def release_conn(self):
        self.close()


class StreamingDownloadAdapter(requests.adapters.BaseAdapter):
    def __init__(self, cancel_event, total_timeout):
        super().__init__()
        self.cancel_event = cancel_event
        self.deadline = time.monotonic() + max(0.001, float(total_timeout))
        self.owner = QThread.currentThread()
        self.manager = None
        self.streams = []

    def check_thread(self):
        if QThread.currentThread() is not self.owner:
            raise TransportError("下载网络资源必须在所属线程使用")

    def stopped(self):
        return ((self.cancel_event is not None and self.cancel_event.is_set())
                or time.monotonic() >= self.deadline)

    def check(self):
        self.check_thread()
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise TransportCancelled("下载已取消")
        if time.monotonic() >= self.deadline:
            raise TransportError("下载请求超过总时间限制")

    def send(self, request, stream=False, timeout=None, verify=True, cert=None, proxies=None):
        self.check()
        if QCoreApplication.instance() is None:
            raise TransportConfigurationError("可取消下载需要正在运行的 Qt 应用")
        if self.manager is None:
            self.manager = QNetworkAccessManager()
        self.manager.setProxy(_network_proxy(request.url, proxies or {}))
        native = QNetworkRequest(QUrl(request.url))
        native.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                            QNetworkRequest.RedirectPolicy.ManualRedirectPolicy)
        native.setAttribute(QNetworkRequest.Attribute.CookieLoadControlAttribute,
                            QNetworkRequest.LoadControl.Manual)
        native.setAttribute(QNetworkRequest.Attribute.CookieSaveControlAttribute,
                            QNetworkRequest.LoadControl.Manual)
        for name, value in request.headers.items():
            # Let Qt negotiate a coding it can stream-decompress itself. Never
            # forward requests' optional brotli/zstd advertisement to Qt.
            # Proxy credentials belong to Qt's proxy handshake, never to the
            # origin request (requests may add this header on a redirect).
            if name.lower() not in ("accept-encoding", "proxy-authorization"):
                native.setRawHeader(name.encode("ascii"), str(value).encode("latin-1"))
        if request.url.lower().startswith("https:"):
            native.setSslConfiguration(_ssl_configuration(verify, cert))
        reply = self.manager.get(native)
        reply.setReadBufferSize(65536)
        connect_timeout, read_timeout = timeout if isinstance(timeout, tuple) else (timeout, timeout)
        raw = _Stream(self, reply, connect_timeout, read_timeout)
        self.streams.append(raw)
        attempts = 0

        def authenticate(proxy, authenticator):
            nonlocal attempts
            if proxy.user() and attempts == 0:
                attempts += 1
                authenticator.setUser(proxy.user())
                authenticator.setPassword(proxy.password())
            else:
                reply.abort()

        self.manager.proxyAuthenticationRequired.connect(authenticate)
        # Keep the authentication callback alive through body reception too.
        raw.authentication_callback = authenticate
        try:
            raw._wait(lambda: reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
                      is not None or reply.isFinished())
            status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
            if status is None:
                raise TransportError("下载连接失败，请检查网络、代理或 TLS 证书")
            response = requests.Response()
            response.status_code = int(status)
            response.url = request.url
            response.request = request
            response.connection = self
            response.raw = raw
            for name, value in reply.rawHeaderPairs():
                name, value = bytes(name).decode("latin-1"), bytes(value).decode("latin-1")
                response.headers[name] = value
                raw._original_response.msg.add_header(name, value)
            response.encoding = requests.utils.get_encoding_from_headers(response.headers)
            return response
        except BaseException:
            raw.close()
            raise

    def close(self):
        self.check_thread()
        for raw in list(self.streams):
            raw.close()
        if self.manager is not None:
            self.manager.clearConnectionCache()
            shiboken6.delete(self.manager)
            self.manager = None


class _OriginSafeAdapter(requests.adapters.BaseAdapter):
    """Keep proxy identity out of origin headers at every requests send.

    The delegated HTTPAdapter still derives HTTP/CONNECT proxy authentication
    from proxy settings. Its pools, TLS checks and SOCKS handling stay intact.
    """
    def __init__(self, delegate):
        super().__init__()
        self.delegate = delegate

    def send(self, request, **kwargs):
        sanitized = request.copy()
        sanitized.headers.pop("Proxy-Authorization", None)
        return self.delegate.send(sanitized, **kwargs)

    def close(self):
        # The Session owns the delegate and closes it after scope restoration.
        pass


class _HeadlessReadCancellation:
    """Poll this response's nonblocking SocketIO in its owner thread only.

    Requests/urllib3 retain HTTP framing, gzip decoding and pooled buffering.
    Before headers exist, requests' connect/read timeout still applies.
    """
    def __init__(self, cancel_event, total_timeout):
        self.cancel_event = cancel_event
        self.deadline = time.monotonic() + max(.001, float(total_timeout))
        self.restore = None

    def check(self):
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise TransportCancelled("下载已取消")
        if time.monotonic() >= self.deadline:
            raise TransportError("下载请求超过总时间限制")

    def bind(self, response, **_kwargs):
        self.close()
        raw = getattr(response, "raw", None)
        fp = getattr(getattr(raw, "_fp", None), "fp", None)
        io = getattr(fp, "raw", None)
        sock = getattr(io, "_sock", None)
        if sock is None:
            response.close()
            raise TransportConfigurationError("下载响应未提供可取消的独占网络连接")
        original_timeout = sock.gettimeout()
        original_readinto = io.readinto
        sock.setblocking(False)

        def readinto(buffer):
            # SocketIO is wrapped by the existing BufferedReader. Returning
            # only actual bytes keeps partial HTTP/chunk/TLS records intact.
            idle_deadline = (float("inf") if original_timeout is None else
                             time.monotonic() + original_timeout)
            while True:
                self.check()
                if time.monotonic() >= idle_deadline:
                    raise TransportError("下载读取超时")
                try:
                    return sock.recv_into(buffer)
                except ssl.SSLWantWriteError:
                    readers, writers = [], [sock]
                except (ssl.SSLWantReadError, BlockingIOError):
                    readers, writers = [sock], []
                select.select(readers, writers, [], min(.025, max(.001,
                              min(self.deadline, idle_deadline) - time.monotonic())))

        def restore():
            io.readinto = original_readinto
            try:
                sock.settimeout(original_timeout)
            except OSError:
                pass  # urllib3 may already have closed a failed connection.

        io.readinto = readinto
        self.restore = restore
        original = response.iter_content

        def chunks(*args, **kwargs):
            try:
                self.check()
                yield from original(*args, **kwargs)
                self.check()
            except BaseException:
                self.check()
                raise
            finally:
                self.close()

        response.iter_content = chunks
        return response

    def close(self):
        if self.restore is not None:
            restore, self.restore = self.restore, None
            restore()


@contextmanager
def download_session(session, cancel_event, total_timeout):
    """Temporarily adapt a real Session; injected protocol fakes remain usable."""
    if not isinstance(session, requests.Session):
        yield
        return
    if QCoreApplication.instance() is None:
        guard = _HeadlessReadCancellation(cancel_event, total_timeout)
        hooks = session.hooks.get("response", [])
        original = session.adapters.copy()
        safe_adapters = {}
        for prefix, existing in original.items():
            if prefix.lower().startswith(("http://", "https://")):
                wrapper = safe_adapters.setdefault(id(existing), _OriginSafeAdapter(existing))
                session.adapters[prefix] = wrapper
        session.hooks["response"] = [*hooks, guard.bind]
        try:
            guard.check()
            yield
        finally:
            session.hooks["response"] = hooks
            session.adapters = original
            guard.close()
        return
    adapter = StreamingDownloadAdapter(cancel_event, total_timeout)
    original = session.adapters.copy()
    # A session belongs to this lookup/worker, never shared across workers.
    for prefix in original:
        if prefix.lower().startswith(("http://", "https://")):
            session.adapters[prefix] = adapter
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    try:
        yield
    finally:
        session.adapters = original
        adapter.close()
