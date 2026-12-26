# -*- coding: utf-8 -*-
"""Audit finding 9: message text must stay out of the technical log and diagnostics.

Sends one DM and one channel message with unique control phrases through the real UI
(against the localhost mock companion, no radio), then writes the diagnostics report.
Checks:
  * neither phrase appears in noconnect.log or noconnect-diagnostics.txt;
  * the operation is still traceable (pending / MSG_SENT tag / ACK / channel send bytes);
  * the phrases do reach the chat UI and the DM history, so the messages were not lost.

    python dev/harness/log_privacy_probe.py
"""
import ctypes
import ctypes.wintypes as w
import os
import shutil
import socket
import subprocess
import sys
import time

import winfind

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
EXE = os.environ.get("MC_EXE", os.path.join(REPO, "noconnect.exe"))
RUN = os.path.join(HERE, "run-log-privacy")

u = ctypes.windll.user32
WM_COMMAND = 0x0111
WM_SETTEXT = 0x000C
WM_GETTEXT = 0x000D
WM_GETTEXTLENGTH = 0x000E
WM_CLOSE = 0x0010
ID_CHAT_INPUT = 941
ID_CHAT_SEND = 942
ID_EDIT_INPUT = 911
ID_BTN_SEND = 912
ID_CTX_OPENCHAT = 9010
ID_TRAY_EXIT = 934
ID_MENU_DIAG = 1334
DM_PHRASE = "ZX-DM-CONTROL-111"
CHAN_PHRASE = "ZX-CHAN-CONTROL-222"

results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print("  %-50s %-6s %s" % (name, "ok" if ok else "FAIL", detail))


def free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def wait_for(pred, timeout):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.1)
    return False


def read_text(path):
    try:
        with open(path, "rb") as f:
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def class_windows(cls, pid):
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
    def cb(h, l):
        p = w.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(p))
        b = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(h, b, 64)
        if p.value == pid and b.value == cls:
            found.append(h)
        return True

    u.EnumWindows(cb, 0)
    return found


def text_of(h):
    if not h:
        return ""
    n = u.SendMessageW(h, WM_GETTEXTLENGTH, 0, 0)
    buf = ctypes.create_unicode_buffer(n + 2)
    u.SendMessageW(h, WM_GETTEXT, n + 1, buf)
    return buf.value


def find_child_in(root, cid):
    if not root:
        return 0
    out = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
    def cb(h, l):
        out.append(h)
        return True

    u.EnumChildWindows(root, cb, 0)
    for h in out:
        if u.GetDlgCtrlID(h) == cid:
            return h
    return 0


def contact_index(run, prefix, timeout=15):
    path = os.path.join(run, "noconnect-contacts.txt")
    end = time.time() + timeout
    while time.time() < end:
        n = 0
        for line in read_text(path).splitlines():
            if not line.startswith("contact "):
                continue
            parts = line.split()
            if len(parts) > 1 and parts[1].startswith(prefix):
                return n
            n += 1
        time.sleep(0.1)
    return -1


def close_client(proc):
    h = winfind.main_window(proc.pid)
    if h:
        u.PostMessageW(h, WM_COMMAND, ID_TRAY_EXIT, 0)
    end = time.time() + 12
    while time.time() < end and proc.poll() is None:
        time.sleep(0.1)
    if proc.poll() is None:
        proc.kill()


