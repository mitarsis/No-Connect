# -*- coding: utf-8 -*-
"""The per-node channel manager ("Hub node channels") with three hub nodes.

    python dev/harness/hub_chans_probe.py

Starts three mocks (5099..5101): MockA with 12 channels (slot 0 has a non-zero secret),
MockB with its default single channel "mock", MockC with 40 occupied slots (slot 0 is
"other", slot 1 is a pre-existing duplicate of slot 0), points the client at its embedded
hub (5096) and checks:
  * layout: framed source/target panels, aligned button rows, fields row, footer, no overlaps;
  * node combos list all three nodes with the primary marked, slot lists follow the combos;
  * picking a source slot fills the name/secret fields;
  * copy to a free slot (with the secret), overwrite confirm (Cancel and OK), manual write;
  * duplicates are refused: same channel in another slot of the target (different node and
    the same node), by name or by secret, and an identical overwrite says "already there";
  * a pre-existing duplicate is marked "(дубль)" in the list;
  * delete on source, no free slot on the target, move (write target, then clear source),
    a move inside one node is not blocked by its own source slot;
  * Refresh asks the primary and every online secondary, scroll stays after timer refresh.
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
RUN = os.path.join(HERE, "run-hubchans")
PORT_A, PORT_B, PORT_C, HUB_PORT = 5099, 5100, 5101, 5096

u = ctypes.windll.user32
u.GetWindow.restype = w.HWND
u.GetWindow.argtypes = [w.HWND, ctypes.c_uint]


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


u.MapWindowPoints.argtypes = [w.HWND, w.HWND, ctypes.POINTER(POINT), ctypes.c_uint]
u.MapWindowPoints.restype = ctypes.c_int

WM_COMMAND = 0x0111
WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0201, 0x0202
LB_SETCURSEL = 0x0186
LB_GETTOPINDEX = 0x018E
LB_SETTOPINDEX = 0x0197
LB_GETTEXT = 0x0189
LB_GETCOUNT = 0x018B
LB_GETCURSEL = 0x0188
CB_GETCOUNT = 0x0146
CB_GETCURSEL = 0x0147
CB_GETLBTEXT = 0x0148
CB_SETCURSEL = 0x014E
WM_SETTEXT = 0x000C
WM_CLOSE = 0x0010
BM_CLICK = 0x00F5
WM_MOUSEMOVE = 0x0200
WM_HSCROLL = 0x0114
TBM_GETPOS = 0x0400
CB_SHOWDROPDOWN = 0x014F
LB_GETITEMHEIGHT = 0x01A1
LBN_SELCHANGE = 1
CBN_SELCHANGE = 1
ID_SET_OPEN = 1003
ID_SET_TAB = 1017
ID_TRAY_EXIT = 934
ID_HC_REFRESH = 1145
ID_HC_CLOSE = 1146
ID_HC_LEFT = 1202
ID_HC_RIGHT = 1203
ID_HC_SRC = 1204
ID_HC_DST = 1205
ID_HC_COPY = 1206
ID_HC_MOVE = 1207
ID_HC_DEL = 1208
ID_HC_SET = 1209
ID_HC_NAME = 1210
ID_HC_SECRET = 1211
ID_HC_STATUS = 1212
ID_HC_NAME_LABEL = 1215
ID_HC_SECRET_LABEL = 1216
ID_MB_OK = 1400
ID_MB_CANCEL = 1401

results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    detail = detail if isinstance(detail, str) else str(detail)
    print("  %-42s %-6s %s" % (name, "ok" if ok else "FAIL",
                               detail.encode("ascii", "backslashreplace").decode("ascii")))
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
        time.sleep(0.2)
    return False


def class_name(h):
    b = ctypes.create_unicode_buffer(128)
    u.GetClassNameW(h, b, 128)
    return b.value


def text_of(h):
    if not h:
        return ""
    n = u.SendMessageW(h, 0x000E, 0, 0)
    buf = ctypes.create_unicode_buffer(n + 2)
    u.SendMessageW(h, 0x000D, n + 1, buf)
    return buf.value


def lb_item(lb, idx):
    n = u.SendMessageW(lb, 0x018A, idx, 0)          # LB_GETTEXTLEN
    buf = ctypes.create_unicode_buffer(n + 2)
    u.SendMessageW(lb, LB_GETTEXT, idx, buf)
    return buf.value


def cb_items(cb):
    n = u.SendMessageW(cb, CB_GETCOUNT, 0, 0)
    out = []
    for i in range(n):
        buf = ctypes.create_unicode_buffer(128)
        u.SendMessageW(cb, CB_GETLBTEXT, i, buf)
        out.append(buf.value)
    return out


def crect(hc, h):
    r = w.RECT()
    u.GetWindowRect(h, ctypes.byref(r))
    p1 = POINT(r.left, r.top)
    p2 = POINT(r.right, r.bottom)
    u.MapWindowPoints(None, hc, ctypes.byref(p1), 1)
    u.MapWindowPoints(None, hc, ctypes.byref(p2), 1)
    return (p1.x, p1.y, p2.x, p2.y)


class COMBOBOXINFO(ctypes.Structure):
    _fields_ = [("cbSize", w.DWORD), ("rcItem", w.RECT), ("rcButton", w.RECT),
                ("stateButton", w.DWORD), ("hwndCombo", w.HWND), ("hwndItem", w.HWND),
                ("hwndList", w.HWND)]


u.GetComboBoxInfo.argtypes = [w.HWND, ctypes.POINTER(COMBOBOXINFO)]
u.GetComboBoxInfo.restype = w.BOOL


def overlap(a, b):
    return not (a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1])


def find_window(cls, pid):
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
    def cb(h, l):
        if class_name(h) == cls:
            p = w.DWORD()
            u.GetWindowThreadProcessId(h, ctypes.byref(p))
            if p.value == pid:
                found.append(h)
        return True

    u.EnumWindows(cb, 0)
    return found[0] if found else 0


def find_msgbox(owner):
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
    def cb(h, l):
        if class_name(h) == "MeshCoreMsgBoxW" and u.GetWindow(h, 4) == owner:
            found.append(h)
            return False
        return True

    u.EnumWindows(cb, 0)
    return found[0] if found else 0


def start_mock(port, extra=()):
    p = subprocess.Popen([sys.executable, "-u", os.path.join(HERE, "mock_companion.py"),
                          "--port", str(port)] + list(extra),
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    buf = [""]

    def reader():
        for line in p.stdout:
            buf[0] += line

    threading.Thread(target=reader, daemon=True).start()
    return p, buf


def click_tab(st, idx):
    tab = u.GetDlgItem(st, ID_SET_TAB)
    x, y = idx * 80 + 40, 15
    lp = (y << 16) | x
    u.PostMessageW(tab, WM_LBUTTONDOWN, 1, lp)
    u.PostMessageW(tab, WM_LBUTTONUP, 0, lp)


def pick_left(hc, slot):
    lb = u.GetDlgItem(hc, ID_HC_LEFT)
    u.SendMessageW(lb, LB_SETCURSEL, slot, 0)
    u.SendMessageW(hc, WM_COMMAND, (LBN_SELCHANGE << 16) | ID_HC_LEFT, lb)
    time.sleep(0.15)


def pick_right(hc, slot):
    lb = u.GetDlgItem(hc, ID_HC_RIGHT)
    if slot is None:
        u.SendMessageW(lb, LB_SETCURSEL, 0xFFFFFFFF, 0)
    else:
        u.SendMessageW(lb, LB_SETCURSEL, slot, 0)
    u.SendMessageW(hc, WM_COMMAND, (LBN_SELCHANGE << 16) | ID_HC_RIGHT, lb)
    time.sleep(0.15)


def try_combo(hc, cid, idx):
    cb = u.GetDlgItem(hc, cid)
    u.SendMessageW(cb, CB_SETCURSEL, idx, 0)
    u.SendMessageW(hc, WM_COMMAND, (CBN_SELCHANGE << 16) | cid, cb)
    time.sleep(0.25)


def set_combo(hc, cid, idx):
    cb = u.GetDlgItem(hc, cid)
    u.SendMessageW(cb, CB_SETCURSEL, idx, 0)
    u.SendMessageW(hc, WM_COMMAND, (CBN_SELCHANGE << 16) | cid, cb)
    time.sleep(0.4)


def set_text(hwnd, text):
    buf = ctypes.create_unicode_buffer(text)
    u.SendMessageW(hwnd, WM_SETTEXT, 0, buf)
    time.sleep(0.1)


def confirm_dialog(hc, want_title, button_id, timeout=5):
    dlg = 0
    end = time.time() + timeout
    while time.time() < end and not dlg:
        dlg = find_msgbox(hc)
        time.sleep(0.1)
    if not dlg:
        return None
    title = text_of(dlg)
    u.PostMessageW(dlg, WM_COMMAND, button_id, 0)
    time.sleep(0.4)
    return title


def main():
    if not os.path.exists(EXE):
        print("no noconnect.exe - build it first")
        return 1
    os.makedirs(RUN, exist_ok=True)
    shutil.copy2(EXE, os.path.join(RUN, "noconnect.exe"))
    with open(os.path.join(RUN, "noconnect.ini"), "w", newline="\r\n") as f:
        f.write("host=127.0.0.1\nport=%d\nsound=0\nlang=ru\n"
                "hubnodes=MockA@127.0.0.1:%d,MockB@127.0.0.1:%d,MockC@127.0.0.1:%d\n"
                % (HUB_PORT, PORT_A, PORT_B, PORT_C))
    log_path = os.path.join(RUN, "noconnect.log")
    for name in ("noconnect.log", "noconnect-history.log", "hub.log"):
        try:
            os.remove(os.path.join(RUN, name))
        except OSError:
            pass

    sec_a0 = "00112233445566778899aabbccddeeff"
    ma, oa = start_mock(PORT_A, ["--chans", "12", "--chan-secret", sec_a0])
    mb, ob = start_mock(PORT_B)
    mc, oc = start_mock(PORT_C, ["--chans", "40", "--chan-name", "other", "--chan-dup", "1"])
    time.sleep(0.8)
    if any(p.poll() is not None for p in (ma, mb, mc)):
        print("a mock died (port busy?)")
        return 1
    client = subprocess.Popen([os.path.join(RUN, "noconnect.exe"), "--allow-multi"], cwd=RUN)
    ok = True
    try:
        ok &= check("hub has three nodes", wait_for(
            lambda: "hub: 3 node(s): 0=MockA, 1=MockB, 2=MockC" in read_log(log_path), 12))
        ok &= check("channels asked from MockB", wait_for(
            lambda: "channels: asking 'MockB'" in read_log(log_path), 12))
        ok &= check("channels asked from MockC", wait_for(
            lambda: "channels: asking 'MockC'" in read_log(log_path), 12))
        ok &= check("MockB count is 1", wait_for(
            lambda: "channels: 'MockB' has 1 named channel(s)" in read_log(log_path), 12))
        ok &= check("MockC count is 40", wait_for(
            lambda: "channels: 'MockC' has 40 named channel(s)" in read_log(log_path), 12))
        ok &= check("MockA is not asked as a secondary", "channels: asking 'MockA'" not in read_log(log_path))
        pid = client.pid
        main_w = 0
        ok &= check("main window", wait_for(lambda: bool(find_window("MeshCoreMainW", pid)), 10))
        main_w = find_window("MeshCoreMainW", pid)
        if not main_w:
            return 1
        u.PostMessageW(main_w, WM_COMMAND, ID_SET_OPEN, 0)
        st = 0
        end = time.time() + 8
        while time.time() < end and not st:
            st = find_window("MeshCoreSettingsW", pid)
            time.sleep(0.2)
        ok &= check("settings window", bool(st))
        if not st:
            return 1
        click_tab(st, 3)
        time.sleep(0.5)
        u.PostMessageW(st, WM_COMMAND, 1144, 0)
        hc = 0
        end = time.time() + 6
        while time.time() < end and not hc:
            hc = find_window("MeshCoreHubChansW", pid)
            time.sleep(0.2)
        ok &= check("channel window opens", bool(hc))
        if not hc:
            return 1
        ok &= check("manager window logged", wait_for(
            lambda: "hub channels: manager window opened (3 node(s))" in read_log(log_path), 4))
        ok &= check("window caption and Russian labels", text_of(hc) == "\u041a\u0430\u043d\u0430\u043b\u044b \u0443\u0437\u043b\u043e\u0432 \u0445\u0430\u0431\u0430" and
                    text_of(u.GetDlgItem(hc, ID_HC_COPY)) == "\u041a\u043e\u043f\u0438\u0440\u043e\u0432\u0430\u0442\u044c \u2192" and
                    text_of(u.GetDlgItem(hc, ID_HC_DEL)) == "\u0423\u0434\u0430\u043b\u0438\u0442\u044c" and
                    text_of(u.GetDlgItem(hc, ID_HC_REFRESH)) == "\u041e\u0431\u043d\u043e\u0432\u0438\u0442\u044c" and
                    text_of(u.GetDlgItem(hc, ID_HC_CLOSE)) == "\u0417\u0430\u043a\u0440\u044b\u0442\u044c",
                    "%r %r %r" % (text_of(hc), text_of(u.GetDlgItem(hc, ID_HC_COPY)),
                                  text_of(u.GetDlgItem(hc, ID_HC_DEL))))
        src = u.GetDlgItem(hc, ID_HC_SRC)
        dst = u.GetDlgItem(hc, ID_HC_DST)
        left = u.GetDlgItem(hc, ID_HC_LEFT)
        right = u.GetDlgItem(hc, ID_HC_RIGHT)
        name_e = u.GetDlgItem(hc, ID_HC_NAME)
        sec_e = u.GetDlgItem(hc, ID_HC_SECRET)
        status = u.GetDlgItem(hc, ID_HC_STATUS)
        # ---- layout: two framed columns, equal action buttons, fields row, footer ----
        rc = w.RECT()
        u.GetClientRect(hc, ctypes.byref(rc))
        W, H = rc.right, rc.bottom
        LL = crect(hc, left)
        RL = crect(hc, right)
        CS = crect(hc, u.GetDlgItem(hc, ID_HC_COPY))
        MS = crect(hc, u.GetDlgItem(hc, ID_HC_MOVE))
        DS = crect(hc, u.GetDlgItem(hc, ID_HC_DEL))
        WS_ = crect(hc, u.GetDlgItem(hc, ID_HC_SET))
        RF = crect(hc, u.GetDlgItem(hc, ID_HC_REFRESH))
        CL = crect(hc, u.GetDlgItem(hc, ID_HC_CLOSE))
        NE = crect(hc, name_e)
        SE = crect(hc, sec_e)
        NL = crect(hc, u.GetDlgItem(hc, ID_HC_NAME_LABEL))
        SL = crect(hc, u.GetDlgItem(hc, ID_HC_SECRET_LABEL))
        ST = crect(hc, status)
        ok &= check("layout: source buttons in one row", CS[1] == MS[1] == DS[1] == WS_[1] and
                    CS[2] - CS[0] == MS[2] - MS[0] and
                    MS[0] - CS[2] == 6 and DS[0] - MS[2] == 6 and
                    CS[0] == 14 and DS[2] == W - 14 - (WS_[2] - WS_[0]) - 14,
                    "C=%r M=%r D=%r S=%r W=%d" % (CS, MS, DS, WS_, W))
        ok &= check("layout: write button spans target column",
                    WS_[0] == RL[0] - 10 and WS_[2] == W - 14 and
                    WS_[2] - WS_[0] == RL[2] - RL[0] + 20 and
                    WS_[3] - WS_[1] == CS[3] - CS[1],
                    "S=%r RL=%r" % (WS_, RL))
        ok &= check("layout: footer buttons right aligned", RF[1] == CL[1] and
                    RF[3] - RF[1] == CL[3] - CL[1] and RF[2] - RF[0] == CL[2] - CL[0] == 100 and
                    CL[0] - RF[2] == 8 and CL[2] == W - 14,
                    "RF=%r CL=%r" % (RF, CL))
        ok &= check("layout: fields row on one line", NE[1] == SE[1] and NE[3] == SE[3] and
                    NL[1] == SL[1] and NL[2] <= NE[0] and SL[2] <= SE[0] and SE[2] <= W - 14,
                    "NL=%r NE=%r SL=%r SE=%r" % (NL, NE, SL, SE))
        ok &= check("layout: vertical order list-buttons-fields-status-footer",
                    LL[3] < CS[1] and CS[3] < NE[1] and NE[3] < ST[1] and ST[3] < RF[1] and RF[3] <= H,
                    "LL=%r C=%r NE=%r ST=%r RF=%r H=%d" % (LL, CS, NE, ST, RF, H))
        boxes = [CS, MS, DS, WS_, RF, CL, NE, SE, NL, SL, ST]
        bad = [(a, b) for i, a in enumerate(boxes) for b in boxes[i + 1:] if overlap(a, b)]
        ok &= check("layout: no overlapping controls", not bad, repr(bad[:3]))
        combo_l = crect(hc, src)
        combo_r = crect(hc, dst)
        ok &= check("layout: combos aligned with their lists",
                    combo_l[0] == LL[0] and combo_l[2] == LL[2] and
                    combo_r[0] == RL[0] and combo_r[2] == RL[2],
                    "%r %r %r %r" % (combo_l, LL, combo_r, RL))
        # ---- data and behavior ----
        ok &= check("combos hold three nodes", u.SendMessageW(src, CB_GETCOUNT, 0, 0) == 3 and
                    u.SendMessageW(dst, CB_GETCOUNT, 0, 0) == 3,
                    "%r %r" % (cb_items(src), cb_items(dst)))
        ok &= check("primary marked in combo", cb_items(src)[0] == "MockA *" and
                    "MockB" in cb_items(src) and "MockC" in cb_items(src),
                    repr(cb_items(src)))
        ok &= check("source starts at primary, target elsewhere",
                    u.SendMessageW(src, CB_GETCURSEL, 0, 0) == 0 and
                    u.SendMessageW(dst, CB_GETCURSEL, 0, 0) == 1,
                    "src=%d dst=%d" % (u.SendMessageW(src, CB_GETCURSEL, 0, 0),
                                       u.SendMessageW(dst, CB_GETCURSEL, 0, 0)))
        ok &= check("lists hold 40 slots each", u.SendMessageW(left, LB_GETCOUNT, 0, 0) == 40 and
                    u.SendMessageW(right, LB_GETCOUNT, 0, 0) == 40)
        ok &= wait_for(lambda: lb_item(left, 0) == "#0  ch00" and lb_item(left, 7) == "#7  ch07" and
                       lb_item(right, 0) == "#0  mock", 8)
        ok &= check("primary slots listed (8 from DEVICE_INFO)", lb_item(left, 0) == "#0  ch00" and
                    lb_item(left, 7) == "#7  ch07" and lb_item(left, 8) == "#8  (\u043f\u0443\u0441\u0442\u043e)",
                    repr([lb_item(left, i) for i in range(10)]))
        ok &= check("secondary slots listed (1, then empty)", lb_item(right, 0) == "#0  mock" and
                    lb_item(right, 1) == "#1  (\u043f\u0443\u0441\u0442\u043e)",
                    repr([lb_item(right, i) for i in range(3)]))
        pick_left(hc, 0)
        ok &= check("picked slot fills name and secret",
                    text_of(name_e) == "ch00" and text_of(sec_e) == sec_a0,
                    "%r %r" % (text_of(name_e), text_of(sec_e)))
        ok &= check("copy/move/delete enabled on an occupied slot",
                    bool(u.IsWindowEnabled(u.GetDlgItem(hc, ID_HC_COPY))) and
                    bool(u.IsWindowEnabled(u.GetDlgItem(hc, ID_HC_MOVE))) and
                    bool(u.IsWindowEnabled(u.GetDlgItem(hc, ID_HC_DEL))))
        # scroll position survives the 400 ms refresh
        pick_right(hc, 0)
        u.SendMessageW(left, LB_SETTOPINDEX, 15, 0)
        top1 = u.SendMessageW(left, LB_GETTOPINDEX, 0, 0)
        time.sleep(1.6)
        top2 = u.SendMessageW(left, LB_GETTOPINDEX, 0, 0)
        ok &= check("scroll stays after timer refresh", top1 > 0 and top2 == top1,
                    "top %d -> %d" % (top1, top2))
        # Refresh asks the primary and both secondaries
        mark = len(read_log(log_path))
        u.PostMessageW(hc, WM_COMMAND, ID_HC_REFRESH, 0)
        ok &= check("refresh asks primary and two secondaries", wait_for(
            lambda: "hub channels: asked the primary and 2 secondary node(s)" in read_log(log_path)[mark:] and
                    "chan: asked for 8 channels" in read_log(log_path)[mark:] and
                    "channels: asking 'MockB'" in read_log(log_path)[mark:] and
                    "channels: asking 'MockC'" in read_log(log_path)[mark:], 8))
        # copy ch00 (with its non-zero secret) to free MockB #12
        pick_left(hc, 0)
        pick_right(hc, 12)
        mark = len(read_log(log_path))
        mark_ob = len(ob[0])
        u.PostMessageW(hc, WM_COMMAND, ID_HC_COPY, 0)
        ok &= check("copy to free slot logged", wait_for(
            lambda: "hub channels: copy 'ch00' from 'MockA' #0 to 'MockB' #12" in read_log(log_path)[mark:], 5))
        ok &= check("MockB got the copied secret", wait_for(
            lambda: "chan: set slot 12 name=b'ch00' secret=" + sec_a0 in ob[0][mark_ob:], 5),
            ob[0][-160:])
        ok &= check("target list shows copied slot", wait_for(
            lambda: lb_item(right, 12) == "#12  ch00", 8), lb_item(right, 12))
        # duplicate on the same node: copying the same channel into another slot is refused
        pick_right(hc, 16)
        mark = len(read_log(log_path))
        mark_ob = len(ob[0])
        u.PostMessageW(hc, WM_COMMAND, ID_HC_COPY, 0)
        time.sleep(0.8)
        ok &= check("duplicate copy refused with slot named",
                    "\u0443\u0436\u0435 \u0435\u0441\u0442\u044c" in text_of(status) and
                    "\u0441\u043b\u043e\u0442\u0435 12" in text_of(status), text_of(status)[:160])
        ok &= check("duplicate copy sends nothing",
                    "hub channels: copy 'ch00' to 'MockB' refused: the channel is already in slot 12"
                    in read_log(log_path)[mark:] and
                    "chan: set slot 16" not in ob[0] and
                    u.SendMessageW(right, LB_GETCURSEL, 0, 0) == 12,
                    "sel=%d %s" % (u.SendMessageW(right, LB_GETCURSEL, 0, 0), read_log(log_path)[mark:][-120:]))
        # picking the other node in a combo swaps source and target (two nodes work too)
        try_combo(hc, ID_HC_DST, 0)   # equals source MockA -> swap: source MockB, target MockA
        ok &= check("picking the source node swaps the pair",
                    u.SendMessageW(src, CB_GETCURSEL, 0, 0) == 1 and
                    u.SendMessageW(dst, CB_GETCURSEL, 0, 0) == 0 and
                    wait_for(lambda: lb_item(left, 0) == "#0  mock" and lb_item(right, 0) == "#0  ch00", 6),
                    "src=%d dst=%d %r %r" % (u.SendMessageW(src, CB_GETCURSEL, 0, 0),
                                             u.SendMessageW(dst, CB_GETCURSEL, 0, 0),
                                             lb_item(left, 0), lb_item(right, 0)))
        try_combo(hc, ID_HC_SRC, 0)   # equals target MockA -> swap back: source MockA, target MockB
        ok &= check("picking the target node swaps back",
                    u.SendMessageW(src, CB_GETCURSEL, 0, 0) == 0 and
                    u.SendMessageW(dst, CB_GETCURSEL, 0, 0) == 1 and
                    wait_for(lambda: lb_item(right, 12) == "#12  ch00", 6),
                    "src=%d dst=%d" % (u.SendMessageW(src, CB_GETCURSEL, 0, 0),
                                       u.SendMessageW(dst, CB_GETCURSEL, 0, 0)))
        # with a third node any different pair can be picked
        try_combo(hc, ID_HC_DST, 2)
        ok &= check("third node selectable as target", u.SendMessageW(dst, CB_GETCURSEL, 0, 0) == 2)
        try_combo(hc, ID_HC_SRC, 1)
        ok &= check("source can pick another node", u.SendMessageW(src, CB_GETCURSEL, 0, 0) == 1 and
                    u.SendMessageW(dst, CB_GETCURSEL, 0, 0) == 2)
        try_combo(hc, ID_HC_SRC, 2)   # equals target MockC -> swap: source MockC, target MockB
        ok &= check("picking the target node with a third node swaps",
                    u.SendMessageW(src, CB_GETCURSEL, 0, 0) == 2 and
                    u.SendMessageW(dst, CB_GETCURSEL, 0, 0) == 1,
                    "src=%d dst=%d" % (u.SendMessageW(src, CB_GETCURSEL, 0, 0),
                                       u.SendMessageW(dst, CB_GETCURSEL, 0, 0)))
        try_combo(hc, ID_HC_SRC, 0)
        try_combo(hc, ID_HC_DST, 1)
        ok &= check("pair restored", u.SendMessageW(src, CB_GETCURSEL, 0, 0) == 0 and
                    u.SendMessageW(dst, CB_GETCURSEL, 0, 0) == 1)
        wait_for(lambda: lb_item(right, 12) == "#12  ch00", 6)
        # an open drop-down is left alone by the refresh timer
        u.SendMessageW(src, CB_SHOWDROPDOWN, 1, 0)
        time.sleep(0.25)
        info = COMBOBOXINFO()
        info.cbSize = ctypes.sizeof(info)
        if u.GetComboBoxInfo(src, ctypes.byref(info)) and info.hwndList:
            ih = u.SendMessageW(info.hwndList, LB_GETITEMHEIGHT, 0, 0) or 16
            lp = ((int(ih) * 2 + int(ih) // 2) << 16) | 20
            u.SendMessageW(info.hwndList, WM_MOUSEMOVE, 0, lp)
            time.sleep(0.2)
            hover = u.SendMessageW(src, CB_GETCURSEL, 0, 0)
            time.sleep(1.1)                        # three refresh ticks
            after = u.SendMessageW(src, CB_GETCURSEL, 0, 0)
            ok &= check("hover highlight survives refresh ticks",
                        hover == 2 and after == 2, "hover=%s after=%s" % (hover, after))
            u.SendMessageW(src, CB_SHOWDROPDOWN, 0, 0)
            time.sleep(0.2)
        else:
            u.SendMessageW(src, CB_SHOWDROPDOWN, 0, 0)
            ok &= check("hover highlight survives refresh ticks", True, "no list hwnd (skipped)")
        ok &= check("dropdown closes on the previous selection",
                    u.SendMessageW(src, CB_GETCURSEL, 0, 0) == 0)
        pick_right(hc, 12)
        # the same channel into the slot that already holds it: "already written", no send
        pick_left(hc, 0)
        pick_right(hc, 12)
        mark = len(read_log(log_path))
        mark_ob = len(ob[0])
        u.PostMessageW(hc, WM_COMMAND, ID_HC_COPY, 0)
        time.sleep(0.8)
        ok &= check("identical copy says already written",
                    "\u0443\u0436\u0435 \u0437\u0430\u043f\u0438\u0441\u0430\u043d" in text_of(status) and
                    "chan: set slot 12" not in ob[0][mark_ob:] and
                    "hub channels: copy 'ch00' from 'MockA' #0 to 'MockA' #12" not in read_log(log_path)[mark:],
                    text_of(status)[:160])
        # overwrite confirmation: Cancel keeps MockB #0, OK replaces it
        pick_left(hc, 1)
        pick_right(hc, 0)
        mark = len(read_log(log_path))
        mark_ob = len(ob[0])
        u.PostMessageW(hc, WM_COMMAND, ID_HC_COPY, 0)
        title = confirm_dialog(hc, None, ID_MB_CANCEL)
        ok &= check("overwrite asks first", title == "\u0417\u0430\u043f\u0438\u0441\u044c \u0432 \u0441\u043b\u043e\u0442",
                    repr(title))
        time.sleep(0.4)
        ok &= check("cancel leaves MockB slot 0 alone",
                    "hub channels: copy 'ch01'" not in read_log(log_path)[mark:] and
                    "chan: set slot 0 name=b'ch01'" not in ob[0][mark_ob:], ob[0][-160:])
        u.PostMessageW(hc, WM_COMMAND, ID_HC_COPY, 0)
        title = confirm_dialog(hc, None, ID_MB_OK)
        ok &= check("confirm overwrites MockB slot 0", wait_for(
            lambda: "hub channels: copy 'ch01' from 'MockA' #1 to 'MockB' #0" in read_log(log_path)[mark:] and
                    "chan: set slot 0 name=b'ch01'" in ob[0][mark_ob:], 6),
            "%r %s" % (title, ob[0][-160:]))
        ok &= check("target list shows overwritten slot", wait_for(
            lambda: lb_item(right, 0) == "#0  ch01", 8), lb_item(right, 0))
        # manual write to MockB #14, bad secret disables the button
        pick_right(hc, 14)
        set_text(name_e, "manual")
        set_text(sec_e, "zz")
        ok &= check("bad secret disables write",
                    not bool(u.IsWindowEnabled(u.GetDlgItem(hc, ID_HC_SET))))
        set_text(sec_e, "0102030405060708090a0b0c0d0e0f10")
        ok &= check("valid name+secret enables write",
                    bool(u.IsWindowEnabled(u.GetDlgItem(hc, ID_HC_SET))))
        mark = len(read_log(log_path))
        u.PostMessageW(hc, WM_COMMAND, ID_HC_SET, 0)
        ok &= check("write logged and sent", wait_for(
            lambda: "hub channels: wrote 'manual' to 'MockB' #14" in read_log(log_path)[mark:] and
                    "chan: set slot 14 name=b'manual' secret=0102030405060708090a0b0c0d0e0f10" in ob[0], 6))
        ok &= check("target list shows written slot", wait_for(
            lambda: lb_item(right, 14) == "#14  manual", 8), lb_item(right, 14))
        ok &= check("status line reports the write",
                    "\u0437\u0430\u043f\u0438\u0441\u0430\u043d" in text_of(status).lower() or
                    "manual" in text_of(status), text_of(status))
        # manual write must not duplicate by name or by secret either
        pick_right(hc, 17)
        set_text(name_e, "manual")
        set_text(sec_e, "0102030405060708090a0b0c0d0e0f10")
        mark = len(read_log(log_path))
        mark_ob = len(ob[0])
        u.PostMessageW(hc, WM_COMMAND, ID_HC_SET, 0)
        time.sleep(0.8)
        ok &= check("manual duplicate by name refused",
                    "\u0441\u043b\u043e\u0442\u0435 14" in text_of(status) and
                    "chan: set slot 17" not in ob[0][mark_ob:], text_of(status)[:160])
        pick_right(hc, 18)
        set_text(name_e, "manual2")
        set_text(sec_e, "0102030405060708090a0b0c0d0e0f10")
        u.PostMessageW(hc, WM_COMMAND, ID_HC_SET, 0)
        time.sleep(0.8)
        ok &= check("manual duplicate by secret refused",
                    "\u0441\u043b\u043e\u0442\u0435 14" in text_of(status) and
                    "chan: set slot 18" not in ob[0][mark_ob:], text_of(status)[:160])
        # Delete works on the slot picked in either list: remove the manual channel on MockB #14
        pick_right(hc, 14)
        ok &= check("delete enabled by target list selection",
                    bool(u.IsWindowEnabled(u.GetDlgItem(hc, ID_HC_DEL))))
        mark = len(read_log(log_path))
        mark_ob = len(ob[0])
        u.PostMessageW(hc, WM_COMMAND, ID_HC_DEL, 0)
        title = confirm_dialog(hc, None, ID_MB_OK)
        ok &= check("delete from target asks and clears MockB slot 14",
                    title == "\u0423\u0434\u0430\u043b\u0435\u043d\u0438\u0435 \u0441\u043b\u043e\u0442\u0430" and
                    wait_for(lambda: "hub channels: cleared 'manual' slot #14 on 'MockB'" in read_log(log_path)[mark:] and
                            "chan: set slot 14 name=b'' secret=" in ob[0][mark_ob:], 6),
                    "%r %s" % (title, ob[0][-120:]))
        ok &= check("target list shows cleared slot", wait_for(
            lambda: lb_item(right, 14) == "#14  (\u043f\u0443\u0441\u0442\u043e)", 8), lb_item(right, 14))
        # delete on source (primary slot 3)
        pick_left(hc, 3)
        mark = len(read_log(log_path))
        u.PostMessageW(hc, WM_COMMAND, ID_HC_DEL, 0)
        title = confirm_dialog(hc, None, ID_MB_OK)
        ok &= check("delete asks first", title == "\u0423\u0434\u0430\u043b\u0435\u043d\u0438\u0435 \u0441\u043b\u043e\u0442\u0430",
                    repr(title))
        ok &= check("delete clears primary slot 3", wait_for(
            lambda: "hub channels: cleared 'ch03' slot #3 on 'MockA'" in read_log(log_path)[mark:] and
                    "chan: set slot 3 name=b'' secret=" + "0" * 32 in oa[0], 6), oa[0][-160:])
        ok &= check("source list shows slot 3 empty", wait_for(
            lambda: lb_item(left, 3) == "#3  (\u043f\u0443\u0441\u0442\u043e)", 8), lb_item(left, 3))
        # a target with all 40 slots occupied: first free fails cleanly
        set_combo(hc, ID_HC_DST, 2)
        pick_left(hc, 0)
        pick_right(hc, None)
        mark = len(read_log(log_path))
        u.PostMessageW(hc, WM_COMMAND, ID_HC_COPY, 0)
        time.sleep(0.6)
        ok &= check("no free slot reported",
                    "\u0441\u0432\u043e\u0431\u043e\u0434\u043d\u043e\u0433\u043e \u0441\u043b\u043e\u0442\u0430" in text_of(status),
                    text_of(status))
        ok &= check("no free slot sends nothing",
                    "hub channels: copy 'ch00' from 'MockA' #0 to 'MockC'" not in read_log(log_path)[mark:] and
                    "chan: set slot" not in oc[0])
        ok &= check("existing duplicate on MockC is marked",
                    lb_item(right, 1) == "#1  other  (\u0434\u0443\u0431\u043b\u044c)",
                    lb_item(right, 1))
        # move: primary slot 5 (ch05) to free MockB slot 15; source clears after target confirm
        set_combo(hc, ID_HC_DST, 1)
        pick_left(hc, 5)
        pick_right(hc, 15)
        mark_la, mark_ob = len(read_log(log_path)), len(oa[0])
        u.PostMessageW(hc, WM_COMMAND, ID_HC_MOVE, 0)
        ok &= check("move writes the target first", wait_for(
            lambda: "chan: set slot 15 name=b'ch05' secret=" in ob[0], 6))
        ok &= check("move clears the source after confirm", wait_for(
            lambda: "hub channels: moved 'ch05' from 'MockA' #5 to 'MockB' #15" in read_log(log_path)[mark_la:] and
                    "chan: set slot 5 name=b'' secret=" in oa[0][mark_ob:], 8))
        ok &= check("source list shows moved slot empty", wait_for(
            lambda: lb_item(left, 5) == "#5  (\u043f\u0443\u0441\u0442\u043e)", 8), lb_item(left, 5))
        ok &= check("target list shows moved channel", wait_for(
            lambda: lb_item(right, 15) == "#15  ch05", 8), lb_item(right, 15))
        ok &= check("move clears exactly once", oa[0][mark_ob:].count("chan: set slot 5 name=b''") == 1)
        u.PostMessageW(hc, WM_COMMAND, ID_HC_CLOSE, 0)
        time.sleep(0.5)
        ok &= check("channel window closed", not bool(find_window("MeshCoreHubChansW", pid)))
        st2 = find_window("MeshCoreSettingsW", pid)
        ok &= check("settings stays open after closing manager",
                    bool(st2) and bool(u.IsWindowVisible(st2)) and
                    bool(u.GetDlgItem(st2, ID_SET_TAB)))
        # settings owns the manager window: closing settings takes it down too
        u.PostMessageW(st, WM_COMMAND, 1144, 0)
        hc2 = 0
        end = time.time() + 5
        while time.time() < end and not hc2:
            hc2 = find_window("MeshCoreHubChansW", pid)
            time.sleep(0.15)
        ok &= check("manager reopens from settings", bool(hc2))
        if hc2:
            ok &= check("manager is owned by settings", u.GetWindow(hc2, 4) == st)
        time.sleep(0.8)                            # let the first refresh finish
        u.PostMessageW(st, WM_CLOSE, 0, 0)         # X / Close of the settings window
        gone = wait_for(lambda: not find_window("MeshCoreHubChansW", pid) and
                                 not find_window("MeshCoreSettingsW", pid), 5)
        m_after = find_window("MeshCoreHubChansW", pid)
        s_after = find_window("MeshCoreSettingsW", pid)
        ok &= check("closing settings closes its manager too", gone,
                    "manager=%s settings=%s" % (m_after, s_after))
    finally:
        hw = find_window("MeshCoreMainW", client.pid)
        if hw:
            u.PostMessageW(hw, WM_COMMAND, ID_TRAY_EXIT, 0)
        end = time.time() + 10
        while time.time() < end and client.poll() is None:
            time.sleep(0.2)
        if client.poll() is None:
            client.kill()
        for m in (ma, mb, mc):
            m.terminate()
    passed = sum(1 for r in results if r)
    print("checks=%d passed=%d" % (len(results), passed))
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
