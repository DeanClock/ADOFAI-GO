"""Real local HTTP/TLS regression coverage for public-beta I/O fixes."""
from __future__ import annotations

import gzip
import json
import os
import ssl
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests
import shiboken6
from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import QApplication

from adofai_publisher import self_update, single_instance
from adofai_publisher.download_transport import download_session
from adofai_publisher.levellookup import DownloadCancelled, LevelLookup, LookupError
from adofai_publisher.lookup_transport import TransportError
from adofai_publisher.models import LevelInfo
from lookup_tls_material import write_tls_material, write_unrelated_ca
from test_lookup_transport import _ConnectProxy, _SocksProxy, _proxy, _in_thread


@pytest.fixture(autouse=True)
def local_environment(monkeypatch):
    for key in ("http_proxy", "https_proxy", "all_proxy", "no_proxy",
                "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
                "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("NO_PROXY", "*")


@pytest.fixture
def application():
    return QApplication.instance() or QApplication([])


@contextmanager
def serve(callback, tls=None):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args):
            pass

        def do_GET(self):
            self.server.calls.append((self.path, dict(self.headers), self.client_address))
            try:
                callback(self)
            except (OSError, ssl.SSLError):
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    server.calls = []
    server.release = threading.Event()
    if tls is not None:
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


def send(handler, payload, headers=None):
    handler.send_response(200)
    handler.send_header("Content-Length", str(len(payload)))
    for name, value in (headers or {}).items():
        handler.send_header(name, value)
    handler.end_headers()
    handler.wfile.write(payload)
    handler.wfile.flush()


def download(url, folder, event=None, timeout=3, setup=None, total_timeout=None):
    lookup = LevelLookup(timeout=timeout)
    lookup.session.trust_env = False
    if setup is not None:
        setup(lookup.session)
    try:
        return lookup.download_level(
            1, folder, level=LevelInfo(tuf_id=1, song="Synthetic", dl_link=url),
            organize=False, cancel_event=event or threading.Event(),
            total_timeout=total_timeout,
        )
    finally:
        lookup.close()


@pytest.mark.parametrize("phase", ["headers", "body"])
def test_qt_cancel_stalled_request_before_server_release(tmp_path, application, phase):
    entered, cancel = threading.Event(), threading.Event()

    def handler(h):
        if phase == "body":
            h.send_response(200)
            h.send_header("Content-Length", "100000")
            h.end_headers()
            h.wfile.write(b"{")
            h.wfile.flush()
        entered.set()
        h.server.release.wait(5)

    with serve(handler) as server:
        def stop():
            assert entered.wait(2)
            cancel.set()
        thread = threading.Thread(target=stop)
        thread.start()
        started = time.monotonic()
        with pytest.raises(DownloadCancelled):
            _in_thread(lambda: download(f"http://127.0.0.1:{server.server_port}/x",
                                       tmp_path, cancel), application)
        assert time.monotonic() - started < 1.5
        assert not server.release.is_set()
        assert list(tmp_path.iterdir()) == []
        thread.join(2)


def test_qt_slow_stream_is_not_an_idle_timeout(tmp_path, application):
    payload = b'{"angleData": [0]}'

    def handler(h):
        h.send_response(200)
        h.send_header("Content-Length", str(len(payload)))
        h.end_headers()
        for part in (payload[:1], payload[1:5], payload[5:]):
            h.wfile.write(part)
            h.wfile.flush()
            time.sleep(.2)

    with serve(handler) as server:
        target = _in_thread(lambda: download(f"http://127.0.0.1:{server.server_port}/x",
                                             tmp_path, timeout=.3), application)
        assert target.read_bytes() == payload


def test_qt_body_deadline_is_total_not_idle(tmp_path, application):
    def handler(h):
        h.send_response(200)
        h.send_header("Content-Length", "100000")
        h.end_headers()
        h.wfile.write(b"{")
        h.wfile.flush()
        h.server.release.wait(5)

    with serve(handler) as server:
        with pytest.raises(LookupError, match="总时间"):
            _in_thread(lambda: download(f"http://127.0.0.1:{server.server_port}/x",
                                       tmp_path, total_timeout=.25), application)
        assert not server.release.is_set()
        assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("trust", ["trusted", "untrusted", "hostname"])
