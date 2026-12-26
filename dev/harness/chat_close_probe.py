# -*- coding: utf-8 -*-
"""Closing a contact's chat window must never minimize or hide the main client.

Reproduces the Windows 7 report: open a contact chat and close its window (title bar X
or the chat menu's Close), and the whole application dropped to the taskbar.  The chat
window used to be owned by the main window; on Win7 that owner chain drags the main
window into the taskbar when the chat is destroyed.  The probe checks the chat is now
an unowned top-level window, that opening a contact shows the conversation separator
(not the channel one), and that closing the chat leaves the main window visible and not
minimized.  It also checks the safety guard: if main was visible at open and ends up
iconic, closing the chat restores it.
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
RUN = os.path.join(HERE, "run-chat-close")
PORT = 5099
ROOM_PREFIX = "a1b2c3d4e5f6"

WM_COMMAND = 0x0111
WM_CLOSE = 0x0010
WM_APP_OPEN = 0x8000 + 10
WM_GETTEXT, WM_GETTEXTLENGTH = 0x000D, 0x000E
ID_CHAT_CLOSE = 971
ID_TRAY_EXIT = 934
SW_MINIMIZE = 6
GW_OWNER = 4

u = ctypes.windll.user32
results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    detail = detail if isinstance(detail, str) else str(detail)
    print("  %-56s %-6s %s" % (name, "ok" if ok else "FAIL",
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


def chat_log_text(chat):
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
    def cb(h, l):
        b = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(h, b, 64)
        if b.value == "MeshCoreLog":
            found.append(h)
        return True

    u.EnumChildWindows(chat, cb, 0)
    if not found:
        return ""
    h = found[0]
    n = u.SendMessageW(h, WM_GETTEXTLENGTH, 0, 0)
    buf = ctypes.create_unicode_buffer(n + 2)
    u.SendMessageW(h, WM_GETTEXT, n + 1, buf)
    return buf.value


def main_ok(main_w, proc, chat=0):
    return (bool(main_w) and bool(u.IsWindow(main_w)) and
            bool(u.IsWindowVisible(main_w)) and not u.IsIconic(main_w) and
            proc.poll() is None and (not chat or not u.IsWindow(chat)))


def stop_server(p):
    if p is None:
        return
    p.terminate()
    try:
        p.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        p.kill()


def close_client(proc, main_w):
    if main_w and u.IsWindow(main_w):
        u.PostMessageW(main_w, WM_COMMAND, ID_TRAY_EXIT, 0)
    end = time.time() + 8
    while time.time() < end and proc.poll() is None:
        time.sleep(0.2)
    if proc.poll() is None:
        proc.kill()


def open_chat_wait(proc, main_w, log_path):
    mark = len(read_text(log_path))
    u.PostMessageW(main_w, WM_APP_OPEN, 0, 0)
    return wait_for(lambda: bool(find_window("MeshCoreChatW", proc.pid)) and
                    "chat: opened " in read_text(log_path)[mark:], 12)


def main():
    if not os.path.exists(EXE):
        print("no noconnect.exe - build it first")
        return 1
    shutil.rmtree(RUN, ignore_errors=True)
    os.makedirs(RUN)
    shutil.copy2(EXE, os.path.join(RUN, "noconnect.exe"))
    open(os.path.join(RUN, "noconnect.ini"), "w", newline="\r\n").write(
        "host=127.0.0.1\nport=%d\nsound=0\npane=0\nlang=ru\n" % PORT)
    log_path = os.path.join(RUN, "noconnect.log")
    server = subprocess.Popen(
        [sys.executable, "-u", os.path.join(HERE, "mock_companion.py"),
         "--port", str(PORT)],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    time.sleep(0.8)
    if server.poll() is not None:
        print("mock companion died:\n%s" % server.stdout.read())
        return 1
    proc = subprocess.Popen([os.path.join(RUN, "noconnect.exe"), "--allow-multi",
                             "--open=" + ROOM_PREFIX], cwd=RUN)
    main_w = 0
    try:
        main_w = 0
        ok = wait_for(lambda: bool(find_window("MeshCoreMainW", proc.pid)), 12)
        main_w = find_window("MeshCoreMainW", proc.pid)
        check("client starts", bool(main_w))
        if not ok or not main_w:
            return 1
        ok_chat = wait_for(lambda: bool(find_window("MeshCoreChatW", proc.pid)) and
                           "chat: opened " in read_text(log_path), 25)
        chat = find_window("MeshCoreChatW", proc.pid)
        check("contact chat opens", ok_chat and bool(chat))
        if not chat:
            return 1
        check("chat window is unowned (no Win7 owner-chain minimize)",
              u.GetWindow(chat, GW_OWNER) == 0, "owner=%s" % u.GetWindow(chat, GW_OWNER))
        txt = chat_log_text(chat)
        check("contact separator says conversation opened",
              "--- \u043e\u0442\u043a\u0440\u044b\u0442 \u0434\u0438\u0430\u043b\u043e\u0433 ---" in txt,
              repr(txt[:120]))
        check("contact separator does not say channel opened",
              "--- \u043a\u0430\u043d\u0430\u043b \u043e\u0442\u043a\u0440\u044b\u0442 ---" not in txt)
        check("main stays visible and normal while chat is open",
              main_ok(main_w, proc), "iconic=%d visible=%d proc=%s" %
              (u.IsIconic(main_w), u.IsWindowVisible(main_w), proc.poll()))

        # close with the title-bar X path (WM_CLOSE, as DefWindowProc gets from SC_CLOSE)
        mark = len(read_text(log_path))
        u.PostMessageW(chat, WM_CLOSE, 0, 0)
        check("chat closes via X/close", wait_for(
            lambda: (not u.IsWindow(chat)) and "chat: closed idx=" in read_text(log_path)[mark:], 6))
        time.sleep(0.6)
        check("closing chat leaves main visible, not minimized",
              main_ok(main_w, proc, chat),
              "iconic=%d visible=%d proc=%s" %
              (u.IsIconic(main_w), u.IsWindowVisible(main_w), proc.poll()))
        after = read_text(log_path)[mark:]
        check("no tray-hide or minimize lines after close",
              "tray: hidden" not in after and
              "SIZE_MINIMIZED" not in after and
              "restored from minimized" not in after, "")

        # close from the chat menu / tool path (ID_CHAT_CLOSE)
        ok_reopen = open_chat_wait(proc, main_w, log_path)
        chat2 = find_window("MeshCoreChatW", proc.pid)
        check("chat reopens after close", ok_reopen and bool(chat2))
        if chat2:
            mark = len(read_text(log_path))
            u.PostMessageW(chat2, WM_COMMAND, ID_CHAT_CLOSE, 0)
            check("ID_CHAT_CLOSE closes chat", wait_for(
                lambda: (not u.IsWindow(chat2)) and
                "chat: closed idx=" in read_text(log_path)[mark:], 6))
            time.sleep(0.5)
            check("main still visible after menu close",
                  main_ok(main_w, proc, chat2),
                  "iconic=%d visible=%d proc=%s" %
                  (u.IsIconic(main_w), u.IsWindowVisible(main_w), proc.poll()))

        # safety guard: main was visible at open, gets minimized, closing chat restores it
        ok_reopen3 = open_chat_wait(proc, main_w, log_path)
        chat3 = find_window("MeshCoreChatW", proc.pid)
        check("chat opens for guard check", ok_reopen3 and bool(chat3))
        if chat3:
            u.ShowWindow(main_w, SW_MINIMIZE)
            wait_for(lambda: bool(u.IsIconic(main_w)), 3)
            mark = len(read_text(log_path))
            u.PostMessageW(chat3, WM_CLOSE, 0, 0)
            ok_restore = wait_for(
                lambda: (not u.IsWindow(chat3)) and not u.IsIconic(main_w) and
                bool(u.IsWindowVisible(main_w)), 6)
            check("closing chat restores an iconic main (guard)",
                  ok_restore and
                  "chat: main restored from minimized after closing chat" in read_text(log_path)[mark:],
                  "iconic=%d visible=%d" % (u.IsIconic(main_w), u.IsWindowVisible(main_w)))
    finally:
        close_client(proc, main_w)
        stop_server(server)
    passed = sum(1 for r in results if r)
    print("checks=%d passed=%d" % (len(results), passed))
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
