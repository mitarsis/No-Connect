# -*- coding: utf-8 -*-
"""Settings -> Connection: the known-node list follows the mode and switches correctly.

    python dev/harness/mode_switch_probe.py

Phase 1 (live-like): an embedded hub with hubnodes= and saved hub profiles
("Хаб" on 127.0.0.1).
  - hub mode: the list shows the hub's own nodes with * on the live primary;
    Switch makes the other node the primary: the hub restarts on its own port,
    the link follows, the Node tab / status bar / status line update;
  - direct mode: the list shows the same nodes as direct targets and Switch
    keeps the radio on "Обычный узел" (the radio never flips);
  - the Hub radio restores the hub on its remembered port.
Phase 2 (COM): hubnodes= with COM99 (does not exist: no hardware touched): the
  list offers it as COM; Switch tries it directly, the radio stays Direct, the
  12 s rollback restores the working TCP node.
Screenshots: dev/shots/mode-*.png. Offline mocks only.
"""
import ctypes
import ctypes.wintypes as w
import os
import shutil
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
EXE = os.environ.get("MC_EXE", os.path.join(REPO, "noconnect.exe"))
RUN = os.path.join(HERE, "run-mode-switch")

u = ctypes.windll.user32
WM_COMMAND = 0x0111
ID_SET_OPEN = 1003
ID_SET_CLOSE = 1016
ID_SET_TAB = 1017
ID_SET_HOST = 1010
ID_SET_PORT = 1011
ID_SET_NAME = 1020
ID_SET_NODEINFO = 1027
ID_SET_MODE_DIRECT = 1156
ID_SET_MODE_HUB = 1157
ID_SET_MODE_HINT = 1158
ID_SET_KNOWN_LIST = 1159
ID_SET_KNOWN_GO = 1160
ID_NODE_CURRENT = 9111
ID_TRAY_EXIT = 934
LB_GETCOUNT = 0x018B
LB_GETTEXT = 0x0189
LB_SETCURSEL = 0x0186

results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print("  %-58s %-5s %s" % (name, "ok" if ok else "FAIL", detail))
    return bool(ok)


def free_port(host="127.0.0.1"):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind((host, 0))
    p = s.getsockname()[1]
    s.close()
    return p