def test_qt_download_tls_validation(tmp_path, application, trust):
    cert, key = write_tls_material(tmp_path)
    payload = b'{"angleData": [0]}'
    with serve(lambda h: send(h, payload), (cert, key)) as server:
        host = "127.0.0.1" if trust == "hostname" else "localhost"
        url = f"https://{host}:{server.server_port}/x"
        ca = write_unrelated_ca(tmp_path) if trust == "untrusted" else cert
        setup = lambda session: setattr(session, "verify", str(ca))
        if trust == "trusted":
            target = _in_thread(lambda: download(url, tmp_path, setup=setup), application)
            assert target.read_bytes() == payload
        else:
            with pytest.raises(LookupError, match="TLS"):
                _in_thread(lambda: download(url, tmp_path, setup=setup), application)
            assert server.calls == []


@pytest.mark.parametrize("scheme", ["http", "socks5h"])
def test_qt_proxy_auth_and_session_settings(tmp_path, application, scheme):
    handler = _ConnectProxy if scheme == "http" else _SocksProxy
    with serve(lambda h: send(h, b'{"angleData":[0]}')) as server, _proxy(
        handler, ("127.0.0.1", server.server_port)
    ) as proxy:
        proxy.auth = True
        def setup(session):
            session.proxies = {"http": f"{scheme}://synthetic:password@127.0.0.1:{proxy.server_address[1]}"}
        target = _in_thread(lambda: download("http://localhost/chart", tmp_path,
                                            setup=setup), application)
        assert target.read_bytes().startswith(b"{")
        assert proxy.calls


def _synthetic_proxy_url(proxy, scheme):
    credentials = ":".join(("synthetic", "password"))
    return f"{scheme}://{credentials}@127.0.0.1:{proxy.server_address[1]}"


def test_qt_socks_redirect_never_sends_proxy_identity_to_origin(application):
    def handler(h):
        if h.path == "/start":
            h.send_response(302)
            h.send_header("Location", "/end")
            h.send_header("Content-Length", "0")
            h.end_headers()
        else:
            send(h, b"{}")
    with serve(handler) as origin, _proxy(
        _SocksProxy, ("127.0.0.1", origin.server_port)
    ) as proxy:
        proxy.auth = True
        proxy_url = _synthetic_proxy_url(proxy, "socks5h")
        def fetch():
            session = requests.Session()
            session.trust_env = False
            session.proxies = {"http": proxy_url}
            try:
                with download_session(session, threading.Event(), 3):
                    response = session.get(f"http://localhost:{origin.server_port}/start",
                                           stream=True, timeout=2)
                    try:
                        assert response.content == b"{}"
                    finally:
                        response.close()
            finally:
                session.close()
        _in_thread(fetch, application)
        paths = [entry[0] for entry in origin.calls]
        credential_header_present = ["Proxy-Authorization" in entry[1] for entry in origin.calls]
        assert paths == ["/start", "/end"]
        assert credential_header_present == [False, False]
        assert proxy.calls


