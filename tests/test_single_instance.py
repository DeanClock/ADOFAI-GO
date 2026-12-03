from __future__ import annotations

import ctypes
import os
from pathlib import Path
from ctypes import wintypes
import subprocess
import sys
import threading
import types
import uuid

import pytest
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QWidget

from adofai_publisher import main as main_module
from adofai_publisher.single_instance import SingleInstanceGuard, _WindowsObjects


WINDOWS_ONLY = pytest.mark.skipif(sys.platform != "win32", reason="Windows kernel-object singleton")


@pytest.fixture(autouse=True)
def isolated_handoff(monkeypatch):
    # These entry-point tests must never probe the production installer IPC.
    module = types.ModuleType("adofai_publisher.update_handoff")
    module.defer_launch_during_update = lambda: False
    module.read_install_result = lambda: {}
    module.acknowledge_install_result = lambda transaction: None
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(main_module, "_GUI_GUARD", None)
    return module


def _app():
    return QApplication.instance() or QApplication([])


def _scope():
    return f"Local\\AdofaiGO.test.{uuid.uuid4().hex}"


@WINDOWS_ONLY
def test_notification_survives_startup_and_relaunch_after_release():
    app = _app()
    scope = _scope()
    owner = SingleInstanceGuard(scope)
    replacement = SingleInstanceGuard(scope)
    activated = []

    def notify():
        # Windows mutexes are recursive per THREAD, not per handle. A second
        # guard on the owning thread is not a second launch; use another thread.
        results = []
        def run():
            duplicate = SingleInstanceGuard(scope)
            try:
                results.append((duplicate.acquire(), duplicate.duplicate))
            finally:
                duplicate.close()
        thread = threading.Thread(target=run)
        thread.start()
        thread.join(3)
        assert not thread.is_alive()
        assert results == [(False, True)]

    try:
        assert owner.acquire()
        notify()  # Notification is retained even before the owner installs Qt.
        owner.set_activation_callback(lambda: activated.append(True))
        assert activated == [True]
        notify()  # Closing duplicate handles cannot release the owner.
        owner.close()
        assert replacement.acquire()
        replacement.set_activation_callback(lambda: activated.append(True))
        notify()
        QTest.qWait(250)
        app.processEvents()
        assert len(activated) >= 2
    finally:
        owner.close()
        replacement.close()


@WINDOWS_ONLY
def test_real_user_identity_ignores_environment_and_executable_copy(monkeypatch):
    native = _WindowsObjects()
    sid = native.user_sid()
    assert sid.startswith("S-1-")
    monkeypatch.setenv("USERNAME", "synthetic-other-user")
    monkeypatch.setenv("USERDOMAIN", "synthetic-domain")
    monkeypatch.setenv("USER", "synthetic")
    monkeypatch.setenv("SESSIONNAME", "synthetic-session")
    monkeypatch.setenv("ADOFAI_TUF_HOME", "synthetic-home")
    monkeypatch.setattr(sys, "executable", "X:/synthetic/other-copy.exe")
    assert native.user_sid() == sid


@WINDOWS_ONLY
def test_abandoned_mutex_is_reacquired_while_old_handle_still_exists():
    scope = _scope()
    owner = SingleInstanceGuard(scope)
    acquired = []
    thread = threading.Thread(target=lambda: acquired.append(owner.acquire()))
    thread.start()
    thread.join(3)
    replacement = SingleInstanceGuard(scope)
    try:
        assert not thread.is_alive()
        assert acquired == [True]
        assert owner._mutex  # Object existence must not be mistaken for ownership.
        assert replacement.acquire()
        assert not replacement.duplicate
    finally:
        replacement.close()
        owner.close()


