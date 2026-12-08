"""Public-beta fault injection; synthetic files and unique native IPC only.

Deliberately keep discovered regressions red until production is fixed.
"""
from __future__ import annotations

import sys
import threading
import types
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from adofai_publisher import single_instance
from adofai_publisher import self_update


WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="Windows native IPC")


@WINDOWS
@pytest.mark.parametrize("owner_exit", ["released", "abandoned"])
def test_singleton_takes_over_when_owner_exits_between_busy_probe_and_activation(owner_exit):
    """A real kernel timeout precedes a real owner exit, without timing luck."""
    scope = "Local\\AdofaiGO.beta.deep." + uuid.uuid4().hex
    owner = single_instance.SingleInstanceGuard(scope)
    ready, stop, stopped = threading.Event(), threading.Event(), threading.Event()
    errors = []

    def hold_owner():
        try:
            assert owner.acquire()
            ready.set()
            assert stop.wait(5)
            if owner_exit == "released":
                owner.close()
        except BaseException as exc:
            errors.append(exc)
        finally:
            stopped.set()

    thread = threading.Thread(target=hold_owner, daemon=True)
    thread.start()
    contender = single_instance.SingleInstanceGuard(scope)
    native = contender._native
    probes = []

    class KernelBoundary:
        def __getattr__(self, name):
            return getattr(native.kernel, name)

        def WaitForSingleObject(self, handle, milliseconds):
            result = native.kernel.WaitForSingleObject(handle, milliseconds)
            probes.append(result)
            if result == single_instance._WAIT_TIMEOUT and len(probes) == 1:
                stop.set()
                assert stopped.wait(5)
                thread.join(2)  # A dead owner thread produces WAIT_ABANDONED.
                assert not thread.is_alive()
            return result

    contender._native = types.SimpleNamespace(
        kernel=KernelBoundary(), user_sid=native.user_sid,
        create_event=native.create_event, create_mutex=native.create_mutex,
    )
    try:
        assert ready.wait(5)
        acquired = contender.acquire()
        assert not errors
        assert probes[0] == single_instance._WAIT_TIMEOUT
        # A fresh observer can acquire: no GUI remains to receive activation.
        observer = single_instance.SingleInstanceGuard(scope)
        try:
            assert observer.acquire()
        finally:
            observer.close()
        assert acquired, "launch was discarded although the previous GUI owner has exited"
    finally:
        stop.set()
        thread.join(6)
        contender.close()
        owner.close()


def test_checksum_body_budget_rejects_before_waiting_for_remote_eof(monkeypatch):
    """MAX_CHECKSUM_BYTES must bound reception, not inspect an eager full body."""
    prefix_sent, finish_body, returned = threading.Event(), threading.Event(), threading.Event()
    prefix = b"a" * (self_update.MAX_CHECKSUM_BYTES * 2)
    errors = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(prefix) + 1))
            self.end_headers()
            try:
                self.wfile.write(prefix)
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                # A reader may reject the oversized Content-Length immediately.
                prefix_sent.set()
                return
            prefix_sent.set()
            assert finish_body.wait(5)
            try:
                self.wfile.write(b"x")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass  # A bounded reader should close before the final byte.

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    serving = threading.Thread(target=server.serve_forever, daemon=True)
    serving.start()
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setattr(self_update, "HTTP_TIMEOUT", (1.0, 2.0))

    def fetch():
        try:
            self_update.fetch_checksum({"url": f"http://127.0.0.1:{server.server_port}/checksum"})
        except BaseException as exc:
            errors.append(exc)
        finally:
            returned.set()

    worker = threading.Thread(target=fetch, daemon=True)
    worker.start()
    try:
        assert prefix_sent.wait(3)
        rejected_before_eof = returned.wait(0.4)
    finally:
        finish_body.set()
        worker.join(4)
        server.shutdown()
        server.server_close()
        serving.join(2)
    assert not worker.is_alive()
    assert len(errors) == 1 and isinstance(errors[0], self_update.SelfUpdateError)
    assert "过大" in str(errors[0])
    assert rejected_before_eof, "checksum body already exceeded the cap but fetch still awaited EOF"


def test_checksum_remote_budget_counts_bytes_consistently_with_local_file(monkeypatch, tmp_path):
    """A decoded multibyte response must not evade the documented byte limit."""
    digest = "b" * 64
    text = digest + "  package.exe\n" + ("界" * (self_update.MAX_CHECKSUM_BYTES // 2))
    assert len(text) < self_update.MAX_CHECKSUM_BYTES < len(text.encode("utf-8"))
    local = tmp_path / "oversized.sha256"
    local.write_text(text, encoding="utf-8")
    with pytest.raises(self_update.SelfUpdateError, match="过大"):
        self_update.fetch_checksum({"local": True, "url": str(local)})

    class Response:
        def __init__(self):
            self.text = text
            self.content = text.encode("utf-8")
            self.headers = {"Content-Length": str(len(self.content)), "Content-Type": "text/plain; charset=utf-8"}
            self.encoding = "utf-8"
            self.closed = False

        def iter_content(self, chunk_size=8192, **_kwargs):
            for offset in range(0, len(self.content), chunk_size):
                yield self.content[offset:offset + chunk_size]

        def close(self):
            self.closed = True

    response = Response()
    monkeypatch.setattr(self_update, "_http_get", lambda *_args, **_kwargs: response)
    try:
        with pytest.raises(self_update.SelfUpdateError, match="过大"):
            self_update.fetch_checksum({"url": "https://synthetic.invalid/oversized.sha256"})
    finally:
        assert response.closed