def test_headless_redirect_sanitizes_requests_rebuild_and_keeps_http_proxy_auth():
    # PySocks is optional and absent in this environment. Exercise requests'
    # actual rebuild_proxies header mutation over a real direct redirect, and
    # separately prove standard HTTP proxy authentication still works.
    def handler(h):
        if h.path == "/start":
            h.send_response(302)
            h.send_header("Location", "/end")
            h.send_header("Content-Length", "0")
            h.end_headers()
        else:
            send(h, b"{}")
    with serve(handler) as origin, _proxy(_ConnectProxy, None) as proxy:
        proxy.auth = True
        proxy_url = _synthetic_proxy_url(proxy, "http")
        code = r'''
import sys, threading
import requests
from PySide6.QtCore import QCoreApplication
from adofai_publisher.download_transport import download_session
assert QCoreApplication.instance() is None
inherited_header=[]
class InheritedRebuildSession(requests.Session):
    def rebuild_proxies(self, prepared, proxies):
        # Produce the exact inherited SOCKS header bug, keeping this fixture's
        # wire route direct because the optional PySocks module is unavailable.
        super().rebuild_proxies(prepared, {'http':sys.argv[2].replace('http:', 'socks5h:', 1)})
        inherited_header.append('Proxy-Authorization' in prepared.headers)
        return {}
s=InheritedRebuildSession();s.trust_env=False
original=s.adapters.copy()
try:
    with download_session(s,threading.Event(),3):
        r=s.get(sys.argv[1]+'/start',stream=True,timeout=2)
        try:
            assert r.content==b'{}'
        finally:
            r.close()
    assert inherited_header==[True]
    assert s.adapters==original
finally:
    s.close()
s=requests.Session();s.trust_env=False;s.proxies={'http':sys.argv[2]}
try:
    with download_session(s,threading.Event(),3):
        r=s.get('http://synthetic.invalid/path',stream=True,timeout=2)
        try:
            assert r.content==b'{"proxy": true}'
        finally:
            r.close()
finally:
    s.close()
print('origin-headers-safe')
'''
        result = subprocess.run([sys.executable, "-c", code,
                                 f"http://localhost:{origin.server_port}", proxy_url],
                                capture_output=True, text=True, timeout=10)
        assert result.returncode == 0, result.stdout + result.stderr
        assert result.stdout.strip() == "origin-headers-safe"
        assert result.stderr == ""
        paths = [entry[0] for entry in origin.calls]
        credential_header_present = ["Proxy-Authorization" in entry[1] for entry in origin.calls]
        assert paths == ["/start", "/end"]
        assert credential_header_present == [False, False]
        authenticated_at_proxy = any(
            any(header.lower().startswith(b"proxy-authorization:") for header in call[1])
            for call in proxy.calls
        )
        assert authenticated_at_proxy


def test_qt_redirect_keeps_cookies_and_strips_cross_host_authorization(application):
    def destination(h):
        send(h, b"ok")
    with serve(destination) as second:
        def redirect(h):
            h.send_response(302)
            h.send_header("Location", "/middle" if h.path == "/start" else
                          f"http://localhost:{second.server_port}/end")
            h.send_header("Set-Cookie", "from_first=private; Path=/")
            h.send_header("Content-Length", "0")
            h.end_headers()
        with serve(redirect) as first:
            def request():
                session = requests.Session()
                session.trust_env = False
                session.headers["Authorization"] = "Bearer synthetic"
                with download_session(session, threading.Event(), 3):
                    response = session.get(f"http://127.0.0.1:{first.server_port}/start", stream=True)
                    try:
                        assert response.content == b"ok"
                    finally:
                        response.close()
                session.close()
            _in_thread(request, application)
        assert first.calls[0][1]["Authorization"] == "Bearer synthetic"
        assert first.calls[1][1]["Cookie"] == "from_first=private"
        assert first.calls[1][1]["Authorization"] == "Bearer synthetic"
        assert "Authorization" not in second.calls[0][1]
        assert "Cookie" not in second.calls[0][1]


@pytest.mark.parametrize("compressed", [False, True])
def test_checksum_rejects_actual_bytes_with_unknown_length_before_eof(monkeypatch, compressed):
    prefix = ("b" * 64 + "\n").encode() + b"x" * (self_update.MAX_CHECKSUM_BYTES - 64)
    assert len(prefix) == self_update.MAX_CHECKSUM_BYTES + 1
    payload = gzip.compress(prefix) if compressed else prefix
    sent = threading.Event()

    def handler(h):
        h.send_response(200)
        if compressed:
            h.send_header("Content-Encoding", "gzip")
        h.send_header("Connection", "close")
        h.end_headers()
        h.wfile.write(payload)
        h.wfile.flush()
        sent.set()
        h.server.release.wait(5)

    with serve(handler) as server:
        result, ended = [], threading.Event()
        def fetch():
            try:
                self_update.fetch_checksum({"url": f"http://127.0.0.1:{server.server_port}/x"})
            except Exception as exc:
                result.append(exc)
            finally:
                ended.set()
        thread = threading.Thread(target=fetch)
        thread.start()
        try:
            assert sent.wait(2)
            assert ended.wait(.8)
            assert isinstance(result[0], self_update.SelfUpdateError)
            assert "过大" in str(result[0])
        finally:
            server.release.set()
            thread.join(3)