def test_non_windows_source_remains_usable(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    guard = SingleInstanceGuard(_scope())
    assert guard.acquire()
    guard.set_activation_callback(lambda: None)
    guard.close()


@WINDOWS_ONLY
def test_guard_handles_are_not_inheritable():
    guard = SingleInstanceGuard(_scope())
    try:
        assert guard.acquire()
        flags = ctypes.c_ulong()
        query = guard._native.kernel.GetHandleInformation
        query.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        query.restype = wintypes.BOOL
        for handle in (guard._mutex, guard._event):
            assert query(handle, ctypes.byref(flags))
            assert flags.value & 1 == 0  # HANDLE_FLAG_INHERIT
    finally:
        guard.close()


def test_duplicate_main_exits_before_logging_settings_or_gui(monkeypatch):
    class DuplicateGuard:
        def acquire(self):
            return False

    monkeypatch.setattr(sys, "argv", ["run.py", "--page", "library", "--tab", "local"])
    monkeypatch.setattr("adofai_publisher.single_instance.SingleInstanceGuard", DuplicateGuard)
    monkeypatch.setattr(main_module, "_setup_logging", lambda: pytest.fail("duplicate set up logging"))
    monkeypatch.setattr(main_module, "Settings", lambda: pytest.fail("duplicate read settings"))
    monkeypatch.setattr(main_module, "_run_app", lambda *_: pytest.fail("duplicate started GUI/jobs"))
    assert main_module.main() == 0


@pytest.mark.parametrize("deferred_at", [1, 2])
def test_install_handoff_exits_before_gui_side_effects(monkeypatch, isolated_handoff, deferred_at):
    calls = []

    def defer():
        calls.append("defer")
        return calls.count("defer") == deferred_at

    class Guard:
        def acquire(self):
            calls.append("acquire")
            return True

        def close(self):
            calls.append("close")

    monkeypatch.setattr(isolated_handoff, "defer_launch_during_update", defer)
    monkeypatch.setattr("adofai_publisher.single_instance.SingleInstanceGuard", Guard)
    monkeypatch.setattr(sys, "argv", ["run.py"])
    monkeypatch.setattr(main_module, "_setup_logging", lambda: pytest.fail("deferred launch logged"))
    monkeypatch.setattr(main_module, "Settings", lambda: pytest.fail("deferred launch read settings"))
    monkeypatch.setattr(main_module, "_run_app", lambda *_: pytest.fail("deferred launch created GUI"))
    assert main_module.main() == 0
    assert calls == (["defer"] if deferred_at == 1 else ["defer", "acquire", "defer", "close"])
    assert main_module._GUI_GUARD is None


@WINDOWS_ONLY
def test_handoff_between_initial_probe_and_gui_ownership_releases_native_guard(monkeypatch, isolated_handoff):
    scope = _scope()
    guard = SingleInstanceGuard(scope)
    successor = SingleInstanceGuard(scope)
    installing = False
    original_acquire = guard.acquire

    def acquire_after_old_gui_handoff():
        nonlocal installing
        # Initial probe saw no installer. Before this launch can own the GUI,
        # the previous GUI authorizes its helper and exits.
        installing = True
        return original_acquire()

    monkeypatch.setattr(isolated_handoff, "defer_launch_during_update", lambda: installing)
    monkeypatch.setattr(guard, "acquire", acquire_after_old_gui_handoff)
    monkeypatch.setattr("adofai_publisher.single_instance.SingleInstanceGuard", lambda: guard)
    monkeypatch.setattr(sys, "argv", ["run.py"])
    monkeypatch.setattr(main_module, "_setup_logging", lambda: pytest.fail("handoff logged"))
    monkeypatch.setattr(main_module, "_run_app", lambda *_: pytest.fail("handoff launched GUI"))
    try:
        assert main_module.main() == 0
        assert main_module._GUI_GUARD is None
        assert guard._mutex is None and guard._event is None
        assert successor.acquire()
    finally:
        successor.close()
        guard.close()


def test_second_install_check_error_releases_new_guard(monkeypatch, isolated_handoff):
    calls = []

    def defer():
        calls.append("defer")
        if calls.count("defer") == 2:
            raise OSError("synthetic install gate failure")
        return False

    class Guard:
        def acquire(self):
            calls.append("acquire")
            return True

        def close(self):
            calls.append("close")

    monkeypatch.setattr(isolated_handoff, "defer_launch_during_update", defer)
    monkeypatch.setattr("adofai_publisher.single_instance.SingleInstanceGuard", Guard)
    monkeypatch.setattr(sys, "argv", ["run.py"])
    monkeypatch.setattr(main_module, "_setup_logging", lambda: calls.append("error-logging"))
    monkeypatch.setattr(main_module, "_report_startup_failure", lambda: calls.append("report"))
    monkeypatch.setattr(main_module, "_run_app", lambda *_: pytest.fail("unsafe GUI startup"))
    assert main_module.main() == 1
    assert calls == ["defer", "acquire", "defer", "close", "error-logging", "report"]
    assert main_module._GUI_GUARD is None


def test_primary_main_keeps_guard_after_app_returns(monkeypatch, isolated_handoff):
    calls = []

    class Guard:
        def acquire(self):
            calls.append("acquire")
            return True

    guard = Guard()
    monkeypatch.setattr(isolated_handoff, "defer_launch_during_update", lambda: calls.append("defer") or False)
    monkeypatch.setattr("adofai_publisher.single_instance.SingleInstanceGuard", lambda: guard)
    monkeypatch.setattr(main_module, "_GUI_GUARD", None)
    monkeypatch.setattr(sys, "argv", ["run.py", "--page=settings", "--tab=4"])
    monkeypatch.setattr(main_module, "_setup_logging", lambda: calls.append("logging"))
    monkeypatch.setattr(main_module, "_run_app", lambda received: calls.append(received) or 7)
    assert main_module.main() == 7
    assert calls == ["defer", "acquire", "defer", "logging", guard]
    assert main_module._GUI_GUARD is guard
    assert main_module._page_argument() == "settings"
    assert main_module._tab_argument() == "4"


def test_selftest_path_is_not_gated_by_gui_singleton(monkeypatch, isolated_handoff):
    calls = []
    monkeypatch.setattr(isolated_handoff, "defer_launch_during_update", lambda: pytest.fail("selftest probed installer gate"))
    monkeypatch.setattr(sys, "argv", ["run.py", "--selftest"])
    monkeypatch.setattr(main_module, "_setup_logging", lambda: calls.append("logging"))
    monkeypatch.setattr(main_module, "_run_selftest", lambda: calls.append("selftest") or 0)
    monkeypatch.setattr("adofai_publisher.single_instance.SingleInstanceGuard", lambda: pytest.fail("selftest acquired GUI guard"))
    assert main_module.main() == 0
    assert calls == ["logging", "selftest"]


def test_guard_error_fails_closed_without_starting_gui(monkeypatch):
    def fail():
        raise OSError("synthetic kernel object error")

    failures = []
    monkeypatch.setattr(sys, "argv", ["run.py"])
    monkeypatch.setattr("adofai_publisher.single_instance.SingleInstanceGuard", fail)
    monkeypatch.setattr(main_module, "_setup_logging", lambda: None)
    monkeypatch.setattr(main_module, "_report_startup_failure", lambda: failures.append(True))
    monkeypatch.setattr(main_module, "_run_app", lambda *_: pytest.fail("GUI started after exclusion failed"))
    assert main_module.main() == 1
    assert failures == [True]


def test_activation_restores_window_and_respects_active_modal(monkeypatch):
    app = _app()
    window = QWidget()
    window._closing = False
    window._close_decision_active = False
    window.showMinimized()
    dialog = QDialog(window)
    dialog.setModal(True)
    dialog.show()
    app.processEvents()
    handles = []
    monkeypatch.setattr("adofai_publisher.hotkey.bring_window_to_front", lambda hwnd: handles.append(hwnd) or False)
    main_module._activate_existing_window(app, window)
    assert not window.isMinimized()
    assert handles == [int(dialog.winId())]
    # An accepted exit must not show a window again while Qt is shutting down.
    window._closing = True
    window.hide()
    main_module._activate_existing_window(app, window)
    assert not window.isVisible()
    assert len(handles) == 1
    # A reversible close decision can set _closing while waiting in a modal
    # task-cancellation prompt; the existing dialog remains activatable.
    window._close_decision_active = True
    dialog.show()
    main_module._activate_existing_window(app, window)
    assert window.isVisible()
    assert handles[-1] == int(dialog.winId())


@pytest.mark.parametrize("payload,kind,expected,absent", [
    ({"state": "complete"}, "info", "更新安装成功", "更新包已保留"),
    ({"state": "restart-failed", "package_retained": False}, "warning", "请手动打开", "安装失败"),
    ({"state": "handoff-failed", "package_retained": True}, "warning", "未授权退出或安装", "关闭其他旧实例"),
    ({"state": "failed", "rollback": "complete"}, "warning", "原程序已恢复并通过哈希复核", "未确认恢复"),
    ({"state": "failed", "rollback": "failed"}, "warning", "未确认恢复原程序", "请手动打开"),
    ({"state": "failed", "rollback": "not-needed"}, "warning", "确认失败阶段", "原程序已恢复"),
    ({"state": "waiting-for-exit"}, "warning", "更新结果未确认", "更新安装成功"),
    ({"state": "unknown"}, "warning", "更新结果未确认", "更新包已保留"),
    ({}, "warning", "更新结果未确认", "更新包已保留"),
])
def test_install_result_reports_only_confirmed_outcomes(monkeypatch, isolated_handoff, payload, kind, expected, absent):
    from PySide6.QtWidgets import QMessageBox

    result = {"transaction": "synthetic-transaction", **payload}
    shown, acknowledged = [], []
    monkeypatch.setattr(isolated_handoff, "read_install_result", lambda: result)
    monkeypatch.setattr(isolated_handoff, "acknowledge_install_result", acknowledged.append)
    monkeypatch.setattr(QMessageBox, "information", lambda *args: shown.append(("info", args[2])))
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: shown.append(("warning", args[2])))
    main_module._show_install_result(None)
    assert shown[0][0] == kind
    assert expected in shown[0][1]
    assert absent not in shown[0][1]
    if payload.get("package_retained") is True:
        assert "更新包已保留" in shown[0][1]
    elif payload.get("package_retained") is False:
        assert "更新包未保留" in shown[0][1]
    assert acknowledged == ["synthetic-transaction"]


