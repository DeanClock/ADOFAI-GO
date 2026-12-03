"""Bounded installer handoff and early restart exclusion (no Qt dependency)."""
from __future__ import annotations

import ctypes
import json
import logging
import os
import subprocess
from pathlib import Path
import sys
import tempfile
import threading
import time
from typing import Callable

from .config import base_dir
from .single_instance import _WindowsObjects, _WAIT_ABANDONED, _WAIT_OBJECT_0, _WAIT_TIMEOUT

HANDOFF_SECONDS = 15.0
RESULT_NAME = "update-install-result.json"
CURRENT_NAME = "update-install-current.json"
ABORT_NAME = "update-install-abort.json"
FALLBACK_GLOB = RESULT_NAME + ".helper-*.json"
TERMINAL_STATES = frozenset({"complete", "failed", "handoff-failed", "restart-failed"})
# Test-only observation point: called when the cross-process result lock is
# observed busy. Production leaves it unset; a deterministic race test uses it
# to prove the competing writer actually reached the lock before releasing a
# paused helper.
_lock_contention: Callable[[], None] | None = None
# Test-only observation point: called after a fallback candidate has been read
# and before it is promoted, so a race test can land a newer fallback first.
_promotion_gate: Callable[[], None] | None = None


def _process_identity(pid: int) -> dict:
    """Query creation time plus image; never act on a bare reusable PID."""
    from ctypes import wintypes
    api = _WindowsObjects().kernel
    api.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    api.OpenProcess.restype = wintypes.HANDLE
    handle = api.OpenProcess(0x1000, False, pid)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        api.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        api.GetProcessTimes.restype = wintypes.BOOL
        times = [wintypes.FILETIME() for _ in range(4)]
        if not api.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            raise ctypes.WinError(ctypes.get_last_error())
        api.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        api.QueryFullProcessImageNameW.restype = wintypes.BOOL
        image, size = ctypes.create_unicode_buffer(32768), wintypes.DWORD(32768)
        if not api.QueryFullProcessImageNameW(handle, 0, image, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        return {"pid": pid, "created": str((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime), "image": image.value}
    finally:
        api.CloseHandle(handle)


def _names(scope: str | None = None):
    api = _WindowsObjects()
    sid = api.user_sid()
    name = scope or f"Local\\AdofaiTufBridge.ADOFAIGO.{sid}.v1"
    return api, sid, name + ".install", name + ".reopen"


def defer_launch_during_update(*, scope: str | None = None) -> bool:
    """Exit before settings/Qt while helper owns the install mutex.

    This cannot prevent onefile extraction before Python starts. Promptly
    exiting releases that launch's image lock; the helper retains its bounded
    file-unlock wait and atomic replacement for any pre-entry overlap.
    """
    if sys.platform != "win32":
        return False
    api, sid, name, reopen = _names(scope)
    handle, created = api.create_mutex(name, sid)
    owned = created
    event = None
    try:
        result = _WAIT_OBJECT_0 if created else api.kernel.WaitForSingleObject(handle, 0)
        owned = result in (_WAIT_OBJECT_0, _WAIT_ABANDONED)
        if owned:
            return False
        if result != _WAIT_TIMEOUT:
            raise ctypes.WinError(ctypes.get_last_error() or 31)
        event = api.create_event(reopen, sid)
        if not api.kernel.SetEvent(event):
            raise ctypes.WinError(ctypes.get_last_error())
        # Close the completion/signalling race: if helper released the gate
        # just before receiving our request, this launch can continue itself.
        result = api.kernel.WaitForSingleObject(handle, 0)
        owned = result in (_WAIT_OBJECT_0, _WAIT_ABANDONED)
        if result not in (_WAIT_OBJECT_0, _WAIT_ABANDONED, _WAIT_TIMEOUT):
            raise ctypes.WinError(ctypes.get_last_error() or 31)
        return not owned
    finally:
        if event:
            api.kernel.CloseHandle(event)
        if owned:
            api.kernel.ReleaseMutex(handle)
        api.kernel.CloseHandle(handle)


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    temp.replace(path)


class _ResultLock:
    """Cross-process exclusive lock for the current pointer and its result."""

    def __init__(self, *, timeout: float = 5.0) -> None:
        self.path = base_dir() / (RESULT_NAME + ".lock")
        self.timeout = timeout
        self.handle = None
        self.stream = None

    def __enter__(self):
        if sys.platform == "win32":
            from ctypes import wintypes
            self.path.parent.mkdir(parents=True, exist_ok=True)
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                           ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                           wintypes.HANDLE]
            kernel.CreateFileW.restype = wintypes.HANDLE
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            invalid = ctypes.c_void_p(-1).value
            deadline = time.monotonic() + self.timeout
            while True:
                ctypes.set_last_error(0)
                handle = kernel.CreateFileW(str(self.path), 0xC0000000, 0, None, 4, 0x80, None)
                if handle and handle != invalid:
                    self.handle = handle
                    self.kernel = kernel
                    return self
                error = ctypes.get_last_error()
                if error in (32, 33) and _lock_contention is not None:
                    _lock_contention()
                if error not in (32, 33) or time.monotonic() >= deadline:
                    if error in (32, 33):
                        raise TimeoutError("timed out waiting for update result lock")
                    raise ctypes.WinError(error)
                time.sleep(0.01)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.stream = self.path.open("a+b")
        try:
            import fcntl
            deadline = time.monotonic() + self.timeout
            while True:
                try:
                    fcntl.flock(self.stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return self
                except OSError:
                    if _lock_contention is not None:
                        _lock_contention()
                    if time.monotonic() >= deadline:
                        raise TimeoutError("timed out waiting for update result lock")
                    time.sleep(0.01)
        except Exception:
            self.stream.close()
            self.stream = None
            raise

    def __exit__(self, *_exc):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None
        if self.stream:
            import fcntl
            fcntl.flock(self.stream.fileno(), fcntl.LOCK_UN)
            self.stream.close()
            self.stream = None


def _read_json(path: Path) -> dict:
    try:
        if path.stat().st_size > 65536:
            return {}
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _revision(record: dict) -> int:
    try:
        return int(record.get("revision") or 0)
    except (TypeError, ValueError):
        return 0


def _max_fallback_revision(home: Path, transaction: str) -> int:
    maximum = 0
    try:
        for path in home.glob(FALLBACK_GLOB):
            record = _read_json(path)
            if record.get("transaction") == transaction:
                maximum = max(maximum, _revision(record))
    except OSError:
        pass
    return maximum


def _next_revision(home: Path, transaction: str) -> int:
    # Fallbacks are part of the transaction's history even before promotion;
    # ignoring them would hand two successive helper writes the same revision.
    current = _read_json(home / RESULT_NAME)
    canonical = _revision(current) if current.get("transaction") == transaction else 0
    return max(canonical, _max_fallback_revision(home, transaction)) + 1


def _fallback_record(home: Path, transaction: str) -> tuple[Path, dict] | None:
    """Newest terminal record a helper could only persist without the lock."""
    candidates = []
    try:
        paths = home.glob(FALLBACK_GLOB)
        for path in paths:
            record = _read_json(path)
            if (record.get("transaction") == transaction
                    and record.get("state") in TERMINAL_STATES):
                candidates.append((path, record))
    except OSError:
        return None
    if not candidates:
        return None
    candidates.sort(key=lambda item: _revision(item[1]), reverse=True)
    return candidates[0]


def _promote_fallback(home: Path, path: Path, candidate: dict) -> None:
    """Write the candidate to the canonical result, then delete only that file.

    The delete is conditional on the path still holding the exact record that
    was read: a newer fallback written while this promotion was in progress
    must remain for the next read, not be unlinked by path.
    """
    try:
        _write_json(home / RESULT_NAME, candidate)
    except OSError:
        logging.getLogger(__name__).exception(
            "update phase=result-fallback-promote-failed transaction=%s",
            candidate.get("transaction"),
        )
        return
    try:
        current = _read_json(path)
        if (current.get("transaction") == candidate.get("transaction")
                and current.get("revision") == candidate.get("revision")
                and current.get("state") == candidate.get("state")):
            path.unlink(missing_ok=True)
    except OSError:
        logging.getLogger(__name__).exception(
            "update phase=result-fallback-cleanup-failed transaction=%s",
            candidate.get("transaction"),
        )


def _resolve_unlocked(home: Path, *, promote: bool) -> dict:
    """Effective result: stored record, helper fallback, or durable abort.

    A stored terminal record wins unless a newer terminal fallback exists
    (``complete`` then ``restart-failed`` while the helper could not lock).
    A non-terminal or missing record cannot hide a durable cancellation.
    """
    pointer_path = home / CURRENT_NAME
    result = _read_json(home / RESULT_NAME)
    if not pointer_path.exists():
        return result  # Results from versions predating the ownership pointer.
    transaction = _read_json(pointer_path).get("transaction")
    if not transaction:
        # A corrupt/mismatched authority record is not proof of completion.
        return {}
    same = result.get("transaction") == transaction
    stored_terminal = bool(same and result.get("state") in TERMINAL_STATES)
    stored_revision = _revision(result) if same else -1
    fallback = _fallback_record(home, transaction)
    if promote and fallback is not None and _promotion_gate is not None:
        _promotion_gate()
    if stored_terminal:
        if fallback is None or _revision(fallback[1]) <= stored_revision:
            return result
        path, candidate = fallback
        if promote:
            _promote_fallback(home, path, candidate)
        return candidate
    abort = _read_json(home / ABORT_NAME)
    if abort.get("transaction") == transaction:
        record = dict(abort)
        record.setdefault("acknowledged", False)
        if promote:
            try:
                _write_json(home / RESULT_NAME, record)
            except OSError:
                logging.getLogger(__name__).exception(
                    "update phase=result-abort-promote-failed transaction=%s", transaction
                )
        return record
    if fallback is not None:
        path, candidate = fallback
        if promote:
            _promote_fallback(home, path, candidate)
        return candidate
    return result if same else {}


def _write_result_locked(transaction: str, payload: dict) -> bool:
    """Caller holds ``_ResultLock``; only the authoritative transaction writes."""
    if not transaction or payload.get("transaction") != transaction:
        return False
    home = base_dir()
    if _read_json(home / CURRENT_NAME).get("transaction") != transaction:
        return False
    record = dict(payload)
    # Monotonic per transaction so acknowledgement can prove it still refers
    # to the exact result the user was shown.
    record["revision"] = _next_revision(home, transaction)
    record.setdefault("acknowledged", False)
    _write_json(home / RESULT_NAME, record)
    return True


def publish_install_result(
    transaction: str, payload: dict, *, result_path: str | Path | None = None
) -> bool:
    """Publish a result only while its transaction still owns the outcome."""
    record = dict(payload)
    if result_path is not None:
        record["log"] = record.get("log") or str(result_path)
    home = base_dir()
    try:
        with _ResultLock():
            if _read_json(home / ABORT_NAME).get("transaction") == transaction:
                return False
            return _write_result_locked(transaction, record)
    except (OSError, TimeoutError):
        logging.getLogger(__name__).exception(
            "update phase=result-publish-failed transaction=%s", transaction
        )
        return False


def _record_abort(transaction: str, abort_path: Path, payload: dict) -> None:
    """Persist cancellation/failure without the shared result lock.

    The per-transaction marker is what the helper checks before publishing or
    committing; its path is unique to one handoff, so writing it unlocked
    cannot race another attempt. The well-known record lets a later read
    surface the failure even if the locked result write is lost.
    """
    record = dict(payload)
    record.setdefault("acknowledged", False)
    try:
        _write_json(abort_path, {"transaction": transaction})
    except OSError:
        logging.getLogger(__name__).exception(
            "update phase=abort-marker-write-failed transaction=%s", transaction
        )
    try:
        if not record.get("revision"):
            record["revision"] = _next_revision(base_dir(), transaction)
        _write_json(base_dir() / ABORT_NAME, record)
    except OSError:
        logging.getLogger(__name__).exception(
            "update phase=abort-record-write-failed transaction=%s", transaction
        )


def _publish_abort_result(
    transaction: str, abort_path: Path, payload: dict, *, lock_timeout: float | None = None
) -> None:
    """Best-effort authoritative failure record under the shared lock."""
    try:
        with (_ResultLock() if lock_timeout is None else _ResultLock(timeout=lock_timeout)):
            _write_json(abort_path, {"transaction": transaction})
            _write_result_locked(transaction, dict(payload))
    except (OSError, TimeoutError):
        logging.getLogger(__name__).exception(
            "update phase=handoff-result-deferred transaction=%s", transaction
        )


def _abort_and_publish(
    transaction: str, abort_path: Path, payload: dict, *, lock_timeout: float | None = None
) -> None:
    """Durably record the abort, then publish the failure if the lock allows.

    The abort marker and the well-known failure record are written before any
    lock attempt, so a paused/slow helper cannot outlive the cancellation even
    when the result lock stays unavailable. A lost locked write is reconciled
    by ``read_install_result`` from the durable record instead of being shown
    as an unconfirmed handoff.
    """
    _record_abort(transaction, abort_path, payload)
    _publish_abort_result(transaction, abort_path, payload, lock_timeout=lock_timeout)


_last_seen: dict[str, dict] = {}


def _snapshot(record: dict) -> dict:
    return {
        "transaction": record.get("transaction"),
        "revision": record.get("revision"),
        "state": record.get("state"),
    }


def read_install_result() -> dict:
    home = base_dir()
    try:
        with _ResultLock():
            record = _resolve_unlocked(home, promote=True)
    except (OSError, TimeoutError):
        logging.getLogger(__name__).exception("update phase=result-read-failed")
        try:
            record = _resolve_unlocked(home, promote=False)
        except OSError:
            record = {}
    if record.get("transaction"):
        _last_seen[str(home)] = _snapshot(record)
    return record


def acknowledge_install_result(
    transaction: str, *, revision=None, state=None
) -> bool:
    """Acknowledge only the exact result snapshot the caller displayed.

    ``main`` reads, shows, then acknowledges; the helper may publish a newer
    revision (for example ``restart-failed`` after ``complete``) while the
    dialog is open. A changed revision or state is left unacknowledged so the
    user still sees it on the next start instead of it being silently marked
    as seen by the older dialog.
    """
    if not transaction:
        return False
    home = base_dir()
    try:
        with _ResultLock():
            current = _resolve_unlocked(home, promote=True)
            if current.get("transaction") != transaction:
                return False
            seen = _last_seen.get(str(home))
            known = seen is not None and seen.get("transaction") == transaction
            if revision is None:
                if not known:
                    logging.getLogger(__name__).warning(
                        "update phase=result-ack-without-snapshot transaction=%s", transaction
                    )
                    return False
                revision = seen.get("revision")
            if state is None:
                if not known:
                    logging.getLogger(__name__).warning(
                        "update phase=result-ack-without-snapshot transaction=%s", transaction
                    )
                    return False
                state = seen.get("state")
            if current.get("revision") != revision or current.get("state") != state:
                logging.getLogger(__name__).warning(
                    "update phase=result-ack-stale transaction=%s expected=%s/%s actual=%s/%s",
                    transaction, revision, state, current.get("revision"), current.get("state"),
                )
                return False
            record = dict(current)
            record["acknowledged"] = True
            _write_json(home / RESULT_NAME, record)
            return True
    except (OSError, TimeoutError):
        logging.getLogger(__name__).exception(
            "update phase=result-ack-failed transaction=%s", transaction
        )
        return False


def _begin_install_result(transaction: str, result: dict) -> None:
    """Atomically claim outcome ownership before a helper can start."""
    if not transaction or result.get("transaction") != transaction:
        raise ValueError("result transaction mismatch")
    home = base_dir()
    with _ResultLock():
        _write_json(home / CURRENT_NAME, {"transaction": transaction})
        record = dict(result)
        # New records always carry a version; legacy records without one are
        # still readable and acknowledgeable by state.
        record.setdefault("revision", _next_revision(home, transaction))
        record.setdefault("acknowledged", False)
        _write_json(home / RESULT_NAME, record)
        # A new attempt supersedes any durable failure/fallback from an older
        # transaction; those records must never resurface for this pointer.
        try:
            stale = _read_json(home / ABORT_NAME)
            if stale.get("transaction") != transaction:
                (home / ABORT_NAME).unlink(missing_ok=True)
        except OSError:
            pass
        try:
            for path in home.glob(FALLBACK_GLOB):
                if _read_json(path).get("transaction") != transaction:
                    path.unlink(missing_ok=True)
        except OSError:
            pass


def _stop_helper(process) -> None:
    """Stop only a helper launched here, using its retained Popen handle."""
    if process.poll() is None:
        try:
            process.kill()
            process.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            logging.getLogger(__name__).exception("update phase=handoff-helper-stop-failed")


def prepare_install_helper(
    target: str | Path, package: str | Path, digest: str,
    on_wait: Callable[[], bool] | None = None,
    *, scope: str | None = None, timeout: float = HANDOFF_SECONDS,
) -> Path:
    """Do not authorize exit until helper has retained the parent and gate.

    A missing/late/broken helper cannot install: it also requires a transaction-
    specific commit file, written only after readiness and a final cancel check.
    Any failure stops only the exact Popen handle created by this invocation.
    """
    from .self_update import SelfUpdateCancelled, SelfUpdateError, download_dir, launch_install_helper

    if sys.platform != "win32":
        raise SelfUpdateError("自动替换仅支持 Windows")
    api, sid, gate, reopen = _names(scope)
    # The helper opens the same event, so startup requests survive until it checks.
    event = api.create_event(reopen, sid)
    # Precreate with the same SID DACL/medium label as the GUI objects. The
    # helper becomes owner; this handle only keeps the security/name alive.
    try:
        gate_handle, created = api.create_mutex(gate, sid)
    except Exception:
        api.kernel.CloseHandle(event)
        raise
    if created:
        api.kernel.ReleaseMutex(gate_handle)
    root = None
    process = None
    transaction = ""
    spawn_lock = threading.Lock()
    slot = {"abandoned": False}
    started = time.monotonic()
    try:
        folder = download_dir()
        folder.mkdir(parents=True, exist_ok=True)
        root = Path(tempfile.mkdtemp(prefix="handoff-", dir=folder))
        transaction = root.name
        ready, commit = root / "ready.json", root / "commit"
        result = base_dir() / RESULT_NAME
        log = root / "install.log"
        parent = _process_identity(os.getpid())
        bootloader = None
        if getattr(sys, "frozen", False):
            candidate = _process_identity(os.getppid())
            if os.path.normcase(candidate["image"]) == os.path.normcase(str(Path(sys.executable).resolve())):
                bootloader = candidate
        payload = {
            "parent": parent, "bootloader": bootloader,
            "transaction": transaction, "ready": str(ready), "commit": str(commit),
            "abort": str(root / "abort"),
            "result": str(result), "gate": gate, "reopen": reopen,
            "restart": str(Path(target).resolve()) if getattr(sys, "frozen", False) else "",
        }
        _begin_install_result(transaction, {
            "transaction": transaction, "state": "handoff-starting",
            "phase": "handoff", "message": "Preparing installer handoff",
            "log": str(log), "package_retained": Path(package).is_file(),
            "acknowledged": False,
        })
        logging.getLogger(__name__).info("update phase=handoff-created transaction=%s", transaction)
        # Popen itself can be slow (OS policy/scanning); keep the GUI responsive
        # and include that time in the same bounded handoff deadline. A late
        # helper receives no commit and is stopped by its retained handle.
        spawned = threading.Event()

        def spawn() -> None:
            captured = []
            try:
                script = launch_install_helper(
                    target, package, digest, log_path=log, handoff=payload, process_out=captured
                )
                with spawn_lock:
                    if slot["abandoned"]:
                        _stop_helper(captured[0])
                    else:
                        slot.update(script=script, process=captured[0])
            except Exception as error:
                with spawn_lock:
                    slot["error"] = error
            finally:
                spawned.set()

        threading.Thread(target=spawn, name="update-helper-launch", daemon=True).start()
        deadline = started + timeout
        while time.monotonic() < deadline:
            if on_wait is not None and not on_wait():
                raise SelfUpdateCancelled("已取消安装交接，应用未退出，更新包仍保留")
            if spawned.wait(0.025):
                if "error" in slot:
                    raise slot["error"]
                process = slot["process"]
                script = slot["script"]
                break
        if process is None:
            raise SelfUpdateError(f"启动安装助手超时（{timeout:g} 秒）；应用未退出，更新包仍保留（日志：{log}）")
        logging.getLogger(__name__).info("update phase=helper-spawned transaction=%s helper_pid=%s elapsed=%.3f", transaction, process.pid, time.monotonic() - started)
        while time.monotonic() < deadline:
            if on_wait is not None and not on_wait():
                raise SelfUpdateCancelled("已取消安装交接，应用未退出，更新包仍保留")
            if process.poll() is not None:
                raise SelfUpdateError("安装助手在接管前退出，请查看更新安装日志")
            try:
                notice = json.loads(ready.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                notice = {}
            if notice.get("transaction") == transaction and notice.get("pid") == process.pid:
                if on_wait is not None and not on_wait():
                    raise SelfUpdateCancelled("已取消安装交接，更新包仍保留")
                temp_commit = commit.with_suffix(".tmp")
                temp_commit.write_text(transaction, encoding="ascii")
                temp_commit.replace(commit)
                logging.getLogger(__name__).info("update phase=handoff-committed transaction=%s elapsed=%.3f", transaction, time.monotonic() - started)
                return script
            time.sleep(0.025)
        raise SelfUpdateError(f"安装助手未在 {timeout:g} 秒内确认接管；应用未退出，请稍后重试（日志：{log}）")
    except Exception as exc:
        if root is not None:
            failure = {
                "transaction": transaction, "state": "handoff-failed",
                "phase": "handoff", "message": str(exc),
                "log": str(root / "install.log"), "package_retained": Path(package).is_file(),
                "acknowledged": False,
            }
            # Persist the abort BEFORE stopping the helper: a helper paused in
            # the handoff must observe it even when the Popen stop is slow or
            # the shared result lock stays unavailable. Never write commit.
            _record_abort(transaction, root / "abort", failure)
            with spawn_lock:
                slot["abandoned"] = True
                process = process or slot.get("process")
            if process is not None:
                _stop_helper(process)  # only the exact Popen handle created here
            # Authoritative failure when the lock is available; the durable
            # abort record above is surfaced by read_install_result otherwise.
            _publish_abort_result(transaction, root / "abort", failure)
        raise
    finally:
        api.kernel.CloseHandle(gate_handle)
        api.kernel.CloseHandle(event)