@pytest.mark.parametrize("tls", [False, True])
def test_headless_real_cancel_and_pool_reuse_in_fresh_process(tmp_path, tls):
    material = write_tls_material(tmp_path) if tls else None
    payload = b'{"angleData":[0]}'
    def handler(h):
        if h.path == "/stall":
            h.send_response(200)
            h.send_header("Content-Length", "100000")
            h.end_headers()
            h.wfile.write(b"{")
            h.wfile.flush()
            h.server.release.wait(6)
        elif h.path == "/slow":
            h.send_response(200)
            h.send_header("Content-Length", str(len(payload)))
            h.end_headers()
            for part in (payload[:1], payload[1:5], payload[5:]):
                h.wfile.write(part)
                h.wfile.flush()
                time.sleep(.1)
        else:
            send(h, payload)
    with serve(handler, material) as server:
        url = f"{'https' if tls else 'http'}://localhost:{server.server_port}"
        code = r'''
import json, pathlib, sys, threading, time
import requests
from PySide6.QtCore import QCoreApplication
from adofai_publisher.download_transport import download_session
from adofai_publisher.lookup_transport import TransportCancelled, TransportError
assert QCoreApplication.instance() is None
s=requests.Session();s.trust_env=False
if sys.argv[3] != '-':s.verify=sys.argv[3]
event=threading.Event()
original=s.adapters.copy();hooks=s.hooks['response']
with download_session(s,event,3):
    first=s.get(sys.argv[1]+'/ok',stream=True,timeout=3)
    assert first.content == b'{"angleData":[0]}'
    first.close()
assert s.adapters == original and s.hooks['response'] is hooks
event.set()
# A completed attempt must not leave a stale cancellation hook in the pool.
second=s.get(sys.argv[1]+'/ok',stream=True,timeout=3)
assert second.content == b'{"angleData":[0]}'
second.close()
event=threading.Event()
with download_session(s,event,2):
    started=time.monotonic()
    slow=s.get(sys.argv[1]+'/slow',stream=True,timeout=.15)
    try:
        assert slow.content == b'{"angleData":[0]}'
        assert time.monotonic()-started > .15
    finally:
        slow.close()
timer=threading.Timer(.2,event.set)
with download_session(s,event,3):
    stalled=s.get(sys.argv[1]+'/stall',stream=True,timeout=3)
    timer.start();started=time.monotonic()
    try:
        next(stalled.iter_content(65536))
        raise AssertionError('cancel not raised')
    except TransportCancelled:
        assert time.monotonic()-started < .7
    finally:
        stalled.close();timer.join()
with download_session(s,threading.Event(),.2):
    timed=s.get(sys.argv[1]+'/stall',stream=True,timeout=3)
    try:
        next(timed.iter_content(65536))
        raise AssertionError('deadline not enforced')
    except TransportError as error:
        assert '总时间' in str(error)
    finally:
        timed.close()
s.close()
assert QCoreApplication.instance() is None
assert not any(t.name=='download-read-cancellation' for t in threading.enumerate())
print('headless-ok')
'''
        result = subprocess.run([sys.executable, "-c", code, url, str(tmp_path),
                                 str(material[0]) if tls else "-"],
                                capture_output=True, text=True, timeout=10)
        assert result.returncode == 0, result.stdout + result.stderr
        assert result.stdout.strip() == "headless-ok"
        assert result.stderr == ""
        assert server.calls[0][2] == server.calls[1][2]
        assert not server.release.is_set()


