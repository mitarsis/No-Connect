# -*- coding: utf-8 -*-
"""Oklik ("who hears us"): zero-hop repeater discovery over a mock companion.

    python dev/harness/oklik_probe.py

The mock answers CMD_SEND_CONTROL_DATA 0x37 with five PKT_CONTROL_DATA 0x8E pushes:
known repeater, unknown full key, a duplicate of the known one, a foreign tag and an
8-byte prefix answer. The probe opens the Oklik tab, presses the owner-drawn call
button, checks the frames the mock saw and the answers the client collected, clicks
"add" on the unknown repeater and finally drives the 4-asks-per-window limit.
MESHCORE_OKLIK_LISTEN_MS / MESHCORE_OKLIK_WINDOW_MS shorten the timers for the test.
"""
import ctypes
import ctypes.wintypes as w
import os
import shutil
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
EXE = os.environ.get("MC_EXE", os.path.join(REPO, "noconnect.exe"))
RUN = os.path.join(HERE, "run-oklik")
PORT = 5099
LISTEN_MS = 700
WINDOW_MS = 7000

u = ctypes.windll.user32
WM_COMMAND = 0x0111
ID_TRAY_EXIT = 934
ID_TAB_CONTACTS = 900
ID_TAB_OKLIK = 905
ID_MENU_OKLIK = 1089

results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    detail = detail if isinstance(detail, str) else str(detail)
    print("  %-56s %-4s %s" % (name, "ok" if ok else "FAIL",
                               detail.encode("ascii", "backslashreplace").decode("ascii"),
                               ), flush=True)
    return bool(ok)


def read_log(path):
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
        time.sleep(0.1)
    return False


def class_name(h):
    b = ctypes.create_unicode_buffer(64)
    u.GetClassNameW(h, b, 64)
    return b.value


def find_main(pid):
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
    def cb(h, l):
        p = w.DWORD(0)
        u.GetWindowThreadProcessId(h, ctypes.byref(p))
        if p.value == pid and class_name(h) == "MeshCoreMainW":
            found.append(h)
        return True

    u.EnumWindows(cb, 0)
    return found[-1] if found else 0


def find_child(root, cls):
    out = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
    def cb(h, l):
        if class_name(h) == cls:
            out.append(h)
        return True

    u.EnumChildWindows(root, cb, 0)
    return out[-1] if out else 0


def client_size(h):
    r = w.RECT()
    u.GetClientRect(h, ctypes.byref(r))
    return r.right, r.bottom


def click(h, x, y):
    lp = (int(y) << 16) | (int(x) & 0xFFFF)
    u.PostMessageW(h, 0x0201, 1, lp)
    time.sleep(0.06)
    u.PostMessageW(h, 0x0202, 0, lp)


def oklik_columns(width):
    c = [0] * 8
    c[0] = 10
    c[1] = 28
    c[2] = width * 34 // 100
    if c[2] < c[1] + 110:
        c[2] = c[1] + 110
    c[3] = c[2] + 76
    c[4] = c[3] + 64
    c[5] = c[4] + 54
    c[6] = c[5] + 46
    if c[6] > width - 170:
        c[6] = width - 170
    if c[6] < c[5] + 40:
        c[6] = c[5] + 40
    c[7] = c[6] + 64
    if c[7] > width - 100:
        c[7] = width - 100
    return c


def press_call(h):
    width, _ = client_size(h)
    click(h, width - 12 - 62, 24)


