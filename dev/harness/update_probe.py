# -*- coding: utf-8 -*-
"""Update check: GitHub releases/latest over HTTP(S), startup and manual.

    python dev/harness/update_probe.py

A local HTTP server stands in for GitHub (MESHCORE_UPDATE_URL overrides the URL for
the test, the same way MESHCORE_BLE_EXE overrides the BLE helper). Cases:
  * startup check finds a newer release -> asks once, remembers updseen= in the ini;
  * second start with the same tag stays quiet;
  * same version -> no dialog, log says newer=0;
  * manual Help -> Check for updates: newer asks, same reports "latest", failure reports
    the error; the settings checkbox toggles checkupd= in the ini.
"""
import ctypes
import ctypes.wintypes as w
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
EXE = os.environ.get("MC_EXE", os.path.join(REPO, "noconnect.exe"))
RUN = os.path.join(HERE, "run-update")

u = ctypes.windll.user32
u.IsWindowVisible.argtypes = [w.HWND]
u.IsWindowVisible.restype = w.BOOL
u.IsWindow.argtypes = [w.HWND]
u.IsWindow.restype = w.BOOL
WM_COMMAND = 0x0111
BM_CLICK = 0x00F5
BM_GETCHECK = 0x00F0
ID_TRAY_EXIT = 934
ID_SET_OPEN = 1003
ID_SET_CHECKUPD = 1169
ID_MENU_UPD = 1490
ID_MB_OK = 1400
ID_MB_CANCEL = 1401

results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print("  %-58s %-4s %s" % (name, "ok" if ok else "FAIL", detail))
    return bool(ok)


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


def class_name(h):
    b = ctypes.create_unicode_buffer(128)
    u.GetClassNameW(h, b, 128)
    return b.value


def title_of(h):
    b = ctypes.create_unicode_buffer(256)
    u.GetWindowTextW(h, b, 256)
    return b.value


def window_of_class(pid, cls):
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
    def cb(h, l):
        p = w.DWORD(0)
        u.GetWindowThreadProcessId(h, ctypes.byref(p))
        if p.value == pid and class_name(h) == cls and u.IsWindowVisible(h):
            found.append(h)
        return True

    u.EnumWindows(cb, 0)
    return found[-1] if found else 0


def source_version():
    s = open(os.path.join(REPO, "noconnect.c"), encoding="ascii").read()
    m = re.search(r'#define\s+MC_APP_VERSION\s+"([^"]+)"', s)
    return m.group(1) if m else "0.0.0"


CUR = source_version()
PORTS = {"newer": 0, "same": 0, "fail": 0, "bad": 0}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        path = self.path.split("?")[0]
        key = path.strip("/")
        if key in PORTS:
            PORTS[key] += 1
        host = self.headers.get("Host", "127.0.0.1")
        base = "http://" + host
        if key == "newer":
            body = {"tag_name": "v9.9.9-alpha", "html_url": base + "/release"}
            raw = json.dumps(body).encode()
            code = 200
        elif key == "same":
            body = {"tag_name": "v" + CUR, "html_url": base + "/release"}
            raw = json.dumps(body).encode()
            code = 200
        elif key == "older":
            body = {"tag_name": "v0.0.1-alpha", "html_url": base + "/release"}
            raw = json.dumps(body).encode()
            code = 200
        elif key == "bad":
            raw = b"<html>not json</html>"
            code = 200
        else:
            raw = b'{"message":"error"}'
            code = 500
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def prep(tag, extra_ini=""):
    d = os.path.join(RUN, tag)
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d)
    shutil.copy2(EXE, os.path.join(d, "noconnect.exe"))
    ble = os.path.join(REPO, "noconnect-ble.exe")
    if os.path.exists(ble):
        shutil.copy2(ble, os.path.join(d, "noconnect-ble.exe"))
    with open(os.path.join(d, "noconnect.ini"), "w", newline="\r\n") as f:
        f.write("host=192.0.2.1\nport=5000\nsound=0\nlang=ru\nhints=1\nautobackup=0\n" + extra_ini)
    return d


