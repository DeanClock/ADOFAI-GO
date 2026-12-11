import base64
import json
import select
import socket
import socketserver
import ssl
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest
import requests
from PySide6.QtCore import QObject, QThread, QTimer, Signal, Slot, Qt
from PySide6.QtNetwork import QNetworkProxy, QNetworkReply
from PySide6.QtWidgets import QApplication

from adofai_publisher import levellookup
from adofai_publisher.levellookup import (
    LevelLookup,
    LookupCancelled,
    LookupConfigurationError,
    LookupError,
)
from adofai_publisher.lookup_transport import (
    CancelableLookupTransport,
    TransportCancelled,
    TransportConfigurationError,
    TransportError,
    _network_proxy,
    _ssl_configuration,
)
from lookup_tls_material import write_tls_material, write_unrelated_ca


@pytest.fixture(autouse=True)
def synthetic_environment(monkeypatch):
    for name in (
        "http_proxy", "https_proxy", "all_proxy", "no_proxy",
        "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
        "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "*")


@pytest.fixture(scope="module")
def application():
    return QApplication.instance() or QApplication([])


class _Task(QObject):
    finished = Signal()

    def __init__(self, callback):
        super().__init__()
        self.callback = callback
        self.result = None
        self.error = None

    @Slot()
    def run(self):
        try:
            self.result = self.callback()
        except BaseException as error:
            self.error = error
        finally:
            self.finished.emit()


def _in_thread(callback, application):
    thread = QThread()
    task = _Task(callback)
    task.moveToThread(thread)
    thread.started.connect(task.run)
    task.finished.connect(thread.quit, Qt.ConnectionType.DirectConnection)
    thread.finished.connect(task.deleteLater)
    thread.start()
    # CI 的冷启动与 Qt TLS 初始化可能超过六秒；单用例仍有 120 秒硬超时。
    # 这里只放宽测试夹具等待，网络自身的 deadline/cancel 断言保持不变。
    assert thread.wait(30000), "synthetic lookup did not stop within thirty seconds"
    if task.error is not None:
        raise task.error
    return task.result


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.calls = []
        self.started_request = threading.Event()
        self.body_started = threading.Event()
        self.release = threading.Event()
        self.mode = "json"
        self.status = 200
        self.payload = {"results": [{"id": 17, "song": "Synthetic"}]}
        self.delay = 0


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        self.server.calls.append((self.path, dict(self.headers)))
        self.server.started_request.set()
        if self.server.delay:
            self.server.release.wait(self.server.delay)
        if self.server.mode == "headers":
            self.server.release.wait(5)
        if self.server.mode == "redirect":
            self.send_response(302)
            self.send_header("Location", "/redirected")
            self.end_headers()
            return
        status = 404 if self.path.startswith("/v2/database/levels/123") else self.server.status
        self.send_response(status)
        payload = json.dumps(self.server.payload).encode("utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        try:
            if self.server.mode == "body":
                self.wfile.write(payload[:1])
                self.wfile.flush()
                self.server.body_started.set()
                self.server.release.wait(5)
                self.wfile.write(payload[1:])
            elif self.server.mode == "invalid":
                self.wfile.write(b"x" * len(payload))
            else:
                self.wfile.write(payload)
        except (OSError, ssl.SSLError):
            pass


@contextmanager
def _server(tls=None):
    server = _Server()
    if tls:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(str(tls[0]), str(tls[1]))
        server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.release.set()
        server.shutdown()
        server.server_close()
        thread.join(2)


def _lookup(server, monkeypatch, application, query="test", event=None):
    monkeypatch.setattr(levellookup, "BASE_URL", f"http://127.0.0.1:{server.server_port}")
    cancel_event = event or threading.Event()

    def search():
        lookup = LevelLookup()
        try:
            return lookup.search(query, limit=7, cancel_event=cancel_event)
        finally:
            lookup.close()

    return _in_thread(search, application)


def test_lookup_query_headers_and_no_netrc(monkeypatch, application):
    monkeypatch.setattr(requests.sessions, "get_netrc_auth", lambda *_: pytest.fail("netrc accessed"))
    with _server() as server:
        assert _lookup(server, monkeypatch, application, "合成 + / &")[0].tuf_id == 17
        path, headers = server.calls[0]
        assert parse_qs(urlparse(path).query) == {"query": ["合成 + / &"], "limit": ["7"]}
        assert headers["User-Agent"] == levellookup.USER_AGENT
        assert headers["Accept"] == "application/json"
        assert headers["Origin"] == "https://tuforums.com"
        assert headers["Referer"] == "https://tuforums.com/"


def test_numeric_fallback_and_status(monkeypatch, application):
    with _server() as server:
        assert _lookup(server, monkeypatch, application, "123")[0].tuf_id == 17
        assert len(server.calls) == 2
        assert server.calls[0][0] == "/v2/database/levels/123"
        server.status = 500
        with pytest.raises(LookupError, match="500"):
            _lookup(server, monkeypatch, application)


@pytest.mark.parametrize("mode", ["headers", "body"])
def test_cancellation_aborts_inflight_request(mode, monkeypatch, application):
    with _server() as server:
        server.mode = mode
        cancelled = threading.Event()

        def cancel():
            ready = server.body_started if mode == "body" else server.started_request
            assert ready.wait(3)
            cancelled.set()

        canceller = threading.Thread(target=cancel)
        canceller.start()
        started = time.monotonic()
        with pytest.raises(LookupCancelled):
            _lookup(server, monkeypatch, application, "123", cancelled)
        assert time.monotonic() - started < 6
        canceller.join(2)
        assert len(server.calls) == 1


def test_cancel_before_request_never_connects(monkeypatch, application):
    with _server() as server:
        cancelled = threading.Event()
        cancelled.set()
        with pytest.raises(LookupCancelled):
            _lookup(server, monkeypatch, application, event=cancelled)
        assert server.calls == []


def test_invalid_json(monkeypatch, application):
    with _server() as server:
        server.mode = "invalid"
        with pytest.raises(LookupError, match="无法解析"):
            _lookup(server, monkeypatch, application)


def _transport_get(url, application, session=None, timeout=20):
    def fetch():
        active_session = session or requests.Session()
        transport = CancelableLookupTransport(active_session, timeout)
        try:
            return transport.get(url, None, threading.Event())
        finally:
            transport.close()
            active_session.close()

    return _in_thread(fetch, application)


def test_deadline_includes_response_body(application):
    with _server() as server:
        server.mode = "body"
        with pytest.raises(TransportError, match="超时"):
            _transport_get(f"http://127.0.0.1:{server.server_port}", application, timeout=0.15)


def test_redirect_limit(application):
    with _server() as server:
        server.mode = "redirect"
        session = requests.Session()
        session.max_redirects = 1
        with pytest.raises(TransportError, match="重定向"):
            _transport_get(f"http://127.0.0.1:{server.server_port}", application, session)
        assert len(server.calls) == 2


def test_redirects_share_total_deadline(application):
    with _server() as server:
        server.mode = "redirect"
        server.delay = 0.35
        with pytest.raises(TransportError, match="超时"):
            _transport_get(f"http://127.0.0.1:{server.server_port}", application, timeout=0.6)
        assert len(server.calls) == 2


def test_thread_quit_cleans_unfinished_reply(application):
    with _server() as server:
        server.mode = "headers"

        def fetch():
            transport = CancelableLookupTransport(requests.Session())
            manager = transport._manager
            QTimer.singleShot(100, lambda: QThread.currentThread().quit())
            try:
                with pytest.raises(TransportError, match="完成前停止"):
                    transport.get(f"http://127.0.0.1:{server.server_port}", None, threading.Event())
                assert manager.findChildren(QNetworkReply) == []
            finally:
                transport.close()
            return transport._manager

        assert _in_thread(fetch, application) is None


def test_default_callers_do_not_create_qt_transport(monkeypatch):
    class Response:
        status_code = 200

        def json(self):
            return {"results": [{"id": 17, "song": "Synthetic"}]}

    monkeypatch.setattr(CancelableLookupTransport, "__init__", lambda *_: pytest.fail("Qt transport created"))
    lookup = LevelLookup()
    monkeypatch.setattr(lookup.session, "get", lambda *_args, **_kwargs: Response())
    assert lookup.search("synthetic")[0].tuf_id == 17
    lookup.close()


@pytest.mark.parametrize("expired", [False, True])
def test_tls_custom_ca_and_expiry(tmp_path, monkeypatch, application, expired):
    certificate, private_key = write_tls_material(tmp_path, expired)
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(certificate))
    with _server((certificate, private_key)) as server:
        url = f"https://localhost:{server.server_port}"
        if expired:
            with pytest.raises(TransportError, match="TLS"):
                _transport_get(url, application)
        else:
            assert _transport_get(url, application).status_code == 200


def test_tls_rejects_untrusted_and_hostname_mismatch(tmp_path, monkeypatch, application):
    certificate, private_key = write_tls_material(tmp_path)
    with _server((certificate, private_key)) as server:
        with pytest.raises(TransportError, match="TLS"):
            _transport_get(f"https://localhost:{server.server_port}", application)
        monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(write_unrelated_ca(tmp_path)))
        with pytest.raises(TransportError, match="TLS"):
            _transport_get(f"https://localhost:{server.server_port}", application)
        monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(certificate))
        with pytest.raises(TransportError, match="TLS"):
            _transport_get(f"https://127.0.0.1:{server.server_port}", application)


