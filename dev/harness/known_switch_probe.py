# -*- coding: utf-8 -*-
"""Settings -> Connection: saved node profiles switch with one button or double-click.

    python dev/harness/known_switch_probe.py

Offline mocks only: two saved profiles (Alpha, Beta), no radio/air traffic.
"""
import ctypes
import ctypes.wintypes as w
import os
import shutil
import socket
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
EXE = os.environ.get("MC_EXE", os.path.join(REPO, "noconnect.exe"))
RUN = os.path.join(HERE, "run-knownswitch")

u = ctypes.windll.user32
WM_COMMAND = 0x0111
ID_SET_OPEN = 1003
ID_SET_CLOSE = 1016
ID_SET_TAB = 1017
ID_SET_HOST = 1010
ID_SET_PORT = 1011
ID_SET_NAME = 1020
ID_SET_NODEINFO = 1027
ID_NODE_CURRENT = 9111
ID_SET_KNOWN_LIST = 1159
ID_SET_KNOWN_GO = 1160
ID_TRAY_EXIT = 934
LB_GETCOUNT = 0x018B
LB_SETCURSEL = 0x0186
LBN_DBLCLK = 2

results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print("  %-50s %-5s %s" % (name, "ok" if ok else "FAIL", detail))
    return bool(ok)


def free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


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


def find_window(cls, pid):
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
    def cb(h, l):
        b = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(h, b, 64)
        if b.value == cls:
            p = w.DWORD()
            u.GetWindowThreadProcessId(h, ctypes.byref(p))
            if not pid or p.value == pid:
                found.append(h)
        return True

    u.EnumWindows(cb, 0)
    return found[0] if found else 0


def text_of(h):
    if not h:
        return ""
    n = u.SendMessageW(h, 0x000E, 0, 0)
    buf = ctypes.create_unicode_buffer(n + 2)
    u.SendMessageW(h, 0x000D, n + 1, buf)
    return buf.value


def click_tab(st, idx):
    tab = u.GetDlgItem(st, ID_SET_TAB)
    x, y = idx * 80 + 40, 15
    lp = (y << 16) | x
    u.PostMessageW(tab, 0x0201, 1, lp)
    u.PostMessageW(tab, 0x0202, 0, lp)


def menu_item_text(hwnd, want_id):
    m = u.GetMenu(hwnd)

    def walk(hm):
        if not hm:
            return ""
        for i in range(u.GetMenuItemCount(hm)):
            if u.GetMenuItemID(hm, i) == want_id:
                buf = ctypes.create_unicode_buffer(256)
                u.GetMenuStringW(hm, i, buf, 256, 0x400)
                return buf.value
            sub = u.GetSubMenu(hm, i)
            if sub:
                r = walk(sub)
                if r:
                    return r
        return ""
    return walk(m)


