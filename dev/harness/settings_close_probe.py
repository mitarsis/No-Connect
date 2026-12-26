# -*- coding: utf-8 -*-
"""Closing Settings and its Add node dialog must never minimize or hide the main window.

Reproduces the Windows 7 report: open Settings -> Hub tab -> Add node -> close Add node
-> close Settings; the whole application used to drop to the taskbar. The probe checks
the main window's state, that Add node returns to Settings, and that closing Settings
destroys it without touching the client window.
"""
import ctypes
import ctypes.wintypes as w
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
EXE = os.environ.get("MC_EXE", os.path.join(REPO, "noconnect.exe"))
RUN = os.path.join(HERE, "run-settings-close")
WM_COMMAND = 0x0111
ID_SET_OPEN, ID_SET_CLOSE, ID_SET_TAB, ID_SET_HUB_ADD = 1003, 1016, 1017, 1126
ID_ADD_CANCEL = 1444
ID_TRAY_EXIT = 934

u = ctypes.windll.user32
results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    detail = detail if isinstance(detail, str) else str(detail)
    print("  %-52s %-6s %s" % (name, "ok" if ok else "FAIL",
                               detail.encode("ascii", "backslashreplace").decode("ascii")))
    return bool(ok)


def read_text(path):
    try:
        with open(path, "rb") as f:
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def wait_for(pred, timeout):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.15)
    return False


def find_window(clsname, pid, want=0):
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
    def cb(h, l):
        b = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(h, b, 64)
        if b.value == clsname:
            p = w.DWORD()
            u.GetWindowThreadProcessId(h, ctypes.byref(p))
            if p.value == pid:
                found.append(h)
        return True

    u.EnumWindows(cb, 0)
    return found[want] if len(found) > want else 0


def click_tab(st, idx):
    tab = u.GetDlgItem(st, ID_SET_TAB)
    x, y = idx * 80 + 40, 15
    lp = (y << 16) | x
    u.PostMessageW(tab, 0x0201, 1, lp)
    u.PostMessageW(tab, 0x0202, 0, lp)


def close_client(proc, main):
    if main and u.IsWindow(main):
        u.PostMessageW(main, WM_COMMAND, ID_TRAY_EXIT, 0)
    end = time.time() + 8
    while time.time() < end and proc.poll() is None:
        time.sleep(0.2)
    if proc.poll() is None:
        proc.kill()


def main():
    if not os.path.exists(EXE):
        print("no noconnect.exe - build it first")
        return 1
    shutil.rmtree(RUN, ignore_errors=True)
    os.makedirs(RUN)
    shutil.copy2(EXE, os.path.join(RUN, "noconnect.exe"))
    open(os.path.join(RUN, "noconnect.ini"), "w", newline="\r\n").write(
        "host=192.0.2.1\nport=5000\nsound=0\nlang=ru\n"
        "hubnodes=Node_A@192.0.2.2:1,Node_B@192.0.2.3:1\n")
    log = os.path.join(RUN, "noconnect.log")
    proc = subprocess.Popen([os.path.join(RUN, "noconnect.exe"), "--allow-multi"], cwd=RUN)
    main_w = 0
    try:
        ok = wait_for(lambda: bool(find_window("MeshCoreMainW", proc.pid)), 12)
        main_w = find_window("MeshCoreMainW", proc.pid)
        ok &= check("client starts", bool(main_w))
        if not ok:
            return 1
        time.sleep(1.5)
        u.PostMessageW(main_w, WM_COMMAND, ID_SET_OPEN, 0)
        ok &= check("settings opens", wait_for(
            lambda: bool(find_window("MeshCoreSettingsW", proc.pid)), 8))
        st = find_window("MeshCoreSettingsW", proc.pid)
        ok &= check("settings is an unowned top-level window", u.GetWindow(st, 4) == 0,
                    "owner=%s" % u.GetWindow(st, 4))
        click_tab(st, 3)
        ok &= check("hub tab selected", wait_for(
            lambda: "settings: tab 3" in read_text(log), 4))
        u.PostMessageW(st, WM_COMMAND, ID_SET_HUB_ADD, 0)
        ok &= check("Add node dialog opens", wait_for(
            lambda: bool(find_window("MeshCoreAddNodeW", proc.pid)), 5))
        dlg = find_window("MeshCoreAddNodeW", proc.pid)
        time.sleep(0.3)
        # close Add node with its Cancel button, as the user does
        cancel = u.GetDlgItem(dlg, ID_ADD_CANCEL)
        if cancel:
            u.PostMessageW(cancel, 0x00F5, 0, 0)      # BM_CLICK
        else:
            u.PostMessageW(dlg, 0x0010, 0, 0)
        ok &= check("Add node closes and returns to Settings", wait_for(
            lambda: (not u.IsWindow(dlg)) and "addnode: closed, back to settings" in read_text(log), 6))
        ok &= check("Settings is still visible after Add node closes",
                    bool(u.IsWindow(st)) and bool(u.IsWindowVisible(st)))
        mark = len(read_text(log))
        u.PostMessageW(st, WM_COMMAND, ID_SET_CLOSE, 0)
        ok &= check("Settings closes", wait_for(lambda: not u.IsWindow(st), 5))
        time.sleep(0.6)
        ok &= check("closing Settings leaves main window visible, not minimized",
                    bool(u.IsWindow(main_w)) and bool(u.IsWindowVisible(main_w)) and
                    not u.IsIconic(main_w) and proc.poll() is None,
                    "iconic=%d visible=%d proc=%s" %
                    (u.IsIconic(main_w), u.IsWindowVisible(main_w), proc.poll()))
        ok &= check("no tray-hide or minimize lines after close", (
            "tray: hidden" not in read_text(log)[mark:] and
            "SIZE_MINIMIZED" not in read_text(log)[mark:] and
            "restored from minimized" not in read_text(log)[mark:]), "")
        # second path: close Settings while Add node is still open; the dialog must go too
        u.PostMessageW(main_w, WM_COMMAND, ID_SET_OPEN, 0)
        ok &= check("settings opens again", wait_for(
            lambda: bool(find_window("MeshCoreSettingsW", proc.pid)), 8))
        st = find_window("MeshCoreSettingsW", proc.pid)
        click_tab(st, 3)
        time.sleep(0.5)
        u.PostMessageW(st, WM_COMMAND, ID_SET_HUB_ADD, 0)
        ok &= check("Add node opens again", wait_for(
            lambda: bool(find_window("MeshCoreAddNodeW", proc.pid)), 5))
        dlg = find_window("MeshCoreAddNodeW", proc.pid)
        u.PostMessageW(st, 0x0010, 0, 0)
        ok &= check("closing Settings also closes its Add node dialog",
                    wait_for(lambda: not u.IsWindow(st) and not u.IsWindow(dlg), 5))
        time.sleep(0.5)
        ok &= check("main window still intact after the second close",
                    bool(u.IsWindow(main_w)) and bool(u.IsWindowVisible(main_w)) and
                    not u.IsIconic(main_w) and proc.poll() is None,
                    "iconic=%d visible=%d proc=%s" %
                    (u.IsIconic(main_w), u.IsWindowVisible(main_w), proc.poll()))
    finally:
        close_client(proc, main_w)
    passed = sum(1 for r in results if r)
    print("checks=%d passed=%d" % (len(results), passed))
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