def test_tls_ca_precedence_and_unsupported_settings(tmp_path, monkeypatch, application):
    certificate, _private_key = write_tls_material(tmp_path)
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(certificate))
    monkeypatch.setenv("CURL_CA_BUNDLE", str(tmp_path / "missing.pem"))
    session = requests.Session()
    assert session.merge_environment_settings("https://localhost", {}, False, None, None)["verify"] == str(certificate)
    assert _ssl_configuration(str(certificate), None).caCertificates()
    for verify in (False, str(tmp_path), str(tmp_path / "missing.pem")):
        with pytest.raises(TransportConfigurationError):
            _ssl_configuration(verify, None)
    with pytest.raises(TransportConfigurationError):
        _ssl_configuration(True, "synthetic-client.pem")


@pytest.mark.parametrize("scheme", ["https", "socks4", "ftp"])
def test_unsupported_proxy_never_connects(scheme, application):
    session = requests.Session()
    session.trust_env = False
    session.proxies = {"http": f"{scheme}://synthetic:secret@127.0.0.1:9"}
    with pytest.raises(TransportConfigurationError) as error:
        _transport_get("http://127.0.0.1:9", application, session)
    assert "secret" not in str(error.value)


def test_proxy_environment_selection_and_no_proxy(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "localhost,.synthetic.test")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:12345")
    monkeypatch.setenv("HTTPS_PROXY", "socks5h://127.0.0.1:23456")
    session = requests.Session()
    for url, expected in (
        ("http://localhost:123", QNetworkProxy.ProxyType.NoProxy),
        ("https://child.synthetic.test", QNetworkProxy.ProxyType.NoProxy),
        ("http://other.invalid", QNetworkProxy.ProxyType.HttpProxy),
        ("https://other.invalid", QNetworkProxy.ProxyType.Socks5Proxy),
    ):
        settings = session.merge_environment_settings(url, {}, False, None, None)
        assert _network_proxy(url, settings["proxies"]).type() == expected