@pytest.mark.parametrize("kind", ["cancel", "deadline", "gzip_limit"])
def test_qt_update_checksum_stream_cancel_budget_and_decoded_cap(application, kind):
    entered = threading.Event()
    cancel = threading.Event()
    def handler(h):
        h.send_response(200)
        if kind == "gzip_limit":
            h.send_header("Content-Encoding", "gzip")
        h.send_header("Connection", "close")
        h.end_headers()
        payload = (gzip.compress(b"a" * (self_update.MAX_CHECKSUM_BYTES + 1))
                   if kind == "gzip_limit" else b"a")
        h.wfile.write(payload)
        h.wfile.flush()
        entered.set()
        h.server.release.wait(5)
    with serve(handler) as server:
        timer = threading.Timer(.2, cancel.set)
        if kind == "cancel":
            timer.start()
        try:
            def fetch():
                return self_update.fetch_checksum(
                    {"url": f"http://127.0.0.1:{server.server_port}/x"},
                    cancel_event=cancel,
                    total_timeout=.3 if kind == "deadline" else 3,
                )
            expected = self_update.SelfUpdateCancelled if kind == "cancel" else self_update.SelfUpdateError
            with pytest.raises(expected, match={"cancel": "取消", "deadline": "总时间", "gzip_limit": "过大"}[kind]):
                _in_thread(fetch, application)
            assert entered.is_set() and not server.release.is_set()
        finally:
            if timer.is_alive():
                timer.join(1)


def test_update_partial_cleanup_keeps_unowned_preexisting_part(tmp_path):
    source = tmp_path / "source.exe"
    source.write_bytes(b"synthetic update")
    destination = tmp_path / "new.exe"
    unowned = destination.with_name(destination.name + ".part")
    unowned.write_bytes(b"another attempt")
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(self_update.SelfUpdateCancelled):
        self_update.download_file({"url": str(source), "local": True},
                                  destination, cancel_event=cancel)
    assert unowned.read_bytes() == b"another attempt"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["new.exe.part", "source.exe"]


def test_qt_unsupported_proxy_does_not_fall_back_to_direct(tmp_path, application):
    with serve(lambda h: send(h, b"{}")) as server:
        def setup(session):
            session.proxies = {"http": "https://127.0.0.1:9"}
        with pytest.raises(LookupError, match="代理"):
            _in_thread(lambda: download(f"http://127.0.0.1:{server.server_port}",
                                       tmp_path, setup=setup), application)
        assert server.calls == []


def test_qt_session_subclass_specific_mount_and_native_cleanup(application):
    class InstrumentedSession(requests.Session):
        calls = 0
        def get(self, *args, **kwargs):
            self.calls += 1
            return super().get(*args, **kwargs)
    with serve(lambda h: send(h, b"ok")) as server:
        url = f"http://127.0.0.1:{server.server_port}/x"
        def request():
            session = InstrumentedSession()
            session.trust_env = False
            sentinel = requests.adapters.HTTPAdapter()
            session.mount(url, sentinel)
            original = session.adapters.copy()
            try:
                with download_session(session, threading.Event(), 3):
                    adapter = session.get_adapter(url)
                    assert adapter is not sentinel
                    response = session.get(url, stream=True)
                    manager = adapter.manager
                    try:
                        assert response.content == b"ok"
                    finally:
                        response.close()
                    assert adapter.streams == []
                assert session.calls == 1
                assert session.adapters == original
                assert adapter.manager is None
                assert not shiboken6.isValid(manager)
            finally:
                session.close()
        _in_thread(request, application)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows mutex")
def test_singleton_takeover_remains_exclusive_to_other_threads():
    scope = "Local\\AdofaiGO.io." + uuid.uuid4().hex
    first = single_instance.SingleInstanceGuard(scope)
    stop, ready = threading.Event(), threading.Event()
    def owner():
        assert first.acquire()
        ready.set()
        stop.wait(3)
        first.close()
    thread = threading.Thread(target=owner)
    thread.start()
    assert ready.wait(2)
    native = single_instance.SingleInstanceGuard(scope)
    original = native._native.kernel
    class Boundary:
        def __getattr__(self, name):
            return getattr(original, name)
        def SetEvent(self, event):
            stop.set()
            thread.join(2)
            return original.SetEvent(event)
    import types
    native._native = types.SimpleNamespace(
        kernel=Boundary(), user_sid=native._native.user_sid,
        create_event=native._native.create_event, create_mutex=native._native.create_mutex,
    )
    try:
        assert native.acquire()
        observed = []
        def compete():
            other = single_instance.SingleInstanceGuard(scope)
            try:
                observed.append(other.acquire())
            finally:
                other.close()
        observer = threading.Thread(target=compete)
        observer.start()
        observer.join(2)
        assert observed == [False]
    finally:
        stop.set()
        thread.join(3)
        native.close()
        first.close()