@pytest.mark.parametrize("result", [{}, {"state": "complete", "acknowledged": True}])
def test_install_result_ignores_absent_or_acknowledged(monkeypatch, isolated_handoff, result):
    from PySide6.QtWidgets import QMessageBox

    monkeypatch.setattr(isolated_handoff, "read_install_result", lambda: result)
    monkeypatch.setattr(isolated_handoff, "acknowledge_install_result", lambda *_: pytest.fail("unexpected acknowledgement"))
    monkeypatch.setattr(QMessageBox, "information", lambda *_: pytest.fail("unexpected result dialog"))
    monkeypatch.setattr(QMessageBox, "warning", lambda *_: pytest.fail("unexpected result dialog"))
    main_module._show_install_result(None)


def test_install_result_bounds_diagnostics_and_handles_ack_error(monkeypatch, isolated_handoff, caplog):
    from PySide6.QtWidgets import QMessageBox

    result = {"transaction": "synthetic", "state": "failed", "message": "m" * 3000, "log": "p" * 2000}
    shown = []
    monkeypatch.setattr(isolated_handoff, "read_install_result", lambda: result)
    def fail_ack(transaction):
        raise OSError("synthetic write failure")
    monkeypatch.setattr(isolated_handoff, "acknowledge_install_result", fail_ack)
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: shown.append(args[2]))
    main_module._show_install_result(None)
    assert "m" * 2000 in shown[0] and "m" * 2001 not in shown[0]
    assert "p" * 1000 in shown[0] and "p" * 1001 not in shown[0]
    assert "无法保存更新结果确认" in caplog.text