def _relay(connection, upstream, stopped):
    connection.settimeout(2)
    upstream.settimeout(2)
    while not stopped.is_set():
        readable, _writeable, _exceptional = select.select([connection, upstream], [], [], 0.1)
        for source in readable:
            try:
                payload = source.recv(65536)
                if not payload:
                    return
                (upstream if source is connection else connection).sendall(payload)
            except OSError:
                return


class _ProxyServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


@contextmanager
def _proxy(handler, target):
    server = _ProxyServer(("127.0.0.1", 0), handler)
    server.target = target
    server.calls = []
    server.stopped = threading.Event()
    server.auth = False
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.stopped.set()
        server.shutdown()
        server.server_close()
        thread.join(2)


class _ConnectProxy(socketserver.StreamRequestHandler):
    def handle(self):
        line = self.rfile.readline().decode("ascii")
        headers = []
        while True:
            header = self.rfile.readline()
            if header in (b"\r\n", b"\n", b""):
                break
            headers.append(header)
        self.server.calls.append((line, headers))
        if self.server.auth:
            expected = b"Proxy-Authorization: Basic " + base64.b64encode(b"synthetic:password")
            if not any(header.rstrip() == expected for header in headers):
                self.wfile.write(b'HTTP/1.1 407 Proxy Authentication Required\r\nProxy-Authenticate: Basic realm="synthetic"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')
                return
        if line.startswith("CONNECT "):
            with socket.create_connection(self.server.target, timeout=2) as upstream:
                self.wfile.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
                self.wfile.flush()
                _relay(self.connection, upstream, self.server.stopped)
        else:
            payload = b'{"proxy": true}'
            self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Length: 15\r\nConnection: close\r\n\r\n" + payload)


