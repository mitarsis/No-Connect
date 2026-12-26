# -*- coding: utf-8 -*-
"""Find a harness client's window by pid.

FindWindowW("MeshCoreMainW") returns whichever client is first in the z-order, including
the live one: a probe's cleanup closed the live session once (2026-12-12 00:54:38, "tray:
exit requested" in the live log). Harness scripts pass the pid of the process they started.

Import from a harness script in the same directory: `import winfind`.
"""
import ctypes
import ctypes.wintypes as w

_u = ctypes.windll.user32
WM_COMMAND = 0x0111
ID_TRAY_EXIT = 934


_k = ctypes.windll.kernel32


def window_of_class(cls, pid):
    """HWND of a top-level window with this class owned by pid, or 0."""
    holder = [0]

    @ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
    def cb(h, l):
        p = w.DWORD(0)
        got = ctypes.create_unicode_buffer(64)
        _u.GetWindowThreadProcessId(h, ctypes.byref(p))
        _u.GetClassNameW(h, got, 64)
        if p.value == pid and got.value == cls:
            holder[0] = h
        return True

    _u.EnumWindows(cb, 0)
    return holder[0]


def main_window(pid):
    return window_of_class("MeshCoreMainW", pid)


def main_window_under(root):
    """The main window whose exe lives under root (a harness copy, never the live client)."""
    import os
    root = os.path.normcase(os.path.abspath(root)) + os.sep
    holder = [0]

    @ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
    def cb(h, l):
        p = w.DWORD(0)
        got = ctypes.create_unicode_buffer(64)
        _u.GetWindowThreadProcessId(h, ctypes.byref(p))
        _u.GetClassNameW(h, got, 64)
        if got.value != "MeshCoreMainW":
            return True
        path = image_path(p.value)
        if path and os.path.normcase(os.path.abspath(path)).startswith(root):
            holder[0] = h
            return False
        return True

    _u.EnumWindows(cb, 0)
    return holder[0]


def image_path(pid):
    """Full exe path of a process, or "" if it cannot be queried."""
    h = _k.OpenProcess(0x1000, False, pid)          # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        n = ctypes.c_uint(1024)
        if _k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
            return buf.value
        return ""
    finally:
        _k.CloseHandle(h)


def close_under(root):
    """Close main windows whose exe lives under root (a harness copy, never the live app)."""
    import os
    root = os.path.normcase(os.path.abspath(root)) + os.sep
    closed = 0

    @ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
    def cb(h, l):
        nonlocal closed
        p = w.DWORD(0)
        got = ctypes.create_unicode_buffer(64)
        _u.GetWindowThreadProcessId(h, ctypes.byref(p))
        _u.GetClassNameW(h, got, 64)
        if got.value != "MeshCoreMainW":
            return True
        path = image_path(p.value)
        if path and os.path.normcase(os.path.abspath(path)).startswith(root):
            _u.PostMessageW(h, WM_COMMAND, ID_TRAY_EXIT, 0)
            closed += 1
        return True

    _u.EnumWindows(cb, 0)
    return closed


def close_main(pid):
    """Close the client the harness started (tray exit), never another instance."""
    h = main_window(pid)
    if h:
        _u.PostMessageW(h, WM_COMMAND, ID_TRAY_EXIT, 0)
    return h