def main():
    if not os.path.exists(EXE):
        print("no noconnect.exe - build it first")
        return 1
    shutil.rmtree(RUN, ignore_errors=True)
    os.makedirs(RUN)
    shutil.copy2(EXE, os.path.join(RUN, "noconnect.exe"))
    with open(os.path.join(RUN, "noconnect.ini"), "w", newline="\r\n") as f:
        f.write("host=127.0.0.1\nport=%d\nsound=0\nlang=ru\ncheckupd=0\nautobackup=0\n" % PORT)
    log_path = os.path.join(RUN, "noconnect.log")

    mock = subprocess.Popen([sys.executable, "-u", os.path.join(HERE, "mock_companion.py"),
                             "--port", str(PORT), "--remember-adds"],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    out = [""]

    def reader():
        for line in mock.stdout:
            out[0] += line

    threading.Thread(target=reader, daemon=True).start()
    time.sleep(0.8)
    if mock.poll() is not None:
        print("mock died (port busy?)")
        return 1
    env = dict(os.environ)
    env["MESHCORE_OKLIK_LISTEN_MS"] = str(LISTEN_MS)
    env["MESHCORE_OKLIK_WINDOW_MS"] = str(WINDOW_MS)
    client = subprocess.Popen([os.path.join(RUN, "noconnect.exe"), "--allow-multi"],
                              cwd=RUN, env=env)
    ok = True
    try:
        ok &= check("handshake with the mock", wait_for(
            lambda: "handshake ok" in read_log(log_path), 20))
        main_w = find_main(client.pid)
        ok &= check("main window", bool(main_w))
        if not main_w:
            return 1
        ok &= check("contacts arrived", wait_for(
            lambda: "contacts sync done" in read_log(log_path), 15))
        ok &= check("test timers logged", wait_for(
            lambda: "oklik: listen=%d ms window=%d ms" % (LISTEN_MS, WINDOW_MS)
            in read_log(log_path), 3))

        # ---- A: the tab exists, opens and shows the panel ----
        u.PostMessageW(main_w, WM_COMMAND, ID_TAB_OKLIK, 0)
        ok &= check("A: tab 905 opens the Oklik panel", wait_for(
            lambda: "oklik: panel created" in read_log(log_path), 5))
        panel = find_child(main_w, "MeshCoreOklikW")
        ok &= check("A: MeshCoreOklikW child window is visible",
                    bool(panel) and bool(u.IsWindowVisible(panel)))
        if not panel:
            return 1
        time.sleep(0.3)

        # ---- B: one call: request bytes, answers, dedupe, stale tag, listen end ----
        press_call(panel)
        ok &= check("B: ask sent with ctl=0x80, repeater filter, 11 bytes", wait_for(
            lambda: "oklik: ask ctl=0x80 filter=0x04 tag=" in out[0] and
            "len=11" in out[0], 5), out[0][-200:].replace("\n", " | "))
        ok &= check("B: client logs the ask and listening window", wait_for(
            lambda: "oklik: ask tag=" in read_log(log_path) and
            "listening %d ms" % LISTEN_MS in read_log(log_path), 3))
        ok &= check("B: known repeater answer collected", wait_for(
            lambda: "oklik: answer key=11111111" in read_log(log_path), 3))
        ok &= check("B: unknown full-key answer collected", wait_for(
            lambda: "oklik: answer key=33333333" in read_log(log_path), 3))
        ok &= check("B: prefix-only answer collected", wait_for(
            lambda: "oklik: answer key=44444444" in read_log(log_path), 3))
        ok &= check("B: foreign tag answer logged as stale", wait_for(
            lambda: "oklik: stale discover answer tag=" in read_log(log_path), 3))
        ok &= check("B: window ends with 3 answers (duplicate and stale ignored)", wait_for(
            lambda: "oklik: listen window ended, 3 answer(s)" in read_log(log_path), 3))
        ltxt = read_log(log_path)
        ok &= check("B: duplicate updated the known row, not added a fourth", wait_for(
            lambda: "oklik: answer key=11111111 adv=2 snr_them4=-20 snr_us4=-40 rssi=-99"
            in read_log(log_path), 2))
        ok &= check("B: answer carried the repeater inbound SNR (-24 = -6.00 dB)", wait_for(
            lambda: "oklik: answer key=11111111 adv=2 snr_them4=-24 snr_us4=-49 rssi=-101"
            in read_log(log_path), 2))

        # ---- C: "add" on the unknown full-key row (row 0: strongest SNR -4) ----
        width, height = client_size(panel)
        col = oklik_columns(width)
        ax = (col[7] + 4 + width - 10) // 2
        ay = 112 + 10
        click(panel, ax, ay)
        ok &= check("C: add-contact clicked on the unknown repeater", wait_for(
            lambda: "oklik: add contact key=33333333" in read_log(log_path), 3))
        ok &= check("C: mock saw 0x09 with the full key, type 2 and a name", wait_for(
            lambda: "contact add: name=b'Repeater 333333' type=2" in out[0] and
            "key=3333333333333333" in out[0], 3), out[0][-240:].replace("\n", " | "))
        ok &= check("C: radio accepted the add", wait_for(
            lambda: "contact add: the radio accepted 'Repeater 333333'"
            in read_log(log_path), 3))
        ok &= check("C: refreshed contact list resolves the added repeater", wait_for(
            lambda: "oklik: contact 33333333 is now known" in read_log(log_path), 4))

        # ---- D: the 4-asks limit inside the (shortened) window ----
        d0 = read_log(log_path)
        asks0 = out[0].count("oklik: ask ctl=")
        ended0 = d0.count("oklik: listen window ended")
        first_ask = None
        for k in range(3):
            press_call(panel)
            ok &= check("D: ask %d of the window goes out" % (k + 2), wait_for(
                lambda n=asks0 + k + 1: out[0].count("oklik: ask ctl=") >= n, 3))
            if first_ask is None:
                first_ask = time.time()
            ok &= check("D: listen window %d ends" % (k + 2), wait_for(
                lambda n=ended0 + k + 1: read_log(log_path).count(
                    "oklik: listen window ended") >= n, 3))
        asks_before = out[0].count("oklik: ask ctl=")
        press_call(panel)
        ok &= check("D: fifth ask inside the window is refused", wait_for(
            lambda: "oklik: rate limit, wait " in read_log(log_path), 2))
        time.sleep(0.3)
        ok &= check("D: refused ask sent nothing to the mock",
                    out[0].count("oklik: ask ctl=") == asks_before,
                    "asks=%d" % out[0].count("oklik: ask ctl="))
        if first_ask is not None:
            left = WINDOW_MS / 1000.0 + 0.4 - (time.time() - first_ask)
            if left > 0:
                time.sleep(left)
        press_call(panel)
        ok &= check("D: after the window a new ask goes out", wait_for(
            lambda: out[0].count("oklik: ask ctl=") == asks_before + 1, 3))

        # ---- E: menu item switches back to the Oklik tab ----
        u.PostMessageW(main_w, WM_COMMAND, ID_TAB_CONTACTS, 0)
        time.sleep(0.5)
        ok &= check("E: switching to Contacts hides the Oklik panel",
                    not u.IsWindowVisible(panel))
        u.PostMessageW(main_w, WM_COMMAND, ID_MENU_OKLIK, 0)
        ok &= check("E: Actions -> Call out repeaters shows the Oklik panel",
                    wait_for(lambda: bool(u.IsWindowVisible(panel)), 3))
    finally:
        m = find_main(client.pid)
        if m:
            u.PostMessageW(m, WM_COMMAND, ID_TRAY_EXIT, 0)
        end = time.time() + 8
        while time.time() < end and client.poll() is None:
            time.sleep(0.2)
        if client.poll() is None:
            client.kill()
        if mock.poll() is None:
            mock.terminate()
            try:
                mock.wait(3)
            except Exception:
                mock.kill()

    passed = sum(1 for r in results if r)
    print("\nchecks=%d passed=%d" % (len(results), passed))
    print("ok=1" if passed == len(results) else "ok=0")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
