# -*- coding: utf-8 -*-
"""First-run setup card: explains the client, connects, and gets out of the way.

    python dev/harness/first_run_probe.py

Offline mock_companion, fresh profile with no ini:
  * the card appears once with address/port fields, COM switch, Find, Later,
    Settings and the primary Connect button;
  * typing a port and pressing Connect links the client; the card reports the
    node name and turns the primary button into "Continue", which closes the
    card, shows the main window and persists the ini;
  * localhost:5000 (when free) connects without any click and shows the node;
  * Later closes the card; All settings opens Settings -> Connection.
"""
import ctypes
import ctypes.wintypes as wt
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
RUN = os.path.join(HERE, "run-first-run")

u = ctypes.windll.user32
WM_COMMAND = 0x0111
WM_SETTEXT = 0x000C
WM_GETTEXT = 0x000D
WM_GETTEXT_LENGTH = 0x000E
BM_CLICK = 0x00F5
BM_GETCHECK = 0x00F0
ID_TRAY_EXIT = 934
ID_FR_SETTINGS = 1293
ID_FR_CONNECT = 1460
ID_FR_FIND = 1461
ID_FR_COMCHK = 1462
ID_FR_COM = 1463
ID_FR_HOST = 1464
ID_FR_PORT = 1465
ID_FR_STATUS = 1466
ID_FR_INTRO1 = 1473
ID_FR_INTRO2 = 1474
ID_FR_NEXT2 = 1471
ID_FR_NEXT3 = 1472
ID_FR_NEXT4 = 1475
ID_FR_NEXT5 = 1476
ID_FR_NEXT6 = 1477
ID_FR_IDENT = 1478
ID_FR_IDENT_HINT = 1479
ID_PICK_MANY_LIST = 4001
ID_PICK_MANY_ALL = 4002
ID_FR_LATER = 1468

results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print("  %-56s %-4s %s" % (name, "ok" if ok else "FAIL", detail))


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


def cls_of(h):
    b = ctypes.create_unicode_buffer(128)
    u.GetClassNameW(h, b, 128)
    return b.value


def win_text(h):
    n = int(u.SendMessageW(h, WM_GETTEXT_LENGTH, 0, 0))
    b = ctypes.create_unicode_buffer(n + 2)
    u.SendMessageW(h, WM_GETTEXT, n + 1, ctypes.cast(b, ctypes.c_void_p))
    return b.value


def set_text(h, s):
    u.SendMessageW(h, WM_SETTEXT, 0, ctypes.c_wchar_p(s))


def window_of_class(pid, cls):
    out = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
    def cb(h, l):
        p = wt.DWORD(0)
        u.GetWindowThreadProcessId(h, ctypes.byref(p))
        if p.value == pid and cls_of(h) == cls and u.IsWindowVisible(h):
            out.append(h)
        return True

    u.EnumWindows(cb, 0)
    return out[-1] if out else 0


def child(card, cid):
    return u.GetDlgItem(card, cid)


class WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [("length", wt.UINT), ("flags", wt.UINT), ("showCmd", wt.UINT),
                ("ptMinPosition", wt.POINT), ("ptMaxPosition", wt.POINT),
                ("rcNormalPosition", wt.RECT)]


def main_is_normal(h):
    """Visible, not iconic and not parked as SW_SHOWMINIMIZED in its placement."""
    if not h or not u.IsWindowVisible(h) or u.IsIconic(h):
        return False
    pl = WINDOWPLACEMENT()
    pl.length = ctypes.sizeof(pl)
    if not u.GetWindowPlacement(h, ctypes.byref(pl)):
        return False
    return pl.showCmd != 2   # SW_SHOWMINIMIZED


def card_is_unowned(card):
    return not u.GetWindow(card, 4)   # GW_OWNER


def prep(tag):
    d = os.path.join(RUN, tag)
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d)
    shutil.copy2(EXE, os.path.join(d, "noconnect.exe"))
    return d


def start_mock(port, name=None):
    cmd = [sys.executable, os.path.join(HERE, "mock_companion.py"),
           "--port", str(port), "--chans", "1", "--quiet-chan"]
    if name:
        cmd += ["--node-name", name]
    return subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def stop_client(app):
    h = winfind.main_window(app.pid)
    if h:
        u.PostMessageW(h, WM_COMMAND, ID_TRAY_EXIT, 0)
    end = time.time() + 8
    while time.time() < end and app.poll() is None:
        time.sleep(0.1)
    if app.poll() is None:
        app.kill()