def test_activation_preserves_maximized_window(monkeypatch):
    app = _app()
    window = QWidget()
    window._closing = False
    window._close_decision_active = False
    monkeypatch.setattr("adofai_publisher.hotkey.bring_window_to_front", lambda hwnd: False)
    try:
        window.showMaximized()
        app.processEvents()
        main_module._activate_existing_window(app, window)
        assert window.isMaximized()
    finally:
        window.close()


@WINDOWS_ONLY
@pytest.mark.parametrize("iconic,expected", [(False, [5, 5]), (True, [9, 9])])
def test_foreground_retry_only_restores_minimized_windows(monkeypatch, iconic, expected):
    from adofai_publisher import hotkey

    shown, attached, flashed = [], [], []
    user = types.SimpleNamespace(
        IsIconic=lambda handle: iconic,
        ShowWindow=lambda handle, mode: shown.append(mode) or True,
        SetForegroundWindow=lambda handle: False,
        BringWindowToTop=lambda handle: True,
        GetForegroundWindow=lambda: 22,
        GetWindowThreadProcessId=lambda handle, pid: 2,
        AttachThreadInput=lambda current, foreground, state: attached.append(state) or True,
        FlashWindowEx=lambda info: flashed.append(True) or True,
    )
    kernel = types.SimpleNamespace(GetCurrentThreadId=lambda: 1)
    monkeypatch.setattr(ctypes, "WinDLL", lambda name, **kwargs: user if name == "user32" else kernel)
    assert not hotkey.bring_window_to_front(11)
    assert shown == expected
    assert attached == [True, False]
    assert flashed == [True]