def start_mock(host, port, name):
    p = subprocess.Popen([sys.executable, "-u", os.path.join(HERE, "mock_companion.py"),
                          "--host", host, "--port", str(port), "--node-name", name,
                          "--chans", "1", "--quiet-chan"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return p


def stop_proc(p):
    if p is None:
        return
    if p.poll() is None:
        p.terminate()
    try:
        p.wait(timeout=5)
    except Exception:
        p.kill()


def stop_client(app):
    h = find_window("MeshCoreMainW", app.pid)
    if h:
        u.PostMessageW(h, WM_COMMAND, ID_TRAY_EXIT, 0)
    try:
        app.wait(timeout=8)
    except Exception:
        app.kill()


def main():
    if not os.path.exists(EXE):
        print("no noconnect.exe - build it first")
        return 2
    shutil.rmtree(RUN, ignore_errors=True)
    os.makedirs(RUN)
    shutil.copy2(EXE, os.path.join(RUN, "noconnect.exe"))
    p1, p2 = free_port(), free_port()
    while p2 == p1:
        p2 = free_port()
    h1, h2 = "127.0.0.2", "127.0.0.3"
    m1 = start_mock(h1, p1, "Alpha")
    m2 = start_mock(h2, p2, "Beta")
    time.sleep(0.5)
    ini = os.path.join(RUN, "noconnect.ini")
    with open(ini, "w", newline="\r\n") as f:
        f.write("host=%s\nport=%d\nsaved=Alpha|%s|%d\nsaved=Beta|%s|%d\n"
                "sound=0\nlang=ru\nhints=1\n" % (h1, p1, h1, p1, h2, p2))
    logp = os.path.join(RUN, "noconnect.log")
    app = subprocess.Popen([os.path.join(RUN, "noconnect.exe"), "--allow-multi"], cwd=RUN)
    try:
        check("initial link reaches Alpha", wait_for(
            lambda: "handshake ok, node name: Alpha" in read_text(logp), 20))
        mainw = find_window("MeshCoreMainW", app.pid)
        u.PostMessageW(mainw, WM_COMMAND, ID_SET_OPEN, 0)
        st = 0
        for _ in range(60):
            st = find_window("MeshCoreSettingsW", app.pid)
            if st:
                break
            time.sleep(0.2)
        check("settings window opens", bool(st))
        if not st:
            return 1
        mark = len(read_text(logp))
        click_tab(st, 1)
        check("Connection tab opens", wait_for(
            lambda: "settings: tab 1" in read_text(logp)[mark:], 4))
        lb = u.GetDlgItem(st, ID_SET_KNOWN_LIST)
        nrows = u.SendMessageW(lb, LB_GETCOUNT, 0, 0) if lb else -1
        check("saved profiles are listed", nrows == 2, "rows=%d" % nrows)
        # one button click switches to Beta
        u.SendMessageW(lb, LB_SETCURSEL, 1, 0)
        mark = len(read_text(logp))
        u.PostMessageW(st, WM_COMMAND, ID_SET_KNOWN_GO, 0)
        check("Switch selects Beta and reconnects", wait_for(
            lambda: "settings: quick switch to saved profile 1 'Beta'" in read_text(logp)[mark:] and
                    "handshake ok, node name: Beta" in read_text(logp)[mark:], 20))
        check("Connection fields follow Beta", wait_for(
            lambda: text_of(u.GetDlgItem(st, ID_SET_HOST)) == h2 and
                    text_of(u.GetDlgItem(st, ID_SET_PORT)) == str(p2), 6),
            (text_of(u.GetDlgItem(st, ID_SET_HOST)), text_of(u.GetDlgItem(st, ID_SET_PORT))))
        check("Node tab follows Beta after the handshake", wait_for(
            lambda: text_of(u.GetDlgItem(st, ID_SET_NAME)) == "Beta" and
                    "Beta" in text_of(u.GetDlgItem(st, ID_SET_NODEINFO)), 8),
            (text_of(u.GetDlgItem(st, ID_SET_NAME)),
             text_of(u.GetDlgItem(st, ID_SET_NODEINFO))))
        check("Node menu current line says Beta", wait_for(
            lambda: "Beta" in menu_item_text(mainw, ID_NODE_CURRENT) and
                    "Alpha" not in menu_item_text(mainw, ID_NODE_CURRENT), 6),
            menu_item_text(mainw, ID_NODE_CURRENT))
        check("ini now keeps Beta as current", ("port=%d" % p2) in read_text(ini))
        # the old mock may die when the client drops it; restart Alpha for the way back
        stop_proc(m1)
        m1 = start_mock(h1, p1, "Alpha")
        time.sleep(0.4)
        # double-click on Alpha switches back
        u.SendMessageW(lb, LB_SETCURSEL, 0, 0)
        mark = len(read_text(logp))
        u.PostMessageW(st, WM_COMMAND, (LBN_DBLCLK << 16) | ID_SET_KNOWN_LIST, lb)
        check("double-click selects Alpha and reconnects", wait_for(
            lambda: "settings: quick switch to saved profile 0 'Alpha'" in read_text(logp)[mark:] and
                    "handshake ok, node name: Alpha" in read_text(logp)[mark:], 20))
        check("Connection fields follow Alpha", wait_for(
            lambda: text_of(u.GetDlgItem(st, ID_SET_HOST)) == h1 and
                    text_of(u.GetDlgItem(st, ID_SET_PORT)) == str(p1), 6))
        check("Node tab and menu follow Alpha", wait_for(
            lambda: text_of(u.GetDlgItem(st, ID_SET_NAME)) == "Alpha" and
                    "Alpha" in menu_item_text(mainw, ID_NODE_CURRENT) and
                    "Beta" not in menu_item_text(mainw, ID_NODE_CURRENT), 8),
            (text_of(u.GetDlgItem(st, ID_SET_NAME)),
             menu_item_text(mainw, ID_NODE_CURRENT)))
        check("client still alive", app.poll() is None)
        u.PostMessageW(st, WM_COMMAND, ID_SET_CLOSE, 0)
    finally:
        stop_client(app)
        stop_proc(m1)
        stop_proc(m2)

    # ---- B: no saved profiles gives a placeholder, Switch explains why ----
    run2 = os.path.join(HERE, "run-knownswitch-empty")
    shutil.rmtree(run2, ignore_errors=True)
    os.makedirs(run2)
    shutil.copy2(EXE, os.path.join(run2, "noconnect.exe"))
    with open(os.path.join(run2, "noconnect.ini"), "w", newline="\r\n") as f:
        f.write("host=127.0.0.1\nport=1\nsound=0\nlang=ru\nhints=1\n")
    logp2 = os.path.join(run2, "noconnect.log")
    app2 = subprocess.Popen([os.path.join(run2, "noconnect.exe"), "--allow-multi"], cwd=run2)
    try:
        wait_for(lambda: "init: main window created" in read_text(logp2), 20)
        mainw = find_window("MeshCoreMainW", app2.pid)
        u.PostMessageW(mainw, WM_COMMAND, ID_SET_OPEN, 0)
        st = 0
        for _ in range(60):
            st = find_window("MeshCoreSettingsW", app2.pid)
            if st:
                break
            time.sleep(0.2)
        mark = len(read_text(logp2))
        click_tab(st, 1)
        wait_for(lambda: "settings: tab 1" in read_text(logp2)[mark:], 4)
        lb = u.GetDlgItem(st, ID_SET_KNOWN_LIST)
        nrows = u.SendMessageW(lb, LB_GETCOUNT, 0, 0) if lb else -1
        check("empty list shows one placeholder row", nrows == 1, "rows=%d" % nrows)
        mark = len(read_text(logp2))
        u.SendMessageW(lb, LB_SETCURSEL, 0, 0)
        u.PostMessageW(st, WM_COMMAND, ID_SET_KNOWN_GO, 0)
        check("Switch on placeholder explains how to save", wait_for(
            lambda: "settings: known-node switch without a saved profile selected"
                    in read_text(logp2)[mark:], 5))
        check("placeholder did not switch the link",
              "nodes: switching" not in read_text(logp2)[mark:])
    finally:
        stop_client(app2)

    # ---- C: a live handshake remembers a direct TCP node automatically ----
    run3 = os.path.join(HERE, "run-knownswitch-auto")
    shutil.rmtree(run3, ignore_errors=True)
    os.makedirs(run3)
    shutil.copy2(EXE, os.path.join(run3, "noconnect.exe"))
    p3 = free_port()
    h3 = "127.0.0.2"
    m3 = start_mock(h3, p3, "AutoNode")
    time.sleep(0.4)
    ini3 = os.path.join(run3, "noconnect.ini")
    with open(ini3, "w", newline="\r\n") as f:
        f.write("host=%s\nport=%d\nsound=0\nlang=ru\nhints=1\n" % (h3, p3))
    logp3 = os.path.join(run3, "noconnect.log")
    app3 = subprocess.Popen([os.path.join(run3, "noconnect.exe"), "--allow-multi"], cwd=run3)
    try:
        check("recognized node: handshake reaches AutoNode", wait_for(
            lambda: "handshake ok, node name: AutoNode" in read_text(logp3), 20))
        check("recognized node is saved automatically", wait_for(
            lambda: ("nodes: saved 'AutoNode' (%s:%d)" % (h3, p3)) in read_text(logp3) and
                    ("saved=AutoNode|%s|%d" % (h3, p3)) in read_text(ini3), 8))
        mainw = find_window("MeshCoreMainW", app3.pid)
        u.PostMessageW(mainw, WM_COMMAND, ID_SET_OPEN, 0)
        st = 0
        for _ in range(60):
            st = find_window("MeshCoreSettingsW", app3.pid)
            if st:
                break
            time.sleep(0.2)
        mark = len(read_text(logp3))
        click_tab(st, 1)
        wait_for(lambda: "settings: tab 1" in read_text(logp3)[mark:], 4)
        lb = u.GetDlgItem(st, ID_SET_KNOWN_LIST)
        nrows = u.SendMessageW(lb, LB_GETCOUNT, 0, 0) if lb else -1
        check("recognized node appears in Settings without manual save", nrows == 1,
              "rows=%d" % nrows)
    finally:
        stop_client(app3)
        stop_proc(m3)

    passed = sum(1 for r in results if r)
    print("\nchecks=%d passed=%d" % (len(results), passed))
    return 0 if results and passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