def port_open(host, port, timeout=0.35):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect((host, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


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


def find_window(cls, pid=None):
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


def radio_state(st, cid):
    return u.SendMessageW(u.GetDlgItem(st, cid), 0x00F0, 0, 0)     # BM_GETCHECK


def click_tab(st, idx):
    tab = u.GetDlgItem(st, ID_SET_TAB)
    x, y = idx * 80 + 40, 15
    lp = (y << 16) | x
    u.PostMessageW(tab, 0x0201, 1, lp)
    u.PostMessageW(tab, 0x0202, 0, lp)


def known_rows(st):
    lb = u.GetDlgItem(st, ID_SET_KNOWN_LIST)
    n = u.SendMessageW(lb, LB_GETCOUNT, 0, 0) if lb else -1
    out = []
    for i in range(max(0, n)):
        buf = ctypes.create_unicode_buffer(320)
        u.SendMessageW(lb, LB_GETTEXT, i, buf)
        out.append(buf.value)
    return out


def shot(st, name):
    try:
        subprocess.run([sys.executable, os.path.join(REPO, "dev", "shot_window.py"),
                        "MeshCoreSettingsW", name, str(int(st))],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
        print("  shot dev/shots/%s.png" % name)
    except Exception as e:
        print("  shot %s failed: %s" % (name, e))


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
    return subprocess.Popen([sys.executable, "-u", os.path.join(HERE, "mock_companion.py"),
                             "--host", host, "--port", str(port), "--node-name", name,
                             "--chans", "1", "--quiet-chan"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def stop_proc(p):
    if p is None:
        return
    if p.poll() is None:
        p.terminate()
    try:
        p.wait(timeout=5)
    except Exception:
        p.kill()


def open_settings(pid):
    main = find_window("MeshCoreMainW", pid)
    if not main:
        return 0
    u.PostMessageW(main, WM_COMMAND, ID_SET_OPEN, 0)
    end = time.time() + 10
    st = 0
    while time.time() < end and not st:
        st = find_window("MeshCoreSettingsW", pid)
        if not st:
            time.sleep(0.2)
    return st


def close_main(app):
    h = find_window("MeshCoreMainW", app.pid)
    if h:
        u.PostMessageW(h, WM_COMMAND, ID_TRAY_EXIT, 0)
    try:
        app.wait(timeout=8)
    except Exception:
        app.kill()


def phase_live_like():
    print("phase 1: hub mode switches the primary; direct mode switches nodes; radio never flips")
    shutil.rmtree(RUN, ignore_errors=True)
    os.makedirs(RUN)
    shutil.copy2(EXE, os.path.join(RUN, "noconnect.exe"))
    hub = free_port()
    hub2 = free_port()
    p1, p2, pa, pb = free_port("127.0.0.2"), free_port("127.0.0.3"), free_port("127.0.0.4"), free_port("127.0.0.5")
    while len({hub, hub2, p1, p2, pa, pb}) < 6:
        hub, hub2 = free_port(), free_port()
        p1, p2 = free_port("127.0.0.2"), free_port("127.0.0.3")
        pa, pb = free_port("127.0.0.4"), free_port("127.0.0.5")
    mocks = [start_mock("127.0.0.4", pa, "HubA"), start_mock("127.0.0.5", pb, "HubB"),
             start_mock("127.0.0.2", p1, "Alpha"), start_mock("127.0.0.3", p2, "Beta")]
    time.sleep(0.8)

    def refresh_hub_mocks():
        for k in (0, 1):
            stop_proc(mocks[k])
        time.sleep(0.4)
        mocks[0] = start_mock("127.0.0.4", pa, "HubA")
        mocks[1] = start_mock("127.0.0.5", pb, "HubB")
        time.sleep(0.8)

    ini = os.path.join(RUN, "noconnect.ini")
    with open(ini, "w", newline="\r\n", encoding="utf-8") as f:
        f.write("host=127.0.0.1\nport=%d\n"
                "saved=\u0425\u0430\u0431|127.0.0.1|%d\n"
                "saved=\u0425\u0430\u0431|127.0.0.1|%d\n"
                "hubnodes=HubA@127.0.0.4:%d,HubB@127.0.0.5:%d\n"
                "sound=0\nlang=ru\nhints=1\n" % (hub, hub, hub2, pa, pb))
    log = os.path.join(RUN, "noconnect.log")
    hublog = os.path.join(RUN, "hub.log")
    app = subprocess.Popen([os.path.join(RUN, "noconnect.exe"), "--allow-multi"], cwd=RUN)
    try:
        check("hub starts with the two hub nodes", wait_for(
            lambda: "hub: 2 node(s): 0=HubA, 1=HubB" in read_text(log), 20))
        check("client answers through the hub", wait_for(
            lambda: "handshake ok, node name: HubA" in read_text(log), 20))
        mainw = find_window("MeshCoreMainW", app.pid)
        st = open_settings(app.pid)
        check("settings window opens", bool(st))
        if not st:
            return
        mark = len(read_text(log))
        click_tab(st, 1)
        check("Connection tab opens", wait_for(
            lambda: "settings: tab 1" in read_text(log)[mark:], 4))

        # 1. hub mode: radio Hub; the list is the hub's node list, * on the live primary
        check("hub mode: radio Hub selected", wait_for(
            lambda: radio_state(st, ID_SET_MODE_HUB) == 1 and
                    radio_state(st, ID_SET_MODE_DIRECT) == 0, 4),
            (radio_state(st, ID_SET_MODE_DIRECT), radio_state(st, ID_SET_MODE_HUB)))
        rows = known_rows(st)
        check("hub mode: list = HubA (primary *) and HubB", len(rows) == 2 and
              rows[0].startswith("*") and "HubA" in rows[0] and "127.0.0.4:%d" % pa in rows[0] and
              rows[1].startswith("-") and "HubB" in rows[1] and "127.0.0.5:%d" % pb in rows[1], rows)
        check("hub mode: saved loopback profiles are not listed",
              not any("\u0425\u0430\u0431" in r for r in rows), rows)
        shot(st, "mode-hub-list")

        # 2. Switch in hub mode -> HubB becomes the primary: hub restarts, link follows,
        #    Node tab / status bar / list / ini all move to HubB
        refresh_hub_mocks()
        lb = u.GetDlgItem(st, ID_SET_KNOWN_LIST)
        ib = [i for i, r in enumerate(known_rows(st)) if "HubB" in r][0]
        u.SendMessageW(lb, LB_SETCURSEL, ib, 0)
        mark = len(read_text(log))
        u.PostMessageW(st, WM_COMMAND, ID_SET_KNOWN_GO, 0)
        check("hub Switch makes HubB the primary", wait_for(
            lambda: "settings: quick switch: hub node 1 'HubB' is now primary" in read_text(log)[mark:] and
                    "hub: node 1 is now primary" in read_text(log)[mark:] and
                    "handshake ok, node name: HubB" in read_text(log)[mark:], 30))
        check("hub restarts on the same port", wait_for(
            lambda: "hub: listening on 127.0.0.1:%d, 2 node(s)" % hub in read_text(hublog)[len(read_text(hublog)) - 400:] or
                    "hub: listening on 127.0.0.1:%d, 2 node(s)" % hub in read_text(hublog), 5) and
              port_open("127.0.0.1", hub), "hub=%d" % hub)
        check("radio stays Hub after the primary switch", wait_for(
            lambda: radio_state(st, ID_SET_MODE_HUB) == 1 and
                    radio_state(st, ID_SET_MODE_DIRECT) == 0, 5),
            (radio_state(st, ID_SET_MODE_DIRECT), radio_state(st, ID_SET_MODE_HUB)))
        check("hub restarts with HubB as primary and the link names it", wait_for(
            lambda: "hub: primary is 'HubB'" in read_text(log)[mark:] and
                    "link: status '\u0425\u0430\u0431 \u00b7 2 \u0443\u0437\u043b\u0430 \u00b7 \u043d\u0430 \u0441\u0432\u044f\u0437\u0438 2 \u00b7 \u0433\u043b\u0430\u0432\u043d\u044b\u0439 HubB'"
                    in read_text(log)[mark:], 15))
        check("Node tab shows HubB after the primary switch", wait_for(
            lambda: text_of(u.GetDlgItem(st, ID_SET_NAME)) == "HubB" and
                    "HubB" in text_of(u.GetDlgItem(st, ID_SET_NODEINFO)), 8),
            (text_of(u.GetDlgItem(st, ID_SET_NAME)), text_of(u.GetDlgItem(st, ID_SET_NODEINFO))))
        rows = known_rows(st)
        check("list now marks HubB * first, HubA second", len(rows) == 2 and
              rows[0].startswith("*") and "HubB" in rows[0] and
              rows[1].startswith("-") and "HubA" in rows[1], rows)
        txt = read_text(ini).replace("\r\n", "\n")
        check("ini: hubnodes reordered, hub port unchanged",
              "hubnodes=HubB@127.0.0.5:%d,HubA@127.0.0.4:%d" % (pb, pa) in txt and
              "host=127.0.0.1\nport=%d\n" % hub in txt,
              [l for l in txt.splitlines() if l.startswith(("host", "port", "hubnodes"))])
        check("Node menu stays on the hub line",
              "Hub" in menu_item_text(mainw, ID_NODE_CURRENT) or
              "\u0425\u0430\u0431" in menu_item_text(mainw, ID_NODE_CURRENT),
              menu_item_text(mainw, ID_NODE_CURRENT))
        shot(st, "mode-hub-primary")

        # 3. Switch back to HubA from the hub list
        refresh_hub_mocks()
        ib = [i for i, r in enumerate(known_rows(st)) if "HubA" in r][0]
        u.SendMessageW(lb, LB_SETCURSEL, ib, 0)
        mark = len(read_text(log))
        u.PostMessageW(st, WM_COMMAND, ID_SET_KNOWN_GO, 0)
        check("hub Switch brings HubA back as primary", wait_for(
            lambda: "hub: node 1 is now primary" in read_text(log)[mark:] and
                    "handshake ok, node name: HubA" in read_text(log)[mark:] and
                    "link: status '\u0425\u0430\u0431 \u00b7 2 \u0443\u0437\u043b\u0430 \u00b7 \u043d\u0430 \u0441\u0432\u044f\u0437\u0438 2 \u00b7 \u0433\u043b\u0430\u0432\u043d\u044b\u0439 HubA'"
                    in read_text(log)[mark:], 30))
        check("radio still Hub, Node tab back to HubA", wait_for(
            lambda: radio_state(st, ID_SET_MODE_HUB) == 1 and
                    text_of(u.GetDlgItem(st, ID_SET_NAME)) == "HubA", 8),
            (radio_state(st, ID_SET_MODE_HUB), text_of(u.GetDlgItem(st, ID_SET_NAME))))
        rows = known_rows(st)
        check("list marks HubA * again", rows[0].startswith("*") and "HubA" in rows[0], rows)

        # 4. Direct radio: the form is empty, the list offers the same nodes as direct targets
        mark = len(read_text(log))
        u.PostMessageW(st, WM_COMMAND, ID_SET_MODE_DIRECT, 0)
        check("direct radio switches the mode", wait_for(
            lambda: "hub: hub mode off, no direct address remembered" in read_text(log)[mark:] and
                    radio_state(st, ID_SET_MODE_DIRECT) == 1 and
                    radio_state(st, ID_SET_MODE_HUB) == 0, 8),
            (radio_state(st, ID_SET_MODE_DIRECT), radio_state(st, ID_SET_MODE_HUB),
             text_of(u.GetDlgItem(st, ID_SET_MODE_HINT))))
        check("direct mode: hint names the ordinary mode",
              "\u043e\u0431\u044b\u0447\u043d\u044b\u0439 \u0443\u0437\u0435\u043b" in
              text_of(u.GetDlgItem(st, ID_SET_MODE_HINT)),
              text_of(u.GetDlgItem(st, ID_SET_MODE_HINT)))
        rows = known_rows(st)
        check("direct mode: list shows the hub's nodes HubA/HubB",
              len(rows) == 2 and any("HubA" in r and "127.0.0.4:%d" % pa in r for r in rows) and
              any("HubB" in r and "127.0.0.5:%d" % pb in r for r in rows), rows)
        check("direct mode: no loopback hub profiles in the list",
              not any("\u0425\u0430\u0431" in r for r in rows), rows)
        check("direct mode: host field is empty, hub port closed",
              text_of(u.GetDlgItem(st, ID_SET_HOST)) == "" and
              wait_for(lambda: not port_open("127.0.0.1", hub), 4),
              text_of(u.GetDlgItem(st, ID_SET_HOST)))
        shot(st, "mode-direct-list")

        # 5. Switch to HubB with the list button: link goes direct, radio stays Direct
        refresh_hub_mocks()
        ib = [i for i, r in enumerate(known_rows(st)) if "HubB" in r][0]
        u.SendMessageW(lb, LB_SETCURSEL, ib, 0)
        mark = len(read_text(log))
        u.PostMessageW(st, WM_COMMAND, ID_SET_KNOWN_GO, 0)
        check("direct Switch picks HubB as a direct target", wait_for(
            lambda: "settings: quick switch to hub node 'HubB'" in read_text(log)[mark:] and
                    "nodes: switching to 'HubB' (127.0.0.5:%d) directly" % pb in read_text(log)[mark:] and
                    "handshake ok, node name: HubB" in read_text(log)[mark:], 20))
        check("radio stays on Direct after switching to HubB", wait_for(
            lambda: radio_state(st, ID_SET_MODE_DIRECT) == 1 and
                    radio_state(st, ID_SET_MODE_HUB) == 0, 4),
            (radio_state(st, ID_SET_MODE_DIRECT), radio_state(st, ID_SET_MODE_HUB)))
        check("no hub started by the direct switch",
              "starting the embedded hub" not in read_text(log)[mark:] and
              "via hub" not in read_text(log)[mark:])
        rows = known_rows(st)
        check("list marks HubB * as the direct current node",
              any(r.startswith("*") and "HubB" in r for r in rows) and
              not any("\u0425\u0430\u0431" in r for r in rows), rows)
        txt = read_text(ini)
        check("ini: direct host/port and huboff=1",
              "host=127.0.0.5\nport=%d\n" % pb in txt.replace("\r\n", "\n") and "huboff=1" in txt)
        check("Node tab and nodeinfo follow HubB", wait_for(
            lambda: text_of(u.GetDlgItem(st, ID_SET_NAME)) == "HubB" and
                    "HubB" in text_of(u.GetDlgItem(st, ID_SET_NODEINFO)), 8),
            (text_of(u.GetDlgItem(st, ID_SET_NAME)), text_of(u.GetDlgItem(st, ID_SET_NODEINFO))))
        check("Node menu current line says HubB (direct)", wait_for(
            lambda: "HubB" in menu_item_text(mainw, ID_NODE_CURRENT), 6),
            menu_item_text(mainw, ID_NODE_CURRENT))
        shot(st, "mode-direct-hubb")

        # 6. Switch to HubA direct: radio still Direct, fields and list follow
        ib = [i for i, r in enumerate(known_rows(st)) if "HubA" in r][0]
        u.SendMessageW(lb, LB_SETCURSEL, ib, 0)
        mark = len(read_text(log))
        u.PostMessageW(st, WM_COMMAND, ID_SET_KNOWN_GO, 0)
        check("direct Switch picks HubA and connects directly", wait_for(
            lambda: "nodes: switching to 'HubA' (127.0.0.4:%d) directly" % pa in read_text(log)[mark:] and
                    "handshake ok, node name: HubA" in read_text(log)[mark:], 20))
        check("radio still Direct after HubA", wait_for(
            lambda: radio_state(st, ID_SET_MODE_DIRECT) == 1 and
                    radio_state(st, ID_SET_MODE_HUB) == 0 and
                    text_of(u.GetDlgItem(st, ID_SET_HOST)) == "127.0.0.4", 5),
            (radio_state(st, ID_SET_MODE_DIRECT), radio_state(st, ID_SET_MODE_HUB),
             text_of(u.GetDlgItem(st, ID_SET_HOST))))
        rows = known_rows(st)
        check("list follows: HubA * current, no hub rows",
              any(r.startswith("*") and "HubA" in r for r in rows) and
              not any("\u0425\u0430\u0431" in r for r in rows), rows)

        # 7. only the radio returns to the hub: hub starts on its remembered port (not the
        #    direct node's port), radio Hub, list = hub nodes again
        refresh_hub_mocks()
        mark = len(read_text(log))
        u.PostMessageW(st, WM_COMMAND, ID_SET_MODE_HUB, 0)
        check("Hub radio returns to the embedded hub on its port", wait_for(
            lambda: "starting the embedded hub" in read_text(log)[mark:] and
                    "hub: connecting through the loopback hub on port %d" % hub in read_text(log)[mark:] and
                    radio_state(st, ID_SET_MODE_HUB) == 1 and
                    radio_state(st, ID_SET_MODE_DIRECT) == 0, 15),
            (radio_state(st, ID_SET_MODE_DIRECT), radio_state(st, ID_SET_MODE_HUB)))
        check("hub link answers again", wait_for(
            lambda: "handshake ok, node name: HubA" in read_text(log)[mark:], 20))
        rows = known_rows(st)
        check("hub mode list is the hub nodes again, HubA *", len(rows) == 2 and
              rows[0].startswith("*") and "HubA" in rows[0] and
              not any("\u0425\u0430\u0431" in r for r in rows), rows)
        txt = read_text(ini).replace("\r\n", "\n")
        check("ini: hub port restored, huboff cleared",
              "host=127.0.0.1\nport=%d\n" % hub in txt and "huboff=1" not in txt)
        shot(st, "mode-hub-back")

        check("client still alive", app.poll() is None)
        u.PostMessageW(st, WM_COMMAND, ID_SET_CLOSE, 0)
    finally:
        close_main(app)
        for m in mocks:
            stop_proc(m)


def phase_com():
    """hubnodes= with a COM node: the direct list offers it as COM, switching tries the
    serial port directly (COM99 does not exist on purpose: no hardware is touched), the
    radio stays Direct and the 12 s rollback restores the working node."""
    print("phase 2 COM: listed as COM, direct switch attempt, radio stays Direct, rollback")
    run = os.path.join(HERE, "run-mode-switch-com")
    shutil.rmtree(run, ignore_errors=True)
    os.makedirs(run)
    shutil.copy2(EXE, os.path.join(run, "noconnect.exe"))
    pa, hub = free_port("127.0.0.4"), free_port()
    while pa == hub:
        hub = free_port()
    ma = start_mock("127.0.0.4", pa, "HubA")
    time.sleep(0.8)
    ini = os.path.join(run, "noconnect.ini")
    with open(ini, "w", newline="\r\n", encoding="utf-8") as f:
        f.write("host=127.0.0.4\nport=%d\nhuboff=1\n"
                "saved=\u0425\u0430\u0431|127.0.0.1|%d\n"
                "hubnodes=HubA@127.0.0.4:%d,Node_A@COM99\n"
                "sound=0\nlang=ru\nhints=1\n" % (pa, hub, pa))
    log = os.path.join(run, "noconnect.log")
    app = subprocess.Popen([os.path.join(run, "noconnect.exe"), "--allow-multi"], cwd=run)
    try:
        check("COM: direct node HubA answers", wait_for(
            lambda: "handshake ok, node name: HubA" in read_text(log), 20))
        st = open_settings(app.pid)
        check("COM: settings opens", bool(st))
        if not st:
            return
        mark = len(read_text(log))
        click_tab(st, 1)
        check("COM: Connection tab opens", wait_for(
            lambda: "settings: tab 1" in read_text(log)[mark:], 4))
        check("COM: direct radio is on", wait_for(
            lambda: radio_state(st, ID_SET_MODE_DIRECT) == 1 and
                    radio_state(st, ID_SET_MODE_HUB) == 0, 4))
        rows = known_rows(st)
        check("COM: list shows HubA and Node_A as COM COM99",
              len(rows) == 2 and any("HubA" in r and "127.0.0.4:%d" % pa in r for r in rows) and
              any("Node_A" in r and "COM COM99" in r for r in rows), rows)
        check("COM: no loopback hub row in direct mode",
              not any("\u0425\u0430\u0431" in r for r in rows), rows)
        shot(st, "mode-com-row")
        lb = u.GetDlgItem(st, ID_SET_KNOWN_LIST)
        ic = [i for i, r in enumerate(known_rows(st)) if "Node_A" in r][0]
        u.SendMessageW(lb, LB_SETCURSEL, ic, 0)
        mark = len(read_text(log))
        u.PostMessageW(st, WM_COMMAND, ID_SET_KNOWN_GO, 0)
        check("COM: Switch tries Node_A on COM99 directly", wait_for(
            lambda: "settings: quick switch to hub node 'Node_A' (COM COM99)" in read_text(log)[mark:] and
                    "nodes: switching to 'Node_A' (COM COM99) directly" in read_text(log)[mark:] and
                    "serial: cannot open COM99" in read_text(log)[mark:], 8))
        check("COM: radio stays Direct after the COM attempt", wait_for(
            lambda: radio_state(st, ID_SET_MODE_DIRECT) == 1 and
                    radio_state(st, ID_SET_MODE_HUB) == 0, 4),
            (radio_state(st, ID_SET_MODE_DIRECT), radio_state(st, ID_SET_MODE_HUB)))
        txt = read_text(ini)
        check("COM: ini keeps usecom=1 com=COM99 huboff=1",
              "usecom=1" in txt.replace("\r\n", "\n") and "com=COM99" in txt and "huboff=1" in txt)
        check("COM: 12 s rollback returns to HubA", wait_for(
            lambda: "nodes: no answer from COM COM99, back on '127.0.0.4'" in read_text(log)[mark:] and
                    text_of(u.GetDlgItem(st, ID_SET_HOST)) == "127.0.0.4" and
                    radio_state(st, ID_SET_MODE_DIRECT) == 1, 20),
            (text_of(u.GetDlgItem(st, ID_SET_HOST)),
             radio_state(st, ID_SET_MODE_DIRECT), radio_state(st, ID_SET_MODE_HUB)))
        txt = read_text(ini)
        check("COM: ini back on direct TCP HubA",
              "usecom=0" in txt.replace("\r\n", "\n") and "host=127.0.0.4\nport=%d\n" % pa in txt.replace("\r\n", "\n"))
        u.PostMessageW(st, WM_COMMAND, ID_SET_CLOSE, 0)
    finally:
        close_main(app)
        stop_proc(ma)


def main():
    if not os.path.exists(EXE):
        print("no noconnect.exe - build it first")
        return 2
    phase_live_like()
    phase_com()
    passed = sum(1 for r in results if r)
    print("\nchecks=%d passed=%d" % (len(results), passed))
    return 0 if results and passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