def launch(d, path):
    env = dict(os.environ)
    env["MESHCORE_UPDATE_URL"] = "http://127.0.0.1:%d/%s" % (server.server_port, path)
    app = subprocess.Popen([os.path.join(d, "noconnect.exe"), "--allow-multi"], cwd=d, env=env)
    logp = os.path.join(d, "noconnect.log")
    wait_for(lambda: "init: main shown" in read_text(logp), 25)
    main = 0
    for _ in range(80):
        main = window_of_class(app.pid, "MeshCoreMainW")
        if main:
            break
        time.sleep(0.1)
    return app, logp, main


def stop(app):
    st = window_of_class(app.pid, "MeshCoreSettingsW")
    if st:
        u.PostMessageW(st, 0x0010, 0, 0)
        time.sleep(0.2)
    mb = window_of_class(app.pid, "MeshCoreMsgBoxW")
    if mb:
        u.PostMessageW(mb, WM_COMMAND, ID_MB_CANCEL, 0)
        time.sleep(0.2)
    main = window_of_class(app.pid, "MeshCoreMainW")
    if main:
        u.PostMessageW(main, WM_COMMAND, ID_TRAY_EXIT, 0)
    try:
        app.wait(6)
    except Exception:
        app.kill()


def wait_msgbox(pid, timeout=8):
    h = 0
    end = time.time() + timeout
    while time.time() < end:
        h = window_of_class(pid, "MeshCoreMsgBoxW")
        if h:
            return h
        time.sleep(0.1)
    return 0


def answer(mb, bid):
    u.PostMessageW(mb, WM_COMMAND, bid, 0)
    time.sleep(0.4)