def stop_mock(mock):
    if mock and mock.poll() is None:
        mock.terminate()
        try:
            mock.wait(timeout=4)
        except Exception:
            mock.kill()


def launch(d):
    app = subprocess.Popen([os.path.join(d, "noconnect.exe"), "--allow-multi"], cwd=d)
    logp = os.path.join(d, "noconnect.log")
    wait_for(lambda: "first run: start card shown" in read_text(logp), 25)
    card = 0

    def have():
        nonlocal card
        card = window_of_class(app.pid, "MeshCoreFirstRunW")
        return bool(card)

    wait_for(have, 10)
    time.sleep(0.6)
    return app, logp, card


def main():
    # ---- A: card, fields, COM toggle, manual connect, Continue ----
    port = free_port()
    d = prep("manual")
    mock = start_mock(port)
    time.sleep(0.5)
    app = subprocess.Popen([os.path.join(d, "noconnect.exe"), "--allow-multi"], cwd=d)
    logp = os.path.join(d, "noconnect.log")
    ini = os.path.join(d, "noconnect.ini")
    try:
        ok = wait_for(lambda: "first run: start card shown" in read_text(logp), 25)
        card = 0
        for _ in range(60):
            card = window_of_class(app.pid, "MeshCoreFirstRunW")
            if card:
                break
            time.sleep(0.1)
        time.sleep(0.7)
        check("first-run card appears on a clean profile", ok and bool(card))
        if not card:
            return 1
        check("card title names the first run", "Первый запуск" in win_text(card), win_text(card))
        check("card is an unowned top-level window", card_is_unowned(card),
              "owner=%s" % u.GetWindow(card, 4))
        check("host field defaults to 127.0.0.1", win_text(child(card, ID_FR_HOST)) == "127.0.0.1",
              win_text(child(card, ID_FR_HOST)))
        check("port field defaults to 5000", win_text(child(card, ID_FR_PORT)) == "5000",
              win_text(child(card, ID_FR_PORT)))
        check("Find, COM switch, Later, Settings and Connect are present",
              all(child(card, i) for i in (ID_FR_FIND, ID_FR_COMCHK, ID_FR_COM, ID_FR_LATER,
                                           ID_FR_SETTINGS, ID_FR_CONNECT)))
        st0 = win_text(child(card, ID_FR_STATUS))
        check("status line explains the initial state", bool(st0) and len(st0) > 8, st0)
        intro = win_text(child(card, ID_FR_INTRO1)) + " " + win_text(child(card, ID_FR_INTRO2))
        check("intro names Wi-Fi, USB/COM, Find and the hub",
              all(k in intro for k in ("Wi-Fi", "TCP", "USB/COM", "Найти в локальной сети",
                                       "несколько", "хаб")), intro[:120])
        next2 = win_text(child(card, ID_FR_NEXT2))
        next3 = win_text(child(card, ID_FR_NEXT3))
        next6 = win_text(child(card, ID_FR_NEXT6))
        check("what-next bullets cover multi-select, BLE and the mode switch",
              "хаб" in next2 and "Bluetooth LE" in next3 and "Связь" in next3 and
              "один узел / хаб" in next6 and "Связь" in next6,
              (next2 + " | " + next3 + " | " + next6)[:120])
        ident = child(card, ID_FR_IDENT)
        ident_hint = child(card, ID_FR_IDENT_HINT)
        check("RAM key consent checkbox is present and off by default",
              bool(ident) and bool(ident_hint) and
              u.SendMessageW(ident, BM_GETCHECK, 0, 0) == 0,
              "ident=%s chk=%s" % (bool(ident),
                                   u.SendMessageW(ident, BM_GETCHECK, 0, 0) if ident else None))
        ht = win_text(ident_hint)
        check("consent hint explains RAM only and how to enable later",
              all(k in ht for k in ("памяти", "диске", "логе", "ЛС", "Хаб")), ht[:140])
        # edit the port first so the card does not start its automatic LAN sweep
        set_text(child(card, ID_FR_PORT), str(port))
        # COM switch toggles the TCP fields and the COM combo
        u.SendMessageW(child(card, ID_FR_COMCHK), BM_CLICK, 0, 0)
        time.sleep(0.45)
        ok_com = (not u.IsWindowEnabled(child(card, ID_FR_HOST)) and
                  not u.IsWindowEnabled(child(card, ID_FR_PORT)) and
                  not u.IsWindowEnabled(child(card, ID_FR_FIND)) and
                  u.IsWindowEnabled(child(card, ID_FR_COM)))
        u.SendMessageW(child(card, ID_FR_COMCHK), BM_CLICK, 0, 0)
        time.sleep(0.45)
        ok_tcp = (u.IsWindowEnabled(child(card, ID_FR_HOST)) and
                  u.IsWindowEnabled(child(card, ID_FR_PORT)) and
                  u.IsWindowEnabled(child(card, ID_FR_FIND)) and
                  not u.IsWindowEnabled(child(card, ID_FR_COM)))
        check("COM switch swaps the TCP fields for the COM combo", ok_com and ok_tcp,
              "com=%s tcp=%s" % (ok_com, ok_tcp))
        # bad port is refused with a readable status note
        set_text(child(card, ID_FR_PORT), "99999")
        u.PostMessageW(card, WM_COMMAND, ID_FR_FIND, 0)
        time.sleep(0.4)
        bad_txt = win_text(child(card, ID_FR_STATUS))
        check("bad port shows a plain-language note", "Порт" in bad_txt or "65535" in bad_txt,
              bad_txt[:80])
        set_text(child(card, ID_FR_PORT), str(port))
        mark = len(read_text(logp))
        u.PostMessageW(card, WM_COMMAND, ID_FR_FIND, 0)
        ok_scan = wait_for(lambda: ("scan: looking for port %d" % port) in read_text(logp)[mark:], 4)
        ok_none = ok_scan and wait_for(
            lambda: "В локальной сети" in win_text(child(card, ID_FR_STATUS)) and
                    "не найдено" in win_text(child(card, ID_FR_STATUS)), 8)
        check("Find scans the local network and explains an empty result",
              ok_none, win_text(child(card, ID_FR_STATUS))[:80])
        u.SendMessageW(child(card, ID_FR_IDENT), BM_CLICK, 0, 0)
        time.sleep(0.3)
        check("ticking consent logs it and saves hubid=1", wait_for(
            lambda: "first run: RAM key consent on (hubid=1)" in read_text(logp) and
                    "hubid=1" in read_text(ini), 3))
        mark = len(read_text(logp))
        u.PostMessageW(card, WM_COMMAND, ID_FR_CONNECT, 0)
        ok_c = wait_for(lambda: ("first run: connecting 127.0.0.1:%d" % port) in read_text(logp)[mark:], 6)
        check("Connect applies the typed address and port", ok_c)
        ok_node = wait_for(lambda: winfind.main_window(app.pid) and
                           "Mock node" in win_text(child(card, ID_FR_STATUS)) and
                           "Готово" in win_text(child(card, ID_FR_STATUS)), 12)
        st1 = win_text(child(card, ID_FR_STATUS))
        check("card reports the connected node in plain words", ok_node, st1[:90])
        check("primary button becomes Continue (Продолжить)",
              win_text(child(card, ID_FR_CONNECT)) == "Продолжить",
              win_text(child(card, ID_FR_CONNECT)))
        check("ini saved the connection and the hints flag",
              ("port=%d" % port) in read_text(ini) and "host=127.0.0.1" in read_text(ini) and
              "hints=1" in read_text(ini), read_text(ini)[-120:].replace("\r\n", " | "))
        u.PostMessageW(card, WM_COMMAND, ID_FR_CONNECT, 0)
        ok_fin = wait_for(lambda: "first run: finished" in read_text(logp), 6)
        time.sleep(0.5)
        main_h = winfind.main_window(app.pid)
        check("Continue closes the card, shows main and switches to Messages",
              ok_fin and not window_of_class(app.pid, "MeshCoreFirstRunW") and
              main_is_normal(main_h),
              "%s | main iconic=%d vis=%d" % (win_text(main_h), u.IsIconic(main_h or 0),
                                              u.IsWindowVisible(main_h or 0)))
    finally:
        stop_client(app)
        stop_mock(mock)

    # ---- B: Later closes the card and keeps the ini flag ----
    d = prep("later")
    app = subprocess.Popen([os.path.join(d, "noconnect.exe"), "--allow-multi"], cwd=d)
    logp = os.path.join(d, "noconnect.log")
    ini = os.path.join(d, "noconnect.ini")
    try:
        ok = wait_for(lambda: "first run: start card shown" in read_text(logp), 25)
        card = 0
        for _ in range(60):
            card = window_of_class(app.pid, "MeshCoreFirstRunW")
            if card:
                break
            time.sleep(0.1)
        time.sleep(0.4)
        check("second clean profile shows the card again", ok and bool(card))
        if card:
            ident = child(card, ID_FR_IDENT)
            check("fresh profile: RAM key consent is off by default",
                  bool(ident) and u.SendMessageW(ident, BM_GETCHECK, 0, 0) == 0)
            u.PostMessageW(card, WM_COMMAND, ID_FR_LATER, 0)
            ok_gone = wait_for(lambda: not window_of_class(app.pid, "MeshCoreFirstRunW"), 5)
            time.sleep(0.3)
            main_h = winfind.main_window(app.pid)
            check("Later closes the card and leaves the main window",
                  ok_gone and main_is_normal(main_h) and
                  "hints=1" in read_text(ini) and "hubid=1" not in read_text(ini),
                  "main iconic=%d vis=%d ini=%s" % (u.IsIconic(main_h or 0),
                                                    u.IsWindowVisible(main_h or 0),
                                                    read_text(ini)[-90:].replace("\r\n", " | ")))
    finally:
        stop_client(app)

    # ---- B2: the X button (WM_CLOSE) closes only the card, main stays on screen ----
    d = prep("xclose")
    app = subprocess.Popen([os.path.join(d, "noconnect.exe"), "--allow-multi"], cwd=d)
    logp = os.path.join(d, "noconnect.log")
    try:
        ok = wait_for(lambda: "first run: start card shown" in read_text(logp), 25)
        card = 0
        for _ in range(60):
            card = window_of_class(app.pid, "MeshCoreFirstRunW")
            if card:
                break
            time.sleep(0.1)
        time.sleep(0.4)
        if card:
            u.PostMessageW(card, 0x0010, 0, 0)   # WM_CLOSE, as the title-bar X sends
            ok_gone = wait_for(lambda: not window_of_class(app.pid, "MeshCoreFirstRunW"), 5)
            time.sleep(0.5)
            main_h = winfind.main_window(app.pid)
            logt = read_text(logp)
            check("X closes the card and main stays visible, not minimized",
                  ok and ok_gone and main_is_normal(main_h) and
                  "tray: hidden" not in logt,
                  "card=%s gone=%s iconic=%d vis=%d tray_hidden=%d" %
                  (bool(card), ok_gone, u.IsIconic(main_h or 0),
                   u.IsWindowVisible(main_h or 0), "tray: hidden" in logt))
        else:
            check("X closes the card and main stays visible, not minimized", False, "no card")
    finally:
        stop_client(app)

    # ---- C: All settings opens Settings -> Connection ----
    d = prep("settings")
    app = subprocess.Popen([os.path.join(d, "noconnect.exe"), "--allow-multi"], cwd=d)
    logp = os.path.join(d, "noconnect.log")
    ini = os.path.join(d, "noconnect.ini")
    try:
        ok = wait_for(lambda: "first run: start card shown" in read_text(logp), 25)
        card = 0
        for _ in range(60):
            card = window_of_class(app.pid, "MeshCoreFirstRunW")
            if card:
                break
            time.sleep(0.1)
        time.sleep(0.4)
        if card:
            u.PostMessageW(card, WM_COMMAND, ID_FR_SETTINGS, 0)
            ok_st = wait_for(lambda: "settings: window opened (tab 1)" in read_text(logp), 8)
            time.sleep(0.4)
            st = window_of_class(app.pid, "MeshCoreSettingsW")
            check("All settings opens Settings on the Connection page",
                  ok and ok_st and bool(st) and not window_of_class(app.pid, "MeshCoreFirstRunW") and
                  "hints=1" in read_text(ini))
        else:
            check("All settings opens Settings on the Connection page", False, "no card")
    finally:
        stop_client(app)

    # ---- D: localhost:5000 connects by itself (when the port is free) ----
    probe_s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    have5000 = False
    try:
        probe_s.bind(("127.0.0.1", 5000))
        have5000 = True
    except OSError:
        pass
    finally:
        probe_s.close()
    if have5000:
        d = prep("auto")
        mock = start_mock(5000)
        time.sleep(0.5)
        app = subprocess.Popen([os.path.join(d, "noconnect.exe"), "--allow-multi"], cwd=d)
        logp = os.path.join(d, "noconnect.log")
        try:
            ok = wait_for(lambda: "first run: start card shown" in read_text(logp), 25)
            card = 0
            for _ in range(60):
                card = window_of_class(app.pid, "MeshCoreFirstRunW")
                if card:
                    break
                time.sleep(0.1)
            ok2 = bool(card) and wait_for(
                lambda: "Mock node" in win_text(child(card, ID_FR_STATUS)) and
                        "Готово" in win_text(child(card, ID_FR_STATUS)) and
                        win_text(child(card, ID_FR_CONNECT)) == "Продолжить", 15)
            check("localhost:5000 connects in the background, no click needed",
                  ok and ok2,
                  win_text(child(card, ID_FR_STATUS))[:90] if card else "no card")
        finally:
            stop_client(app)
            stop_mock(mock)

    # ---- E: several found nodes are picked at once and joined into the hub ----
    if have5000:
        p1 = free_port()
        p2 = free_port()
        while p2 == p1:
            p2 = free_port()
        d = prep("multi")
        m1 = start_mock(p1, "Multi A")
        m2 = start_mock(p2, "Multi B")
        time.sleep(0.5)
        app = subprocess.Popen([os.path.join(d, "noconnect.exe"), "--allow-multi",
                                "--hub-scan=127.0.0.1:%d,127.0.0.1:%d" % (p1, p2)], cwd=d)
        logp = os.path.join(d, "noconnect.log")
        ini = os.path.join(d, "noconnect.ini")
        try:
            ok = wait_for(lambda: "first run: start card shown" in read_text(logp), 25)
            card = 0
            for _ in range(60):
                card = window_of_class(app.pid, "MeshCoreFirstRunW")
                if card:
                    break
                time.sleep(0.1)
            check("multi-add: card appears", ok and bool(card))
            if card:
                set_text(child(card, ID_FR_PORT), "5099")
                mark = len(read_text(logp))
                u.PostMessageW(card, WM_COMMAND, ID_FR_FIND, 0)
                ok_scan = wait_for(
                    lambda: "first run: scan found 2 node(s)" in read_text(logp)[mark:], 20)
                picker = 0
                for _ in range(60):
                    picker = window_of_class(app.pid, "MeshCorePickManyW")
                    if picker:
                        break
                    time.sleep(0.1)
                cnt = (u.SendMessageW(u.GetDlgItem(picker, ID_PICK_MANY_LIST), 0x018B, 0, 0)
                       if picker else -1)
                check("multi-add: picker lists both found nodes",
                      ok_scan and bool(picker) and cnt == 2,
                      "picker=%s count=%s" % (bool(picker), cnt))
                if picker:
                    u.PostMessageW(picker, WM_COMMAND, ID_PICK_MANY_ALL, 0)
                ok_hub = wait_for(
                    lambda: "first run: connecting through hub with 2 node(s), 127.0.0.1:5000"
                            in read_text(logp)[mark:] and
                            "handshake ok, node name: Multi A" in read_text(logp)[mark:], 25)
                check("multi-add: Add all joins both nodes into the hub", ok_hub,
                      read_text(logp)[mark:][-180:].replace("\r\n", " | "))
                ok_card = wait_for(
                    lambda: "хаб из 2 узлов" in win_text(child(card, ID_FR_STATUS)) and
                            "Multi A" in win_text(child(card, ID_FR_STATUS)), 10)
                check("multi-add: card reports the connected hub", ok_card,
                      win_text(child(card, ID_FR_STATUS))[:100])
                ini_txt = read_text(ini)
                check("multi-add: ini keeps both hub nodes and loopback host",
                      "host=127.0.0.1" in ini_txt and "port=5000" in ini_txt and
                      ("hubnodes=Multi A@127.0.0.1:%d,Multi B@127.0.0.1:%d" % (p1, p2))
                      in ini_txt, ini_txt.replace("\r\n", " | ")[-180:])
        finally:
            stop_client(app)
            stop_mock(m1)
            stop_mock(m2)

    passed = sum(1 for r in results if r)
    print("\nchecks=%d passed=%d" % (len(results), passed))
    return 0 if results and passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
