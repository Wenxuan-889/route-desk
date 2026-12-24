"""Map a Windows service host process PID to the services it hosts.

Only the Windows Service Control Manager is queried (read-only).  Results are
cached briefly because many short-lived connections can originate from the same
svchost.exe PID.  When several services share one PID, all are returned: the
per-socket attribution can identify candidates but not which service issued a
particular request.

This module never raises to callers.  A denied or failed query is represented by
an empty list so traffic recording continues with just svchost.exe.
"""

from __future__ import annotations

import ctypes
import sys
import threading
import time

_lock = threading.RLock()
_cache = {}
_cache_until = 0.0
_CACHE_SECONDS = 5.0
_advapi32 = None
_wintypes = None

if sys.platform == "win32":
    from ctypes import wintypes

    _wintypes = wintypes

    class _ServiceStatusProcess(ctypes.Structure):
        _fields_ = [
            ("dwServiceType", wintypes.DWORD),
            ("dwCurrentState", wintypes.DWORD),
            ("dwControlsAccepted", wintypes.DWORD),
            ("dwWin32ExitCode", wintypes.DWORD),
            ("dwServiceSpecificExitCode", wintypes.DWORD),
            ("dwCheckPoint", wintypes.DWORD),
            ("dwWaitHint", wintypes.DWORD),
            ("dwProcessId", wintypes.DWORD),
            ("dwServiceFlags", wintypes.DWORD),
        ]

    class _EnumServiceStatusProcess(ctypes.Structure):
        _fields_ = [
            ("lpServiceName", wintypes.LPWSTR),
            ("lpDisplayName", wintypes.LPWSTR),
            ("ServiceStatusProcess", _ServiceStatusProcess),
        ]

    _advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    _advapi32.OpenSCManagerW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
    ]
    _advapi32.OpenSCManagerW.restype = wintypes.HANDLE
    _advapi32.CloseServiceHandle.argtypes = [wintypes.HANDLE]
    _advapi32.CloseServiceHandle.restype = wintypes.BOOL
    _advapi32.EnumServicesStatusExW.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPCWSTR,
    ]
    _advapi32.EnumServicesStatusExW.restype = wintypes.BOOL


def _enumerate():
    """Return {pid: [{'name': ..., 'display': ...}, ...]} for active services."""
    if sys.platform != "win32" or _advapi32 is None:
        return {}
    handle = _advapi32.OpenSCManagerW(None, None, 0x0001 | 0x0004)
    if not handle:
        return {}
    try:
        # SC_ENUM_PROCESS_INFO = 0, SERVICE_WIN32 = 0x30, SERVICE_STATE_ALL = 3.
        size = 256 * 1024
        for _ in range(4):
            buffer = ctypes.create_string_buffer(size)
            needed = _wintypes.DWORD()
            returned = _wintypes.DWORD()
            resume = _wintypes.DWORD()
            ok = _advapi32.EnumServicesStatusExW(
                handle,
                0,
                0x30,
                0x00000003,
                buffer,
                size,
                ctypes.byref(needed),
                ctypes.byref(returned),
                ctypes.byref(resume),
                None,
            )
            if ok:
                break
            if ctypes.get_last_error() != 234:  # ERROR_MORE_DATA
                return {}
            size = max(4096, int(needed.value or size * 2))
        else:
            return {}

        entries = ctypes.cast(buffer, ctypes.POINTER(_EnumServiceStatusProcess))
        result = {}
        for index in range(returned.value):
            entry = entries[index]
            pid = int(entry.ServiceStatusProcess.dwProcessId)
            if pid <= 0:
                continue
            name = entry.lpServiceName or ""
            display = entry.lpDisplayName or name
            if not name:
                continue
            result.setdefault(pid, []).append(
                {"name": str(name), "display": str(display)}
            )
        for items in result.values():
            items.sort(key=lambda item: item["name"].casefold())
        return result
    except Exception:
        return {}
    finally:
        try:
            _advapi32.CloseServiceHandle(handle)
        except Exception:
            pass


def services_for_pid(pid, refresh=False):
    """Return cached service descriptors for one PID; [] if unavailable."""
    global _cache, _cache_until
    if sys.platform != "win32":
        return []
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return []
    if pid <= 0:
        return []
    with _lock:
        now = time.monotonic()
        if refresh or now >= _cache_until:
            _cache = _enumerate()
            _cache_until = now + _CACHE_SECONDS
        return [dict(item) for item in _cache.get(pid, [])]


def clear_cache():
    global _cache, _cache_until
    with _lock:
        _cache = {}
        _cache_until = 0.0