# Child imports the real entry point, replacing only the isolated scope, install
# gate and GUI body. No real MainWindow, account state, helper, network or assets.
_PROBE = r'''
import os, sys, types
from pathlib import Path
sys.path.insert(0, sys.argv[1])
handoff = types.ModuleType('adofai_publisher.update_handoff')
handoff.defer_launch_during_update = lambda: False
sys.modules[handoff.__name__] = handoff
from adofai_publisher import main as entry
from adofai_publisher.single_instance import SingleInstanceGuard
import adofai_publisher.single_instance as singleton
scope, root, mode = sys.argv[2:5]
root = Path(root)
original = SingleInstanceGuard
singleton.SingleInstanceGuard = lambda: original(scope)
def log():
    (root / (str(os.getpid()) + '.logging')).write_text('primary only')
entry._setup_logging = log
def run(guard):
    # Exactly one process may enter the GUI/settings/job creation boundary.
    with (root / 'owner').open('x') as output:
        output.write(str(os.getpid()))
    print('primary', flush=True)
    if mode == 'crash':
        os._exit(23)
    if mode == 'startup-error':
        raise RuntimeError('synthetic startup failure')
    if mode == 'wait':
        sys.stdin.readline()
        return 0
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QWidget
    app = QApplication([])
    class Window(QWidget):
        vetoed = False
        def closeEvent(self, event):
            if not self.vetoed:
                self.vetoed = True
                event.ignore()
                (root / 'veto').write_text('vetoed')
            else:
                event.accept()
    window = Window()
    window.show()
    window.close()
    def activated():
        (root / 'activated').write_text('notified')
        app.quit()
    guard.set_activation_callback(activated)
    if mode == 'hold':
        QTimer.singleShot(15000, app.quit)
    else:
        QTimer.singleShot(1500, app.quit)
    return app.exec()
entry._run_app = run
entry._report_startup_failure = lambda: (root / 'startup-error').write_text('reported')
print('ready', flush=True)
sys.stdin.readline()
code = entry.main()
print('exit:' + str(code), flush=True)
sys.exit(code)
'''


