# -*- coding: utf-8 -*-
"""Hub layer options on the Settings Hub page (localhost mocks only).

Runs noconnect.exe with two mock companions and checks that the Hub page shows
every hub option (hubid/huback/hubsend/hubchan/hubchanvia), that the checkboxes
follow the ini, that dependencies work (ACK/DM send need the master option "act
as the main node"; turning it off clears and disables them, turning it on enables
them again), that changes are logged, written to the ini
and applied to the running hub, and that the transmitter combo saves
hubchanvia=<node>.

    python dev/harness/hub_settings_probe.py
"""
import ctypes
import ctypes.wintypes as w
import os
import shutil
import socket
import subprocess
import sys
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
EXE = os.environ.get("MC_EXE", os.path.join(REPO, "noconnect.exe"))
MOCK = os.path.join(HERE, "mock_companion.py")
RUN = os.path.join(HERE, "run-hubset")
u = ctypes.windll.user32
u.FindWindowW.restype = w.HWND
u.SendMessageW.restype = ctypes.c_ssize_t
u.SendMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]

ID_SET_OPEN = 1003
ID_SET_TAB = 1017
ID_TRAY_EXIT = 934
ID_SET_HUB_ID = 1174
ID_SET_HUB_ACK = 1175
ID_SET_HUB_SEND = 1176
ID_SET_HUB_CHAN = 1177
ID_SET_HUB_CHANVIA = 1178
BM_CLICK = 0x00F5
CB_GETCOUNT = 0x0146
CB_GETCURSEL = 0x0147
CB_GETLBTEXT = 0x0148
CB_SETCURSEL = 0x014E
WM_COMMAND = 0x0111
CBN_SELCHANGE = 1


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def read_text(p):
    try:
        return open(p, "rb").read().decode("utf-8", "replace")
    except OSError:
        return ""


def wait_for(pred, t):
    end = time.time() + t
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.12)
    return False


def find_window(cls, pid):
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
    return found[0] if found else 0


def checked(h):
    return u.SendMessageW(h, 0x00F0, 0, 0) == 1     # BM_GETCHECK


def enabled(h):
    return bool(u.IsWindowEnabled(h))


def text_of(h):
    b = ctypes.create_unicode_buffer(200)
    u.GetWindowTextW(h, b, 200)
    return b.value


def cb_text(cb, i):
    buf = ctypes.create_unicode_buffer(160)
    u.SendMessageW(cb, CB_GETLBTEXT, i, ctypes.addressof(buf))
    return buf.value