def _read_exact(stream, count):
    payload = stream.read(count)
    if len(payload) != count:
        raise OSError("synthetic peer closed")
    return payload


class _SocksProxy(socketserver.StreamRequestHandler):
    def handle(self):
        version, method_count = _read_exact(self.rfile, 2)
        assert version == 5
        methods = _read_exact(self.rfile, method_count)
        self.wfile.write(b"\x05\x02" if self.server.auth else b"\x05\x00")
        self.wfile.flush()
        if self.server.auth:
            assert 2 in methods
            assert _read_exact(self.rfile, 1) == b"\x01"
            username = _read_exact(self.rfile, _read_exact(self.rfile, 1)[0])
            password = _read_exact(self.rfile, _read_exact(self.rfile, 1)[0])
            assert (username, password) == (b"synthetic", b"password")
            self.wfile.write(b"\x01\x00")
            self.wfile.flush()
        version, command, reserved, address_type = _read_exact(self.rfile, 4)
        assert (version, command, reserved) == (5, 1, 0)
        count = {1: 4, 4: 16}.get(address_type)
        if address_type == 3:
            count = _read_exact(self.rfile, 1)[0]
        address = _read_exact(self.rfile, count)
        _read_exact(self.rfile, 2)
        self.server.calls.append((address_type, address))
        with socket.create_connection(self.server.target, timeout=2) as upstream:
            self.wfile.write(b"\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x00")
            self.wfile.flush()
            _relay(self.connection, upstream, self.server.stopped)


def test_http_forward_proxy(application):
    with _proxy(_ConnectProxy, None) as proxy:
        session = requests.Session()
        session.trust_env = False
        session.proxies = {"http": f"http://127.0.0.1:{proxy.server_address[1]}"}
        response = _transport_get("http://synthetic.invalid/path", application, session)
        assert response.json() == {"proxy": True}
        assert proxy.calls[0][0].startswith("GET http://synthetic.invalid/path ")


@pytest.mark.parametrize("handler,scheme", [(_ConnectProxy, "http"), (_SocksProxy, "socks5h")])
def test_proxy_authentication(handler, scheme, application):
    with _server() as server, _proxy(handler, ("127.0.0.1", server.server_port)) as proxy:
        proxy.auth = True
        session = requests.Session()
        session.trust_env = False
        session.proxies = {"http": f"{scheme}://synthetic:password@127.0.0.1:{proxy.server_address[1]}"}
        assert _transport_get("http://localhost/path", application, session).status_code == 200


def test_proxy_rejected_credentials_do_not_loop_or_leak(application):
    with _proxy(_ConnectProxy, None) as proxy:
        proxy.auth = True
        session = requests.Session()
        session.trust_env = False
        session.proxies = {"http": f"http://synthetic:secret@127.0.0.1:{proxy.server_address[1]}"}
        with pytest.raises(TransportError) as error:
            _transport_get("http://synthetic.invalid/path", application, session)
        assert "secret" not in str(error.value)
        assert len(proxy.calls) <= 3


def test_https_connect_proxy(tmp_path, monkeypatch, application):
    certificate, private_key = write_tls_material(tmp_path)
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(certificate))
    with _server((certificate, private_key)) as server, _proxy(
        _ConnectProxy, ("127.0.0.1", server.server_port)
    ) as proxy:
        session = requests.Session()
        session.proxies = {"https": f"http://127.0.0.1:{proxy.server_address[1]}"}
        response = _transport_get(f"https://localhost:{server.server_port}/path", application, session)
        assert response.status_code == 200
        assert proxy.calls[0][0].startswith("CONNECT localhost:")


@pytest.mark.parametrize("scheme,address_type", [("socks5", (1, 4)), ("socks5h", (3,))])
def test_socks_dns_handshake(scheme, address_type, application):
    with _server() as server, _proxy(_SocksProxy, ("127.0.0.1", server.server_port)) as proxy:
        session = requests.Session()
        session.trust_env = False
        session.proxies = {"http": f"{scheme}://127.0.0.1:{proxy.server_address[1]}"}
        response = _transport_get(f"http://localhost:{server.server_port}/path", application, session)
        assert response.status_code == 200
        assert proxy.calls[0][0] in address_type
        if scheme == "socks5h":
            assert proxy.calls[0][1] == b"localhost"
