# -*- coding: utf-8 -*-
"""One radio behind two hub addresses: recognised by the SELF_INFO public key and warned
about, never refused.

    python dev/harness/hub_dup_probe.py

Phase 1: three mocks, two of them report the same 32-byte node key (one node reached over
two interfaces under different hub labels) and the third a different key. The hub keeps
all three links ("3 узла, на связи 3"); the hub node list marks both duplicate rows
("тот же узел, что и «...»"), the known-node list marks them ("тот же узел"), the Hub
block's hint line carries the warning and the log says it once. Editing the duplicate
row (rename SameB -> SameB2) is still allowed: the hub restarts and the warning comes
back once the nodes answer again.
Phase 2: two mocks without a key (SELF_INFO key bytes all zero) must not be flagged.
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
RUN = os.path.join(HERE, "run-hub-dup")

HUB_PORT = 5298
P_A, P_B, P_C = 5291, 5292, 5293
P_D, P_E = 5294, 5295
KEY1 = "11" * 32
KEY2 = "22" * 32

u = ctypes.windll.user32
u.GetClassNameW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
u.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
u.GetDlgItem.argtypes = [w.HWND, ctypes.c_int]
u.GetDlgItem.restype = w.HWND
u.PostMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
u.PostMessageW.restype = w.BOOL
u.SendMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
u.SendMessageW.restype = ctypes.c_void_p

WM_COMMAND = 0x0111
WM_GETTEXT = 0x000D
WM_GETTEXTLENGTH = 0x000E
WM_SETTEXT = 0x000C
LB_GETCOUNT = 0x018B
LB_SETCURSEL = 0x0186
LB_GETTEXT = 0x0189
LB_GETTEXTLEN = 0x018A
LBN_SELCHANGE = 1

ID_TRAY_EXIT = 934
ID_SET_OPEN = 1003
ID_SET_TAB = 1017
ID_SET_HUB_LIST = 1123
ID_SET_HUB_NAME = 1124
ID_SET_HUB_SAVE = 1127
ID_SET_HUB_SUM = 1120
ID_SET_HUB_HINT = 1122
ID_SET_KNOWN_LIST = 1159

WARN_HINT = "\u041e\u0434\u043d\u0430 \u0438 \u0442\u0430 \u0436\u0435 \u043d\u043e\u0434\u0430"
MARK = "\u0442\u043e\u0442 \u0436\u0435 \u0443\u0437\u0435\u043b"      # "тот же узел"

results = []
client = None
mocks = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print("  %-58s %-5s %s" % (name, "ok" if ok else "FAIL", detail))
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
        time.sleep(0.1)
    return False


def find_window(cls, pid=0):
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
    n = u.SendMessageW(h, WM_GETTEXTLENGTH, 0, 0) or 0
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 2)
    u.SendMessageW(h, WM_GETTEXT, n + 1, ctypes.addressof(buf))
    return buf.value


def set_text(h, s):
    buf = ctypes.create_unicode_buffer(s)
    u.SendMessageW(h, WM_SETTEXT, 0, ctypes.addressof(buf))


def list_row(lb, i):
    n = u.SendMessageW(lb, LB_GETTEXTLEN, i, 0)
    if n is None or n < 0 or n > 2000:
        return ""
    buf = ctypes.create_unicode_buffer(int(n) + 2)
    u.SendMessageW(lb, LB_GETTEXT, i, ctypes.addressof(buf))
    return buf.value


def click_tab(st, idx):
    tab = u.GetDlgItem(st, ID_SET_TAB)
    lp = (15 << 16) | (idx * 80 + 40)
    u.PostMessageW(tab, 0x0201, 1, lp)
    u.PostMessageW(tab, 0x0202, 0, lp)


def start_mock(port, name, key="", host="127.0.0.1"):
    args = [sys.executable, "-u", os.path.join(HERE, "mock_companion.py"),
            "--host", host, "--port", str(port), "--node-name", name]
    if key:
        args += ["--node-key", key]
    p = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    mocks.append(p)
    return p


def stop_mocks():
    global mocks
    for p in mocks:
        try:
            p.terminate()
        except Exception:
            pass
    mocks = []


def kill_client():
    global client
    if client is None:
        return
    h = find_window("MeshCoreMainW", client.pid)
    if h:
        u.PostMessageW(h, WM_COMMAND, ID_TRAY_EXIT, 0)
    try:
        client.wait(6)
    except Exception:
        pass
    client = None
    time.sleep(0.4)


def start_client(ini_lines):
    global client
    for name in ("noconnect.log", "noconnect-history.log", "hub.log"):
        try:
            os.remove(os.path.join(RUN, name))
        except OSError:
            pass
    with open(os.path.join(RUN, "noconnect.ini"), "w", newline="\r\n") as f:
        f.write("host=127.0.0.1\nport=%d\nsound=0\nlang=ru\nhints=1\n" % HUB_PORT + ini_lines)
    client = subprocess.Popen([os.path.join(RUN, "noconnect.exe"), "--allow-multi"], cwd=RUN)
    log = os.path.join(RUN, "noconnect.log")
    hub_log = os.path.join(RUN, "hub.log")
    ok = wait_for(lambda: "handshake ok" in read_text(log), 25)
    return ok, log, hub_log


def open_settings(log):
    main_w = find_window("MeshCoreMainW", client.pid)
    u.PostMessageW(main_w, WM_COMMAND, ID_SET_OPEN, 0)
    st = 0
    for _ in range(80):
        st = find_window("MeshCoreSettingsW", client.pid)
        if st:
            break
        time.sleep(0.15)
    if st:
        wait_for(lambda: "settings: window opened" in read_text(log), 3)
        time.sleep(0.3)
    return st


def main():
    if not os.path.exists(EXE):
        print("no noconnect.exe - build it first")
        return 2
    shutil.rmtree(RUN, ignore_errors=True)
    os.makedirs(RUN)
    shutil.copy2(EXE, os.path.join(RUN, "noconnect.exe"))
    try:
        # ================= phase 1: same key on two addresses =================
        print("phase 1: one node key on two hub addresses vs a different key")
        start_mock(P_A, "DupNode", KEY1, "127.0.0.4")
        start_mock(P_B, "DupNode", KEY1, "127.0.0.5")
        start_mock(P_C, "OtherNode", KEY2, "127.0.0.6")
        time.sleep(0.8)
        ok, log, hub_log = start_client(
            "hubnodes=SameA@127.0.0.4:%d,SameB@127.0.0.5:%d,Other@127.0.0.6:%d\n"
            % (P_A, P_B, P_C))
        ok &= check("P1: hub starts and the client handshakes", ok)
        if not ok:
            return 1
        ok &= check("P1: same key is reported once in the log", wait_for(
            lambda: "are the same node (same public key)" in read_text(log), 15),
            [l for l in read_text(log).splitlines() if "same public key" in l][-1:]
            if "same public key" in read_text(log) else "not logged")
        dup_line = [l for l in read_text(log).splitlines() if "same public key" in l]
        ok &= check("P1: the log names the SameA/SameB pair only",
                    bool(dup_line) and "SameA" in dup_line[0] and "SameB" in dup_line[0]
                    and "Other" not in dup_line[0], dup_line[:1])
        ok &= check("P1: the log says both links are kept",
                    "both links are kept" in read_text(log))
        ok &= check("P1: other node's key is not matched",
                    "Other" not in (dup_line[0] if dup_line else "Other"))
        ok &= check("P1: hub started with all three links", wait_for(
            lambda: read_text(hub_log).count("says its name is") >= 3, 15),
            read_text(hub_log).count("says its name is"))

        st = open_settings(log)
        ok &= check("P1: settings opens", bool(st))
        if not st:
            return 1
        click_tab(st, 3)
        wait_for(lambda: "settings: tab 3" in read_text(log), 3)
        lbh = u.GetDlgItem(st, ID_SET_HUB_LIST)
        ok &= check("P1: three hub rows", wait_for(
            lambda: u.SendMessageW(lbh, LB_GETCOUNT, 0, 0) == 3, 5),
            u.SendMessageW(lbh, LB_GETCOUNT, 0, 0))
        ok &= check("P1: duplicate rows are marked in the hub list", wait_for(
            lambda: MARK in list_row(lbh, 0) and
            "\u00abSameB\u00bb" in list_row(lbh, 0) and
            MARK in list_row(lbh, 1) and
            "\u00abSameA\u00bb" in list_row(lbh, 1), 10),
            [list_row(lbh, i) for i in range(3)])
        ok &= check("P1: the other node has no mark", MARK not in list_row(lbh, 2),
                    list_row(lbh, 2))
        ok &= check("P1: hub summary counts three links, all up", wait_for(
            lambda: "3" in text_of(u.GetDlgItem(st, ID_SET_HUB_SUM)) and
            "\u043d\u0430 \u0441\u0432\u044f\u0437\u0438 3" in text_of(
                u.GetDlgItem(st, ID_SET_HUB_SUM)), 10),
            text_of(u.GetDlgItem(st, ID_SET_HUB_SUM)))
        ok &= check("P1: Hub block hint carries the warning", wait_for(
            lambda: WARN_HINT in text_of(u.GetDlgItem(st, ID_SET_HUB_HINT)), 8),
            text_of(u.GetDlgItem(st, ID_SET_HUB_HINT))[:90])

        click_tab(st, 1)
        wait_for(lambda: "settings: tab 1" in read_text(log), 3)
        time.sleep(0.3)
        lbk = u.GetDlgItem(st, ID_SET_KNOWN_LIST)
        ok &= check("P1: known list marks both duplicate rows", wait_for(
            lambda: u.SendMessageW(lbk, LB_GETCOUNT, 0, 0) == 3 and
            MARK in list_row(lbk, 0) and MARK in list_row(lbk, 1), 8),
            [list_row(lbk, i) for i in range(3)])
        ok &= check("P1: known list leaves the other node unmarked",
                    MARK not in list_row(lbk, 2), list_row(lbk, 2))

        # the duplicate is allowed: rename it through the editor, the hub restarts,
        # the warning comes back when the nodes answer again
        click_tab(st, 3)
        wait_for(lambda: "settings: tab 3" in read_text(log), 3)
        time.sleep(0.3)
        u.SendMessageW(lbh, LB_SETCURSEL, 1, 0)
        u.PostMessageW(st, WM_COMMAND, (LBN_SELCHANGE << 16) | ID_SET_HUB_LIST, lbh)
        time.sleep(0.3)
        mark = len(read_text(log))
        set_text(u.GetDlgItem(st, ID_SET_HUB_NAME), "SameB2")
        u.SendMessageW(st, WM_COMMAND, ID_SET_HUB_SAVE, 0)
        ok &= check("P1: the duplicate row can be edited (not refused)", wait_for(
            lambda: "hub: node 1 changed" in read_text(log)[mark:], 5))
        ok &= check("P1: hub restarts with the new label", wait_for(
            lambda: "hub: node list live" in read_text(log)[mark:] and
            "handshake ok" in read_text(log)[mark:], 20))
        ok &= check("P1: ini keeps the duplicate under the new label", wait_for(
            lambda: ("hubnodes=SameA@127.0.0.4:%d,SameB2@127.0.0.5:%d,Other@127.0.0.6:%d"
                     % (P_A, P_B, P_C)) in read_text(os.path.join(RUN, "noconnect.ini")), 3))
        ok &= check("P1: after the restart the rows are marked again", wait_for(
            lambda: "SameB2" in list_row(lbh, 1) and MARK in list_row(lbh, 1) and
            "\u00abSameA\u00bb" in list_row(lbh, 1), 20),
            [list_row(lbh, i) for i in range(3)])
        ok &= check("P1: after the restart the warning hint is back", wait_for(
            lambda: WARN_HINT in text_of(u.GetDlgItem(st, ID_SET_HUB_HINT)), 10),
            text_of(u.GetDlgItem(st, ID_SET_HUB_HINT))[:90])
        ok &= check("P1: no refusal hint appeared", "\u0443\u0436\u0435 \u0435\u0441\u0442\u044c"
                    not in text_of(u.GetDlgItem(st, ID_SET_HUB_HINT)))
        ok &= check("P1: the warning was logged only once in this run",
                    read_text(log).count("are the same node (same public key)") == 1,
                    read_text(log).count("are the same node (same public key)"))
        u.PostMessageW(st, 0x0010, 0, 0)
        wait_for(lambda: find_window("MeshCoreSettingsW", client.pid) == 0, 4)
        kill_client()
        stop_mocks()

        # ================= phase 2: empty keys are not an identity =================
        print("phase 2: mocks without a key must not be flagged")
        time.sleep(0.5)
        start_mock(P_D, "PlainA")
        start_mock(P_E, "PlainB")
        time.sleep(0.8)
        ok, log, hub_log = start_client(
            "hubnodes=PlainA@127.0.0.1:%d,PlainB@127.0.0.1:%d\n" % (P_D, P_E))
        ok &= check("P2: hub starts and the client handshakes", ok)
        if ok:
            st = open_settings(log)
            ok &= check("P2: settings opens", bool(st))
            if st:
                click_tab(st, 3)
                wait_for(lambda: "settings: tab 3" in read_text(log), 3)
                lbh = u.GetDlgItem(st, ID_SET_HUB_LIST)
                ok &= check("P2: two plain rows come up, none marked", wait_for(
                    lambda: u.SendMessageW(lbh, LB_GETCOUNT, 0, 0) == 2 and
                    "\u043d\u0430 \u0441\u0432\u044f\u0437\u0438" in list_row(lbh, 0) and
                    "\u043d\u0430 \u0441\u0432\u044f\u0437\u0438" in list_row(lbh, 1), 15),
                    [list_row(lbh, i) for i in range(2)])
                ok &= check("P2: no duplicate mark on empty keys",
                            MARK not in list_row(lbh, 0) and MARK not in list_row(lbh, 1),
                            [list_row(lbh, i) for i in range(2)])
                ok &= check("P2: hint stays the ordinary text", wait_for(
                    lambda: "\u043e\u0442\u043a\u0440\u044b\u0432\u0430\u0435\u0442"
                    in text_of(u.GetDlgItem(st, ID_SET_HUB_HINT)), 3) and
                    WARN_HINT not in text_of(u.GetDlgItem(st, ID_SET_HUB_HINT)),
                    text_of(u.GetDlgItem(st, ID_SET_HUB_HINT))[:80])
                ok &= check("P2: nothing logged about same keys",
                            "same public key" not in read_text(log))
                u.PostMessageW(st, 0x0010, 0, 0)
                wait_for(lambda: find_window("MeshCoreSettingsW", client.pid) == 0, 4)
            kill_client()
    finally:
        try:
            kill_client()
        except Exception:
            pass
        stop_mocks()
    print("\nchecks=%d passed=%d" % (len(results), sum(results)))
    print("ok=%d" % (1 if results and all(results) else 0))
    return 0 if results and all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