def main():
    shutil.rmtree(RUN, ignore_errors=True)
    os.makedirs(RUN)
    shutil.copy2(EXE, os.path.join(RUN, "noconnect.exe"))
    hub, pa, pb = free_port(), free_port(), free_port()
    while len({hub, pa, pb}) < 3:
        hub, pa, pb = free_port(), free_port(), free_port()
    mocks = []
    for port, nm in ((pa, "NodeA"), (pb, "NodeB")):
        mocks.append(subprocess.Popen(
            [sys.executable, "-u", MOCK, "--port", str(port), "--node-name", nm,
             "--quiet-chan"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    time.sleep(0.8)
    ini_p = os.path.join(RUN, "noconnect.ini")
    ini = ("host=127.0.0.1\nport=%d\nhubnodes=NodeA@127.0.0.1:%d,NodeB@127.0.0.1:%d\n"
           "sound=0\nlang=ru\npane=0\nhubid=1\nhuback=1\nhubsend=1\nhubchan=1\n"
           % (hub, pa, pb))
    with open(ini_p, "w", newline="\r\n") as f:
        f.write(ini)
    clog = os.path.join(RUN, "noconnect.log")
    client = subprocess.Popen([os.path.join(RUN, "noconnect.exe"), "--allow-multi"], cwd=RUN)
    results = []

    def check(name, ok, detail=""):
        results.append(bool(ok))
        print("  %-58s %-5s %s" % (name, "ok" if ok else "FAIL", detail))
        return bool(ok)

    ok = True
    try:
        ok &= wait_for(lambda: "init: main window created" in read_text(clog), 20)
        ok &= wait_for(lambda: "hub: 2 node(s)" in read_text(clog), 25)
        time.sleep(1.5)
        main_w = find_window("MeshCoreMainW", client.pid)
        ok &= check("client main window", bool(main_w))
        u.PostMessageW(main_w, WM_COMMAND, ID_SET_OPEN, 0)
        st = 0
        for _ in range(80):
            st = find_window("MeshCoreSettingsW", client.pid)
            if st:
                break
            time.sleep(0.15)
        ok &= check("settings window opens", bool(st))
        tab = u.GetDlgItem(st, ID_SET_TAB)
        lp = (15 << 16) | (3 * 80 + 40)
        u.PostMessageW(tab, 0x0201, 1, lp)
        u.PostMessageW(tab, 0x0202, 0, lp)
        ok &= wait_for(lambda: "settings: tab 3" in read_text(clog), 3)
        time.sleep(0.4)
        cb_id = u.GetDlgItem(st, ID_SET_HUB_ID)
        cb_ack = u.GetDlgItem(st, ID_SET_HUB_ACK)
        cb_send = u.GetDlgItem(st, ID_SET_HUB_SEND)
        cb_chan = u.GetDlgItem(st, ID_SET_HUB_CHAN)
        cb_via = u.GetDlgItem(st, ID_SET_HUB_CHANVIA)
        ok &= check("all hub option controls exist",
                    all((cb_id, cb_ack, cb_send, cb_chan, cb_via)))
        ok &= check("master checkbox says it acts as the main node",
                    "Действовать от имени главной ноды" in text_of(cb_id), text_of(cb_id))
        ok &= check("checkboxes follow ini (all four checked)",
                    all(checked(c) for c in (cb_id, cb_ack, cb_send, cb_chan)))
        ok &= check("dependent options are live while the master is on",
                    enabled(cb_ack) and enabled(cb_send) and enabled(cb_chan))
        n = u.SendMessageW(cb_via, CB_GETCOUNT, 0, 0)
        items = [cb_text(cb_via, i) for i in range(n)]
        ok &= check("transmitter combo has auto + both hub nodes",
                    n >= 3 and (items[0].startswith("Auto") or items[0].startswith("\u0410\u0432\u0442\u043e")) and
                    "NodeA" in items and "NodeB" in items, repr(items))
        ok &= check("combo starts on auto", u.SendMessageW(cb_via, CB_GETCURSEL, 0, 0) == 0)

        # ACK off: saved, logged, applied; identity/send/chan stay
        mark = len(read_text(clog))
        u.SendMessageW(cb_ack, BM_CLICK, 0, 0)
        ok &= wait_for(lambda: "settings: hub layers hubid=1 huback=0 hubsend=1 hubchan=1"
                       in read_text(clog)[mark:], 6)
        time.sleep(0.5)
        it = read_text(ini_p)
        ok &= check("ACK off: logged and written to the ini",
                    "huback=1" not in it and "hubsend=1" in it and "hubchan=1" in it)

        # identity off clears dependent ACK/DM send, channel stays
        mark = len(read_text(clog))
        u.SendMessageW(cb_id, BM_CLICK, 0, 0)
        ok &= wait_for(lambda: "settings: hub layers hubid=0 huback=0 hubsend=0 hubchan=1"
                       in read_text(clog)[mark:], 6)
        time.sleep(0.3)
        ok &= check("identity off clears ACK and DM send, keeps channel",
                    not checked(cb_id) and not checked(cb_ack) and not checked(cb_send)
                    and checked(cb_chan))
        ok &= check("identity off greys out ACK and DM send, channel stays live",
                    not enabled(cb_ack) and not enabled(cb_send) and enabled(cb_chan))
        it = read_text(ini_p)
        ok &= check("ini drops hubid/huback/hubsend keeps hubchan=1",
                    "hubid=1" not in it and "hubsend=1" not in it and "hubchan=1" in it)

        # master on enables the dependent options again; DM send can then be ticked
        mark = len(read_text(clog))
        u.SendMessageW(cb_id, BM_CLICK, 0, 0)
        ok &= wait_for(lambda: "settings: hub layers hubid=1 huback=0 hubsend=0 hubchan=1"
                       in read_text(clog)[mark:], 6)
        time.sleep(0.3)
        ok &= check("master on enables dependent options again",
                    checked(cb_id) and enabled(cb_ack) and enabled(cb_send) and
                    not checked(cb_ack) and not checked(cb_send))
        mark = len(read_text(clog))
        u.SendMessageW(cb_send, BM_CLICK, 0, 0)
        ok &= wait_for(lambda: "settings: hub layers hubid=1 huback=0 hubsend=1 hubchan=1"
                       in read_text(clog)[mark:], 6)
        time.sleep(0.3)
        ok &= check("DM send ticked after master is on",
                    checked(cb_id) and checked(cb_send) and not checked(cb_ack))

        # transmitter combo -> NodeB
        idx_b = items.index("NodeB") if "NodeB" in items else -1
        mark = len(read_text(clog))
        u.SendMessageW(cb_via, CB_SETCURSEL, idx_b, 0)
        u.SendMessageW(st, WM_COMMAND, (CBN_SELCHANGE << 16) | ID_SET_HUB_CHANVIA, cb_via)
        ok &= wait_for(lambda: "settings: hubchanvia='NodeB'" in read_text(clog)[mark:], 6)
        time.sleep(0.5)
        ok &= check("chanvia choice logged and saved", "hubchanvia=NodeB" in read_text(ini_p))
        ok &= check("hub restart applied the options",
                    "settings: applying hubchanvia (hub restart)" in read_text(clog))
    finally:
        h = find_window("MeshCoreMainW", client.pid)
        if h:
            u.PostMessageW(h, WM_COMMAND, ID_TRAY_EXIT, 0)
        try:
            client.wait(8)
        except Exception:
            client.kill()
        for m in mocks:
            try:
                m.terminate()
                m.wait(3)
            except Exception:
                pass
    ok = ok and all(results)
    print("checks=%d passed=%d" % (len(results), sum(1 for r in results if r)))
    print("ok=%d" % (1 if ok else 0))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