def main():
    global server
    if not os.path.exists(EXE):
        print("no noconnect.exe - build it first")
        return 1
    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    ok = True

    # ---- A: startup check, newer release -> asks once, remembers updseen ----
    d = prep("auto-newer", "checkupd=1\n")
    app, logp, main_h = launch(d, "newer")
    try:
        got = wait_for(lambda: "update: offered v9.9.9-alpha (manual=0)" in read_text(logp), 12)
        mb = wait_msgbox(app.pid)
        ok &= check("A: startup check finds the newer release and offers it",
                    got and bool(mb) and "update: check manual=0 ok=1 latest=v9.9.9-alpha current=%s newer=1" % CUR
                    in read_text(logp), read_text(logp)[-300:].replace("\r\n", " | "))
        if mb:
            ok &= check("A: update dialog is titled Update with two buttons",
                        title_of(mb) == "Обновление" and
                        bool(u.GetDlgItem(mb, ID_MB_OK)) and bool(u.GetDlgItem(mb, ID_MB_CANCEL)),
                        title_of(mb))
            answer(mb, ID_MB_CANCEL)
            ok &= check("A: Cancel closes the dialog and stores updseen in the ini",
                        wait_for(lambda: not window_of_class(app.pid, "MeshCoreMsgBoxW"), 3) and
                        "updseen=v9.9.9-alpha" in read_text(os.path.join(d, "noconnect.ini")))
        # close and run again with the same release: quiet, but the check still runs
        stop(app)
        n0 = PORTS["newer"]
        app, logp, main_h = launch(d, "newer")
        ok &= check("B: second start checks again but stays quiet for a seen tag",
                    wait_for(lambda: "update: v9.9.9-alpha already offered, staying quiet" in read_text(logp), 10)
                    and PORTS["newer"] > n0)
        time.sleep(0.5)
        ok &= check("B: no dialog for an already offered version",
                    not window_of_class(app.pid, "MeshCoreMsgBoxW"))
    finally:
        stop(app)

    # ---- C: startup check with the same version -> no dialog ----
    d = prep("auto-same", "checkupd=1\n")
    app, logp, main_h = launch(d, "same")
    try:
        ok &= check("C: same version logs newer=0 and shows nothing",
                    wait_for(lambda: "update: check manual=0 ok=1 latest=v%s current=%s newer=0" % (CUR, CUR)
                             in read_text(logp), 12))
        time.sleep(0.5)
        ok &= check("C: no dialog when up to date", not window_of_class(app.pid, "MeshCoreMsgBoxW"))
    finally:
        stop(app)

    # ---- D: manual check, newer -> asks; Cancel ----
    d = prep("manual-newer", "checkupd=0\n")
    n_before = PORTS["newer"]
    app, logp, main_h = launch(d, "newer")
    try:
        time.sleep(0.6)
        ok &= check("D: checkupd=0 skips the startup request",
                    "update: startup check skipped" in read_text(logp) and PORTS["newer"] == n_before,
                    "requests=%d" % (PORTS["newer"] - n_before))
        u.PostMessageW(main_h, WM_COMMAND, ID_MENU_UPD, 0)
        got = wait_for(lambda: "update: offered v9.9.9-alpha (manual=1)" in read_text(logp), 10)
        mb = wait_msgbox(app.pid)
        ok &= check("D: Help -> Check for updates asks about the newer release",
                    got and bool(mb) and
                    "update: check manual=1 ok=1 latest=v9.9.9-alpha current=%s newer=1" % CUR in read_text(logp))
        if mb:
            answer(mb, ID_MB_CANCEL)
            ok &= check("D: Cancel closes the manual dialog",
                        wait_for(lambda: not window_of_class(app.pid, "MeshCoreMsgBoxW"), 3))
    finally:
        stop(app)

    # ---- E: manual check, up to date -> info box with one button ----
    d = prep("manual-same", "checkupd=0\n")
    app, logp, main_h = launch(d, "same")
    try:
        time.sleep(0.5)
        u.PostMessageW(main_h, WM_COMMAND, ID_MENU_UPD, 0)
        mb = wait_msgbox(app.pid)
        ok &= check("E: manual check up to date reports it in a one-button box",
                    bool(mb) and
                    "update: check manual=1 ok=1 latest=v%s current=%s newer=0" % (CUR, CUR) in read_text(logp) and
                    bool(u.GetDlgItem(mb, ID_MB_OK)) and not u.GetDlgItem(mb, ID_MB_CANCEL),
                    "mb=%s" % bool(mb))
        if mb:
            answer(mb, ID_MB_OK)
            ok &= check("E: OK closes the info box",
                        wait_for(lambda: not window_of_class(app.pid, "MeshCoreMsgBoxW"), 3))
    finally:
        stop(app)

    # ---- F: manual check, server error -> failure box ----
    d = prep("manual-fail", "checkupd=0\n")
    app, logp, main_h = launch(d, "fail")
    try:
        time.sleep(0.5)
        u.PostMessageW(main_h, WM_COMMAND, ID_MENU_UPD, 0)
        mb = wait_msgbox(app.pid)
        ok &= check("F: a failed check logs ok=0 and shows a failure box",
                    bool(mb) and
                    "update: check manual=1 ok=0 latest=- current=%s newer=0" % CUR in read_text(logp) and
                    bool(u.GetDlgItem(mb, ID_MB_OK)),
                    "mb=%s" % bool(mb))
        if mb:
            answer(mb, ID_MB_OK)
    finally:
        stop(app)

    # ---- G: settings checkbox toggles checkupd in the ini ----
    d = prep("settings-toggle", "checkupd=1\n")
    app, logp, main_h = launch(d, "same")
    try:
        time.sleep(0.5)
        u.PostMessageW(main_h, WM_COMMAND, ID_SET_OPEN, 0)
        st = 0
        for _ in range(80):
            st = window_of_class(app.pid, "MeshCoreSettingsW")
            if st:
                break
            time.sleep(0.1)
        cb = u.GetDlgItem(st, ID_SET_CHECKUPD) if st else 0
        ok &= check("G: View tab has the startup update checkbox, ticked by default",
                    bool(cb) and u.SendMessageW(cb, BM_GETCHECK, 0, 0) == 1)
        if cb:
            u.SendMessageW(cb, BM_CLICK, 0, 0)
            ok &= check("G: unticking it writes checkupd=0 and logs the change",
                        wait_for(lambda: "update: startup check off (settings)" in read_text(logp), 3) and
                        "checkupd=0" in read_text(os.path.join(d, "noconnect.ini")))
            u.SendMessageW(cb, BM_CLICK, 0, 0)
            ok &= check("G: ticking it back writes checkupd=1",
                        wait_for(lambda: "checkupd=1" in read_text(os.path.join(d, "noconnect.ini")), 3))
    finally:
        stop(app)

    server.shutdown()
    passed = sum(1 for r in results if r)
    print("\nchecks=%d passed=%d" % (len(results), passed))
    print("ok=1" if passed == len(results) else "ok=0")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