def main():
    shutil.rmtree(RUN, ignore_errors=True)
    os.makedirs(RUN)
    shutil.copy2(EXE, os.path.join(RUN, "noconnect.exe"))
    port = free_port()
    with open(os.path.join(RUN, "noconnect.ini"), "w", newline="\r\n") as f:
        f.write("host=127.0.0.1\nport=%d\nsound=0\nlang=ru\npane=0\nchan=0\n" % port)
    mock = subprocess.Popen([sys.executable, os.path.join(HERE, "mock_companion.py"),
                             "--port", str(port)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(0.6)
    app = subprocess.Popen([os.path.join(RUN, "noconnect.exe"), "--allow-multi"], cwd=RUN)
    log_path = os.path.join(RUN, "noconnect.log")
    diag_path = os.path.join(RUN, "noconnect-diagnostics.txt")
    hist_path = os.path.join(RUN, "noconnect-history.log")
    try:
        ok = wait_for(lambda: "link: connected" in read_text(log_path), 25)
        ok = ok and wait_for(lambda: "contacts sync done: 3" in read_text(log_path), 20)
        ok = ok and wait_for(lambda: "chan: view #0 'mock'" in read_text(log_path), 15)
        check("client linked and channel ready", ok)
        if not ok:
            return 1
        ci = contact_index(RUN, "222222222222")
        check("contact index resolved", ci >= 0, "ci=%d" % ci)
        known = set(class_windows("MeshCoreChatW", app.pid))
        u.PostMessageW(winfind.main_window(app.pid), WM_COMMAND, ID_CTX_OPENCHAT, ci)
        chat = 0
        if wait_for(lambda: any(h not in known for h in class_windows("MeshCoreChatW", app.pid)), 8):
            chat = [h for h in class_windows("MeshCoreChatW", app.pid) if h not in known][0]
        check("DM chat opened", bool(chat))
        if not chat:
            return 1
        mark = len(read_text(log_path))
        inp = u.GetDlgItem(chat, ID_CHAT_INPUT)
        buf = ctypes.create_unicode_buffer(DM_PHRASE)
        u.SendMessageW(inp, WM_SETTEXT, 0, ctypes.byref(buf))
        u.PostMessageW(chat, WM_COMMAND, ID_CHAT_SEND, 0)
        dm_n = len(DM_PHRASE)
        ok = wait_for(lambda: any("dm -> Mock node (attempt 0" in l and ": %d bytes" % dm_n in l
                                  for l in read_text(log_path)[mark:].splitlines()), 10)
        ok = ok and wait_for(lambda: "ack tag=" in read_text(log_path)[mark:], 6)
        check("DM went out and was acked", ok)

        mark_ch = len(read_text(log_path))
        main_h = winfind.main_window(app.pid)
        chan_in = find_child_in(main_h, ID_EDIT_INPUT)
        buf2 = ctypes.create_unicode_buffer(CHAN_PHRASE)
        u.SendMessageW(chan_in, WM_SETTEXT, 0, ctypes.byref(buf2))
        u.PostMessageW(main_h, WM_COMMAND, ID_BTN_SEND, 0)
        ch_n = len(CHAN_PHRASE)
        ok_ch = wait_for(lambda: ("chan #0: sent %d bytes" % ch_n) in read_text(log_path)[mark_ch:], 10)
        check("channel message went out", ok_ch)
        time.sleep(0.8)

        # the message itself must still be in the chat UI and the DM history
        def children_text(hwnd):
            out = []

            @ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
            def cb(h, l):
                b = ctypes.create_unicode_buffer(64)
                u.GetClassNameW(h, b, 64)
                if b.value == "MeshCoreLog":
                    out.append(text_of(h))
                return True
            u.EnumChildWindows(hwnd, cb, 0)
            return "".join(out)
        ui_text = children_text(chat)
        check("DM phrase still shown in the chat", DM_PHRASE in ui_text)
        check("DM phrase still stored in history", DM_PHRASE in read_text(hist_path))

        # write the diagnostics report exactly as a user would
        u.PostMessageW(main_h, WM_COMMAND, ID_MENU_DIAG, 0)
        wrote = wait_for(lambda: os.path.exists(diag_path) and
                         "diag: " in read_text(log_path), 10)
        check("diagnostics report written", wrote)
        for box in class_windows("#32770", app.pid):
            u.PostMessageW(box, WM_CLOSE, 0, 0)
        time.sleep(0.3)

        log = read_text(log_path)
        diag = read_text(diag_path)
        check("DM phrase absent from noconnect.log", DM_PHRASE not in log)
        check("channel phrase absent from noconnect.log", CHAN_PHRASE not in log)
        check("DM phrase absent from diagnostics", DM_PHRASE not in diag)
        check("channel phrase absent from diagnostics", CHAN_PHRASE not in diag)
        check("delivery trace kept in the log",
              "dm: pending slot=" in log and "dm sent: route=" in log and "ack tag=" in log and
              ("chan #0: sent %d bytes" % ch_n) in log)
        check("delivery trace kept in diagnostics",
              "ack tag=" in diag and "dm sent: route=" in diag)
        check("no chat frames leaked into diagnostics", "dm -> " not in diag and "chan #0: ts=" not in diag)
    finally:
        close_client(app)
        if mock.poll() is None:
            mock.terminate()
        try:
            mock.wait(timeout=5)
        except Exception:
            mock.kill()
    passed = sum(1 for r in results if r)
    print("\nchecks=%d passed=%d" % (len(results), passed))
    return 0 if results and passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