def _launch_probe(tmp_path, scope, root, mode="normal"):
    env = os.environ.copy()
    isolated = tmp_path / uuid.uuid4().hex[:8]
    isolated.mkdir()
    for key in ("APPDATA", "LOCALAPPDATA", "USERPROFILE", "HOME", "TEMP", "TMP", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "ADOFAI_TUF_HOME"):
        folder = isolated / key
        folder.mkdir()
        env[key] = str(folder)
    env.update(ADOFAI_NO_AUTOLOGIN="1", QT_QPA_PLATFORM="offscreen", NETRC=str(isolated / "missing-netrc"), PYTHONIOENCODING="utf-8")
    for key in ("ADOFAI_UPDATE_INSTALL_TARGET", "ADOFAI_UPDATE_RELEASE_FILE"):
        env.pop(key, None)
    process = subprocess.Popen(
        [sys.executable, "-c", _PROBE, str(Path(__file__).resolve().parents[1]), scope, str(root), mode],
        env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        encoding="utf-8", errors="replace",
    )
    try:
        assert _readline(process) == "ready"
        return process
    except BaseException:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=5)
        raise


def _readline(process, timeout=15):
    lines = []
    reader = threading.Thread(target=lambda: lines.append(process.stdout.readline().strip()), daemon=True)
    reader.start()
    reader.join(timeout)
    assert not reader.is_alive(), "isolated probe did not report startup before deadline"
    return lines[0]


def _go(process):
    process.stdin.write("go\n")
    process.stdin.flush()


def _finish(process, timeout=20):
    process.wait(timeout=timeout)
    return process.returncode, process.stdout.read(), process.stderr.read()


@WINDOWS_ONLY
def test_concurrent_processes_create_one_gui_and_no_duplicate_side_effects(tmp_path):
    scope = _scope()
    root = tmp_path / "concurrent"
    root.mkdir()
    children = []
    try:
        for _ in range(6):
            children.append(_launch_probe(tmp_path, scope, root, "wait"))
        for child in children:
            _go(child)
        outputs = [_readline(child) for child in children]
        winners = [child for child, output in zip(children, outputs) if output == "primary"]
        assert len(winners) == 1, outputs
        assert all(output in {"primary", "exit:0"} for output in outputs), outputs
        assert len(list(root.glob("*.logging"))) == 1
        winner = winners[0]
        assert (root / "owner").is_file()
        # Only after all five competing launches have completed do we release the winner.
        winner.stdin.write("continue\n")
        winner.stdin.flush()
        results = [_finish(child) for child in children]
        assert all(code == 0 for code, _, _ in results), results
        assert len(list(root.glob("*.logging"))) == 1
    finally:
        # Popen owns the precise process handle; never operate by process name.
        for child in children:
            if child.poll() is None:
                child.kill()
                child.communicate(timeout=5)


@WINDOWS_ONLY
@pytest.mark.parametrize("mode,code", [("crash", 23), ("startup-error", 1)])
def test_process_exit_or_startup_error_cannot_strand_lock(tmp_path, mode, code):
    scope = _scope()
    first = tmp_path / "first"
    first.mkdir()
    child = _launch_probe(tmp_path, scope, first, mode)
    try:
        _go(child)
        result = _finish(child)
        assert result[0] == code, result
        if mode == "startup-error":
            assert (first / "startup-error").is_file()
        second = tmp_path / "second"
        second.mkdir()
        child = _launch_probe(tmp_path, scope, second)
        _go(child)
        result = _finish(child)
        assert result[0] == 0 and "primary" in result[1], result
    finally:
        if child.poll() is None:
            child.kill()
            child.communicate(timeout=5)


@WINDOWS_ONLY
def test_cancelled_close_keeps_owner_and_activates_without_new_gui(tmp_path):
    scope = _scope()
    root = tmp_path / "close-veto"
    root.mkdir()
    primary = _launch_probe(tmp_path, scope, root, "hold")
    duplicate = None
    try:
        _go(primary)
        assert _readline(primary) == "primary"
        duplicate = _launch_probe(tmp_path, scope, root)
        _go(duplicate)
        result = _finish(duplicate)
        assert result[0] == 0 and "primary" not in result[1], result
        result = _finish(primary)
        assert result[0] == 0, result
        assert (root / "veto").is_file()
        assert (root / "activated").is_file()
        assert len(list(root.glob("*.logging"))) == 1
    finally:
        for child in (primary, duplicate):
            if child is not None and child.poll() is None:
                child.kill()
                child.communicate(timeout=5)
