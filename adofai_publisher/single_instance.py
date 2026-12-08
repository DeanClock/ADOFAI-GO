"""Windows GUI exclusion and best-effort activation, without files or PIDs."""
from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

_ERROR_ALREADY_EXISTS = 183
_WAIT_OBJECT_0 = 0
_WAIT_ABANDONED = 0x80
_WAIT_TIMEOUT = 0x102


class _WindowsObjects:
    def __init__(self) -> None:
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.advapi = ctypes.WinDLL("advapi32", use_last_error=True)
        signatures = (
            ("CreateMutexW", [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR], wintypes.HANDLE),
            ("CreateEventW", [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR], wintypes.HANDLE),
            ("SetEvent", [wintypes.HANDLE], wintypes.BOOL),
            ("WaitForSingleObject", [wintypes.HANDLE, wintypes.DWORD], wintypes.DWORD),
            ("ReleaseMutex", [wintypes.HANDLE], wintypes.BOOL),
            ("CloseHandle", [wintypes.HANDLE], wintypes.BOOL),
            ("GetCurrentProcess", [], wintypes.HANDLE),
            ("LocalFree", [ctypes.c_void_p], ctypes.c_void_p),
        )
        for name, args, result in signatures:
            function = getattr(self.kernel, name)
            function.argtypes = args
            function.restype = result
        self.advapi.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
        self.advapi.OpenProcessToken.restype = wintypes.BOOL
        self.advapi.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
        self.advapi.GetTokenInformation.restype = wintypes.BOOL
        self.advapi.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
        self.advapi.ConvertSidToStringSidW.restype = wintypes.BOOL
        self.advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.DWORD)]
        self.advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL

    def user_sid(self) -> str:
        token = wintypes.HANDLE()
        if not self.advapi.OpenProcessToken(self.kernel.GetCurrentProcess(), 0x0008, ctypes.byref(token)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            size = wintypes.DWORD()
            self.advapi.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))
            buffer = ctypes.create_string_buffer(size.value)
            if not self.advapi.GetTokenInformation(token, 1, buffer, size, ctypes.byref(size)):
                raise ctypes.WinError(ctypes.get_last_error())
            sid = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0]
            text = wintypes.LPWSTR()
            if not self.advapi.ConvertSidToStringSidW(sid, ctypes.byref(text)):
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                return text.value
            finally:
                self.kernel.LocalFree(ctypes.cast(text, ctypes.c_void_p))
        finally:
            self.kernel.CloseHandle(token)

    def security_attributes(self, sid: str):
        descriptor = ctypes.c_void_p()
        # Explicit SID DACL excludes other users; medium IL permits same-user
        # standard/elevated tokens to cooperate (NoWriteUp remains in force).
        sddl = f"D:P(A;;GA;;;{sid})S:(ML;;NW;;;ME)"
        if not self.advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl, 1, ctypes.byref(descriptor), None
        ):
            raise ctypes.WinError(ctypes.get_last_error())

        class SecurityAttributes(ctypes.Structure):
            _fields_ = [
                ("nLength", wintypes.DWORD),
                ("lpSecurityDescriptor", ctypes.c_void_p),
                ("bInheritHandle", wintypes.BOOL),
            ]

        return SecurityAttributes(ctypes.sizeof(SecurityAttributes), descriptor, False), descriptor

    def create_event(self, name: str, sid: str):
        attributes, descriptor = self.security_attributes(sid)
        try:
            ctypes.set_last_error(0)
            handle = self.kernel.CreateEventW(ctypes.byref(attributes), False, False, name)
            error = ctypes.get_last_error()
        finally:
            self.kernel.LocalFree(descriptor)
        if not handle:
            raise ctypes.WinError(error)
        return handle

    def create_mutex(self, name: str, sid: str):
        attributes, descriptor = self.security_attributes(sid)
        try:
            ctypes.set_last_error(0)
            # A new process atomically acquires ownership at creation. On an
            # existing mutex, initialOwner is ignored and ERROR_ALREADY_EXISTS
            # is the only reliable signal that it must test ownership below.
            handle = self.kernel.CreateMutexW(ctypes.byref(attributes), True, name)
            error = ctypes.get_last_error()
        finally:
            self.kernel.LocalFree(descriptor)
        if not handle:
            raise ctypes.WinError(error)
        return handle, error != _ERROR_ALREADY_EXISTS


class SingleInstanceGuard:
    """Own a session/user named mutex while the GUI runs; Windows reaps it on exit.

    A duplicate confirms the mutex is actively owned before signalling the
    event, so a second launch never impersonates a dead primary process.
    ``scope`` injects a unique namespace for tests only.
    """

    def __init__(self, scope: str | None = None) -> None:
        self._native = _WindowsObjects() if sys.platform == "win32" else None
        self._scope = scope
        self._mutex = None
        self._event = None
        self._timer = None
        self._callback = None
        self.duplicate = False
        self._owns_mutex = False

    def acquire(self) -> bool:
        if self._owns_mutex:
            return True
        if self._native is None:
            return True
        sid = self._native.user_sid()
        base = self._scope or f"Local\\AdofaiTufBridge.ADOFAIGO.{sid}.v1"
        try:
            self._event = self._native.create_event(base + ".activate", sid)
            self._mutex, created = self._native.create_mutex(base + ".gui", sid)
            if created:
                self._owns_mutex = True
                return True
            result = self._native.kernel.WaitForSingleObject(self._mutex, 0)
            if result in (_WAIT_OBJECT_0, _WAIT_ABANDONED):
                # The owner exited or crashed. We atomically acquire the free
                # or abandoned mutex and take over instead of losing the launch.
                self._owns_mutex = True
                return True
            if result != _WAIT_TIMEOUT:
                error = ctypes.get_last_error()
                raise ctypes.WinError(error or 31)
            if not self._native.kernel.SetEvent(self._event):
                raise ctypes.WinError(ctypes.get_last_error())
            # The owner may have exited after the busy probe. Acquisition is
            # atomic: another contender cannot share ownership with this GUI.
            result = self._native.kernel.WaitForSingleObject(self._mutex, 50)
            if result in (_WAIT_OBJECT_0, _WAIT_ABANDONED):
                self._owns_mutex = True
                return True
            if result != _WAIT_TIMEOUT:
                raise ctypes.WinError(ctypes.get_last_error() or 31)
            self.duplicate = True
            self.close()
            return False
        except Exception:
            self.close()
            raise

    def set_activation_callback(self, callback) -> None:
        self._callback = callback
        if self._native is not None and self._event:
            from PySide6.QtCore import QTimer

            self._timer = QTimer()
            self._timer.setInterval(100)
            self._timer.timeout.connect(self._check_activation)
            self._timer.start()
            self._check_activation()

    def _check_activation(self) -> None:
        if self._event and self._native.kernel.WaitForSingleObject(self._event, 0) == _WAIT_OBJECT_0:
            if self._callback is not None:
                self._callback()

    def close(self) -> None:
        if self._timer is not None:
            self._timer.stop()
            self._timer = None
        if self._native is not None:
            if self._mutex:
                if self._owns_mutex:
                    self._native.kernel.ReleaseMutex(self._mutex)
                    self._owns_mutex = False
                self._native.kernel.CloseHandle(self._mutex)
                self._mutex = None
            if self._event:
                self._native.kernel.CloseHandle(self._event)
                self._event = None
