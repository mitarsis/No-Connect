# -*- coding: utf-8 -*-
"""Settings window UX: client prefs, greyed actions, hotkeys, wheel forwarding, resize,
channel validation/reveal, node list rename/forget and the empty hub list.

    python dev/harness/settings_ux_probe.py

Phase 1 runs without a link (dead port): View tab prefs apply at once and tick the main
menu, hint flashes "applied", disabled actions follow the state, Ctrl+1..7 / Ctrl+Tab
switch tabs, Enter in an edit presses Apply, the footer says "applied" for a moment,
wheel over a closed combo scrolls the page (an open drop-down keeps it), the window
resizes in height only and remembers its rect and tab, and an off-screen tiny rect
from the ini is clamped back onto the work area. Phase 2 runs against the mock node:
the channel editor greys Save/Delete by validation and reveals the secret with the
show box; the node list renames and forgets a saved profile through its commands.
"""
import ctypes
import ctypes.wintypes as w
import os
import shutil
import subprocess
import sys
import time

try:
    from PIL import ImageGrab
except Exception:                    # screenshots are optional for the other checks
    ImageGrab = None

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
EXE = os.environ.get("MC_EXE", os.path.join(REPO, "noconnect.exe"))
RUN = os.path.join(HERE, "run-settings-ux")
PORT = 5299

u = ctypes.windll.user32
u.GetClassNameW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
u.GetClassNameW.restype = ctypes.c_int
u.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
u.GetDlgItem.argtypes = [w.HWND, ctypes.c_int]
u.GetDlgItem.restype = w.HWND
u.GetWindowRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
u.GetWindowRect.restype = w.BOOL
u.GetClientRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
u.GetClientRect.restype = w.BOOL
u.PostMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
u.PostMessageW.restype = w.BOOL
u.SendMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
u.SendMessageW.restype = ctypes.c_void_p
u.IsWindowVisible.argtypes = [w.HWND]
u.IsWindowVisible.restype = w.BOOL
u.IsWindowEnabled.argtypes = [w.HWND]
u.IsWindowEnabled.restype = w.BOOL
u.SetWindowPos.argtypes = [w.HWND, w.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, w.UINT]
u.SetWindowPos.restype = w.BOOL
u.GetWindowLongW.argtypes = [w.HWND, ctypes.c_int]
u.GetWindowLongW.restype = ctypes.c_long
u.GetForegroundWindow.restype = w.HWND
u.GetWindowThreadProcessId.restype = w.DWORD
u.AttachThreadInput.argtypes = [w.DWORD, w.DWORD, w.BOOL]
u.GetMenu.argtypes = [w.HWND]
u.GetMenu.restype = w.HMENU
u.GetSubMenu.argtypes = [w.HMENU, ctypes.c_int]
u.GetSubMenu.restype = w.HMENU
u.GetMenuItemCount.argtypes = [w.HMENU]
u.GetMenuItemID.argtypes = [w.HMENU, ctypes.c_int]
u.GetMenuState.argtypes = [w.HMENU, w.UINT, w.UINT]
u.GetMenuState.restype = w.UINT
u.SystemParametersInfoW.argtypes = [w.UINT, w.UINT, ctypes.c_void_p, w.UINT]

WM_COMMAND = 0x0111
WM_HSCROLL = 0x0114
WM_KEYDOWN = 0x0100
TBM_SETPOS = 0x0405
TBM_GETPOS = 0x0400
WM_CLOSE = 0x0010
WM_VSCROLL = 0x0115
WM_MOUSEWHEEL = 0x020A
WM_SETTEXT = 0x000C
WM_GETTEXT = 0x000D
WM_GETTEXTLENGTH = 0x000E
BM_CLICK = 0x00F5
BM_GETCHECK = 0x00F0
EM_GETPASSWORDCHAR = 0x00D2
CB_GETCOUNT = 0x0146
CB_GETCURSEL = 0x0147
CB_SETCURSEL = 0x014E
CB_SHOWDROPDOWN = 0x014F
CBN_SELCHANGE = 1
LBN_SELCHANGE = 1
LB_GETCOUNT = 0x018B
LB_SETCURSEL = 0x0186
LB_GETCURSEL = 0x0188
LB_GETTEXT = 0x0189
LB_GETTEXTLEN = 0x018A
SB_TOP = 6

ID_TRAY_EXIT = 934
ID_SET_OPEN = 1003
ID_SET_TAB = 1017
ID_SET_CLIENT_HINT = 1168
ID_SET_NOTIFY = 1161
ID_SET_CHATFONT = 1162
ID_SET_CHANFONT = 1163
ID_SET_AUTOBACKUP = 1164
ID_SET_CH_SHOW = 1165
ID_SET_KNOWN_RENAME = 1166
ID_SET_KNOWN_FORGET = 1167
ID_SET_USECOM = 1024
ID_SET_COM = 1025
ID_SET_SCOPE = 1013
ID_SET_HOST = 1010
ID_SET_APPLY_ALL = 1026
ID_SET_HASHMODE = 1028
ID_SET_WIFI_READ = 1034
ID_SET_RADIO_READ = 1046
ID_SET_RADIO_REVERT = 1047
ID_SET_HUB_LIST = 1123
ID_SET_HUB_SAVE = 1127
ID_SET_HUB_DEL = 1128
ID_SET_HUB_UP = 1129
ID_SET_KNOWN_LIST = 1159
ID_SET_KNOWN_GO = 1160
ID_SET_CH_LIST = 1056
ID_SET_CH_NAME = 1057
ID_SET_CH_SECRET = 1058
ID_SET_CH_SAVE = 1059
ID_SET_CH_DEL = 1068
ID_SET_CH_REFRESH = 1069
ID_SET_RADIO_REPEAT = 1066
ID_MB_OK = 1400

HINT_APPLIED = "\u0418\u0437\u043c\u0435\u043d\u0435\u043d\u0438\u044f \u043f\u0440\u0438\u043c\u0435\u043d\u0435\u043d\u044b"
BTN_APPLY = "\u041f\u0440\u0438\u043c\u0435\u043d\u0438\u0442\u044c \u0438\u0437\u043c\u0435\u043d\u0435\u043d\u0438\u044f"
NO_NODES = "\u0423\u0437\u043b\u043e\u0432 \u043f\u043e\u043a\u0430 \u043d\u0435\u0442"

results = []
client = None
mock = None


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


def rect_of(h):
    r = w.RECT()
    u.GetWindowRect(h, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def client_size(h):
    rc = w.RECT()
    u.GetClientRect(h, ctypes.byref(rc))
    return rc.right, rc.bottom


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
    buf = ctypes.create_unicode_buffer(s)      # keep the buffer alive during the call
    u.SendMessageW(h, WM_SETTEXT, 0, ctypes.addressof(buf))


def class_name(h):
    b = ctypes.create_unicode_buffer(128)
    u.GetClassNameW(h, b, 128)
    return b.value


def list_row(lb, i):
    n = u.SendMessageW(lb, LB_GETTEXTLEN, i, 0)
    if n is None or n < 0 or n > 2000:
        return ""
    buf = ctypes.create_unicode_buffer(int(n) + 2)
    u.SendMessageW(lb, LB_GETTEXT, i, ctypes.addressof(buf))
    return buf.value


def highlight_pixels(hwnd):
    """Count the Windows selection-blue pixels inside a control (stray selected combo text)."""
    if ImageGrab is None or not hwnd:
        return -1
    im = ImageGrab.grab(bbox=rect_of(hwnd)).convert("RGB")
    px = im.load()
    n = 0
    for y in range(im.size[1]):
        for x in range(im.size[0]):
            r, g, b = px[x, y]
            if abs(r) < 25 and abs(g - 120) < 30 and abs(b - 215) < 30:
                n += 1
    return n


def click_tab(st, idx):
    tab = u.GetDlgItem(st, ID_SET_TAB)
    lp = (15 << 16) | (idx * 80 + 40)
    u.PostMessageW(tab, 0x0201, 1, lp)
    u.PostMessageW(tab, 0x0202, 0, lp)


def force_foreground(h):
    fg = u.GetForegroundWindow()
    if fg == h:
        return True
    t1 = u.GetWindowThreadProcessId(fg, None)
    t2 = u.GetWindowThreadProcessId(h, None)
    u.AttachThreadInput(t1, t2, True)
    u.ShowWindow(h, 5)
    u.SetForegroundWindow(h)
    u.BringWindowToTop(h)
    u.AttachThreadInput(t1, t2, False)
    time.sleep(0.15)
    return u.GetForegroundWindow() == h


def menu_find_id(hmenu, want, depth=0):
    if not hmenu or depth > 4:
        return False
    n = u.GetMenuItemCount(hmenu)
    for i in range(n):
        mid = u.GetMenuItemID(hmenu, i)
        if mid == -1 or mid == 0xFFFFFFFF:      # popup: look inside
            if menu_find_id(u.GetSubMenu(hmenu, i), want, depth + 1):
                return True
        elif mid == want:
            return True
    return False


def menu_checked(main, item_id):
    """Check mark of a menu item anywhere in the main menu."""
    def walk(hmenu, depth=0):
        if not hmenu or depth > 4:
            return None
        n = u.GetMenuItemCount(hmenu)
        for i in range(n):
            mid = u.GetMenuItemID(hmenu, i)
            if mid == -1 or mid == 0xFFFFFFFF:
                r = walk(u.GetSubMenu(hmenu, i), depth + 1)
                if r is not None:
                    return r
            elif mid == item_id:
                return (u.GetMenuState(hmenu, item_id, 0) & 0x0008) != 0   # MF_CHECKED
        return None
    return walk(u.GetMenu(main))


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


def start_client(extra_ini=""):
    global client
    with open(os.path.join(RUN, "noconnect.ini"), "w", newline="\r\n") as f:
        f.write("host=127.0.0.1\nport=1\nsound=0\nlang=ru\nhints=1\n" + extra_ini)
    for name in ("noconnect.log", "noconnect-history.log"):
        try:
            os.remove(os.path.join(RUN, name))
        except OSError:
            pass
    client = subprocess.Popen([os.path.join(RUN, "noconnect.exe"), "--allow-multi"], cwd=RUN)
    log = os.path.join(RUN, "noconnect.log")
    if not wait_for(lambda: "init: main window created" in read_text(log), 20):
        return None, log
    return find_window("MeshCoreMainW", client.pid), log


def open_settings(main, log, mark=0):
    u.PostMessageW(main, WM_COMMAND, ID_SET_OPEN, 0)
    st = 0
    for _ in range(80):
        st = find_window("MeshCoreSettingsW", client.pid)
        if st:
            break
        time.sleep(0.15)
    if st:
        wait_for(lambda: "settings: window opened" in read_text(log)[mark:], 3)
        time.sleep(0.3)
    return st


def main():
    global mock
    if not os.path.exists(EXE):
        print("no noconnect.exe - build it first")
        return 2
    shutil.rmtree(RUN, ignore_errors=True)
    os.makedirs(RUN)
    shutil.copy2(EXE, os.path.join(RUN, "noconnect.exe"))
    ok = True
    try:
        # ================= phase 1: no link =================
        print("phase 1: local prefs, states, hotkeys, wheel, resize (no link)")
        main_w, log = start_client("saved=Alpha|192.0.2.10|59999\nsaved=Beta|192.0.2.11|59998\n")
        ok &= check("P1: client starts", bool(main_w))
        if not main_w:
            return 1
        st = open_settings(main_w, log)
        ok &= check("P1: settings opens", bool(st))
        if not st:
            return 1
        cw, ch = client_size(st)
        style = u.GetWindowLongW(st, -16) & 0xFFFFFFFF
        ok &= check("P1: page is 580 wide, tall enough for the design", cw == 580 and ch >= 600,
                    "%dx%d" % (cw, ch))
        ok &= check("P1: resizable frame, no maximize box",
                    (style & 0x00040000) != 0 and (style & 0x00010000) == 0, hex(style))

        oktips = all(("tip: id=%d ok" % i) in read_text(log)
                     for i in (1161, 1162, 1163, 1164, 1165))
        ok &= check("P1: new controls have hover hints registered", oktips)

        # --- View tab: client-only prefs apply at once
        cb_n = u.GetDlgItem(st, ID_SET_NOTIFY)
        cb_cf = u.GetDlgItem(st, ID_SET_CHATFONT)
        cb_kf = u.GetDlgItem(st, ID_SET_CHANFONT)
        chk = u.GetDlgItem(st, ID_SET_AUTOBACKUP)
        hint = u.GetDlgItem(st, ID_SET_CLIENT_HINT)
        ok &= check("P1: View has notify/sliders/backup controls",
                    all((cb_n, cb_cf, cb_kf, chk)) and
                    u.SendMessageW(cb_n, CB_GETCOUNT, 0, 0) == 2 and
                    class_name(cb_cf) == "msctls_trackbar32" and
                    class_name(cb_kf) == "msctls_trackbar32" and
                    (u.SendMessageW(cb_cf, TBM_GETPOS, 0, 0) or 0) == 0 and
                    (u.SendMessageW(cb_kf, TBM_GETPOS, 0, 0) or 0) == 0 and
                    text_of(u.GetDlgItem(st, 1230)) == "\u041c\u0435\u043b\u043a\u0438\u0439",
                    "cf=%s kf=%s pos=%s/%s label=%r" % (
                        class_name(cb_cf), class_name(cb_kf),
                        u.SendMessageW(cb_cf, TBM_GETPOS, 0, 0),
                        u.SendMessageW(cb_kf, TBM_GETPOS, 0, 0),
                        text_of(u.GetDlgItem(st, 1230))))
        # notifications: toggle to the other mode
        cur = u.SendMessageW(cb_n, CB_GETCURSEL, 0, 0)
        tgt = 1 - int(cur)
        u.SendMessageW(cb_n, CB_SETCURSEL, tgt, 0)
        mark = len(read_text(log))
        u.PostMessageW(st, WM_COMMAND, (CBN_SELCHANGE << 16) | ID_SET_NOTIFY, cb_n)
        ok &= check("P1: notify combo applies", wait_for(
            lambda: "notify: mode=%d (settings combo)" % tgt in read_text(log)[mark:], 3),
            "tgt=%d" % tgt)
        ok &= check("P1: notify saved to ini", wait_for(
            lambda: ("notify=%d" % tgt) in read_text(os.path.join(RUN, "noconnect.ini")), 2))
        ok &= check("P1: main menu notify check follows", wait_for(
            lambda: menu_checked(main_w, 926 if tgt == 1 else 925) is True, 2),
            "sound=%s visual=%s" % (menu_checked(main_w, 925), menu_checked(main_w, 926)))
        ok &= check("P1: View hint flashes applied", text_of(hint) == HINT_APPLIED, text_of(hint))
        ok &= check("P1: hint returns to the help line", wait_for(
            lambda: text_of(hint) != HINT_APPLIED and len(text_of(hint)) > 20, 4))
        # chat font slider
        u.SendMessageW(cb_cf, TBM_SETPOS, 1, 2)
        mark = len(read_text(log))
        u.PostMessageW(st, WM_HSCROLL, 0, cb_cf)
        ok &= check("P1: chat font slider applies", wait_for(
            lambda: "font: chat step 2 (settings slider)" in read_text(log)[mark:], 3))
        ok &= check("P1: chat font saved", wait_for(
            lambda: "chatfont=2" in read_text(os.path.join(RUN, "noconnect.ini")), 2))
        ok &= check("P1: chat font value label follows", wait_for(
            lambda: text_of(u.GetDlgItem(st, 1230)) == "\u041a\u0440\u0443\u043f\u043d\u044b\u0439", 2),
            text_of(u.GetDlgItem(st, 1230)))
        u.SendMessageW(cb_cf, TBM_SETPOS, 1, 0)
        mark = len(read_text(log))
        u.PostMessageW(st, WM_HSCROLL, 0, cb_cf)
        ok &= check("P1: chat font slider back to small", wait_for(
            lambda: "font: chat step 0 (settings slider)" in read_text(log)[mark:] and
                    text_of(u.GetDlgItem(st, 1230)) == "\u041c\u0435\u043b\u043a\u0438\u0439", 3))
        # channel font slider
        u.SendMessageW(cb_kf, TBM_SETPOS, 1, 1)
        mark = len(read_text(log))
        u.PostMessageW(st, WM_HSCROLL, 0, cb_kf)
        ok &= check("P1: channel font slider applies", wait_for(
            lambda: "font: channel step 1 (settings slider)" in read_text(log)[mark:], 3))
        ok &= check("P1: channel font saved", wait_for(
            lambda: "chanfont=1" in read_text(os.path.join(RUN, "noconnect.ini")), 2))
        ok &= check("P1: channel font value label follows", wait_for(
            lambda: text_of(u.GetDlgItem(st, 1231)) == "\u0421\u0440\u0435\u0434\u043d\u0438\u0439", 2),
            text_of(u.GetDlgItem(st, 1231)))
        u.SendMessageW(cb_kf, TBM_SETPOS, 1, 0)
        mark = len(read_text(log))
        u.PostMessageW(st, WM_HSCROLL, 0, cb_kf)
        wait_for(lambda: "font: channel step 0 (settings slider)" in read_text(log)[mark:], 3)
        # daily backup
        was = u.SendMessageW(chk, BM_GETCHECK, 0, 0) == 1
        u.SendMessageW(chk, BM_CLICK, 0, 0)
        want_ab = 0 if was else 1
        ok &= check("P1: backup tick applies", wait_for(
            lambda: "backup: daily copy %s (settings)" % ("on" if want_ab else "off")
            in read_text(log)[mark:], 3))
        ok &= check("P1: backup saved", wait_for(
            lambda: ("autobackup=%d" % want_ab) in read_text(os.path.join(RUN, "noconnect.ini")), 2))
        ok &= check("P1: main menu backup check follows", wait_for(
            lambda: menu_checked(main_w, 1307) == bool(want_ab), 2),
            str(menu_checked(main_w, 1307)))
        u.SendMessageW(chk, BM_CLICK, 0, 0)       # put it back
        wait_for(lambda: ("autobackup=%d" % (1 - want_ab)) in
                 read_text(os.path.join(RUN, "noconnect.ini")), 2)

        # --- transport rows follow the checkboxes
        usecom = u.GetDlgItem(st, ID_SET_USECOM)
        com = u.GetDlgItem(st, ID_SET_COM)
        host = u.GetDlgItem(st, ID_SET_HOST)
        ok &= check("P1: COM combo greyed while TCP is on",
                    not u.IsWindowEnabled(com) and u.IsWindowEnabled(host))
        u.SendMessageW(usecom, BM_CLICK, 0, 0)
        ok &= check("P1: ticking COM enables the COM combo", wait_for(
            lambda: bool(u.IsWindowEnabled(com)) and not u.IsWindowEnabled(host), 2))
        u.SendMessageW(usecom, BM_CLICK, 0, 0)
        ok &= check("P1: unticking COM returns to TCP fields", wait_for(
            lambda: (not u.IsWindowEnabled(com)) and bool(u.IsWindowEnabled(host)), 2))

        # --- hub page: empty list placeholder and greyed buttons
        click_tab(st, 3)
        ok &= check("P1: Hub tab opens", wait_for(lambda: "settings: tab 3" in read_text(log), 3))
        lbh = u.GetDlgItem(st, ID_SET_HUB_LIST)
        n = u.SendMessageW(lbh, LB_GETCOUNT, 0, 0)
        ok &= check("P1: empty hub list has one hint row",
                    n == 1 and list_row(lbh, 0).startswith(NO_NODES), "%s rows=%s" % (list_row(lbh, 0), n))
        ok &= check("P1: hub Save/Del/Up greyed with no node selected",
                    not u.IsWindowEnabled(u.GetDlgItem(st, ID_SET_HUB_SAVE)) and
                    not u.IsWindowEnabled(u.GetDlgItem(st, ID_SET_HUB_DEL)) and
                    not u.IsWindowEnabled(u.GetDlgItem(st, ID_SET_HUB_UP)))

        # --- Connection tab: Enter in an edit presses Apply; footer says applied
        click_tab(st, 1)
        ok &= check("P1: Connection tab opens", wait_for(
            lambda: "settings: tab 1" in read_text(log), 3))
        time.sleep(0.3)
        scope_c = u.GetDlgItem(st, ID_SET_SCOPE)
        com_c = u.GetDlgItem(st, ID_SET_COM)
        ok &= check("P1: no stray text selection in scope/COM combos", wait_for(
            lambda: highlight_pixels(scope_c) == 0 and highlight_pixels(com_c) == 0, 3),
            "scope=%d com=%d" % (highlight_pixels(scope_c), highlight_pixels(com_c)))
        click_tab(st, 0)
        wait_for(lambda: "settings: tab 0" in read_text(log), 3)
        time.sleep(0.2)
        click_tab(st, 1)
        wait_for(lambda: "settings: tab 1" in read_text(log), 3)
        time.sleep(0.3)
        ok &= check("P1: ... and none after leaving and coming back", wait_for(
            lambda: highlight_pixels(scope_c) == 0 and highlight_pixels(com_c) == 0, 3),
            "scope=%d com=%d" % (highlight_pixels(scope_c), highlight_pixels(com_c)))
        ap = u.GetDlgItem(st, ID_SET_APPLY_ALL)
        ok &= check("P1: Apply is offered on Connection without a link",
                    bool(u.IsWindowVisible(ap)) and bool(u.IsWindowEnabled(ap)) and
                    text_of(ap) == BTN_APPLY, text_of(ap))
        # --- right click on a node row opens the popup menu; Enter picks "Switch"
        lbk = u.GetDlgItem(st, ID_SET_KNOWN_LIST)
        ok &= check("P1: saved profiles are listed on Connection",
                    u.SendMessageW(lbk, LB_GETCOUNT, 0, 0) == 2 and
                    "Alpha" in list_row(lbk, 0), list_row(lbk, 0))
        force_foreground(st)
        time.sleep(0.25)
        pt = w.POINT(40, 8)
        u.ClientToScreen(lbk, ctypes.byref(pt))
        u.SetCursorPos(pt.x, pt.y)
        time.sleep(0.12)
        u.mouse_event(0x0008, 0, 0, 0, 0)          # RIGHTDOWN
        time.sleep(0.06)
        u.mouse_event(0x0010, 0, 0, 0, 0)          # RIGHTUP
        menu = 0
        for _ in range(30):
            menu = find_window("#32768", client.pid)
            if menu:
                break
            time.sleep(0.1)
        ok &= check("P1: right click on a node row opens the menu", bool(menu) and
                    (u.SendMessageW(lbk, LB_GETCURSEL, 0, 0) or 0) == 0, "menu=%s" % menu)
        mark = len(read_text(log))
        if menu:
            u.keybd_event(0x28, 0, 0, 0)           # VK_DOWN
            time.sleep(0.1)
            u.keybd_event(0x28, 0, 2, 0)
            time.sleep(0.15)
            u.keybd_event(0x0D, 0, 0, 0)           # VK_RETURN: first item "?????????????"
            time.sleep(0.06)
            u.keybd_event(0x0D, 0, 2, 0)
        ok &= check("P1: menu Switch picks the clicked row", wait_for(
            lambda: "settings: quick switch to saved profile 0 'Alpha'" in read_text(log)[mark:], 4))
        ok &= check("P1: the menu closes after the choice", wait_for(
            lambda: find_window("#32768", client.pid) == 0, 3))
        ok &= check("P1: the list marks the switched row *", wait_for(
            lambda: list_row(lbk, 0).startswith("*") and "Alpha" in list_row(lbk, 0), 3),
            list_row(lbk, 0))

        mark = len(read_text(log))
        u.PostMessageW(host, WM_KEYDOWN, 0x0D, 0)
        ok &= check("P1: Enter in an edit presses Apply", wait_for(
            lambda: "settings: connection unchanged" in read_text(log)[mark:], 4))
        ok &= check("P1: footer says applied", wait_for(lambda: text_of(ap) == HINT_APPLIED, 2),
                    text_of(ap))
        ok &= check("P1: footer returns to Apply", wait_for(lambda: text_of(ap) == BTN_APPLY, 4),
                    text_of(ap))

        # --- greyed actions on Node and Policies without a link
        click_tab(st, 2)
        wait_for(lambda: "settings: tab 2" in read_text(log), 3)
        ok &= check("P1: no link greys radio read / revert / wifi read / Apply",
                    not u.IsWindowEnabled(u.GetDlgItem(st, ID_SET_RADIO_READ)) and
                    not u.IsWindowEnabled(u.GetDlgItem(st, ID_SET_RADIO_REVERT)) and
                    not u.IsWindowEnabled(u.GetDlgItem(st, ID_SET_WIFI_READ)) and
                    not u.IsWindowEnabled(ap))
        click_tab(st, 4)
        wait_for(lambda: "settings: tab 4" in read_text(log), 3)
        ok &= check("P1: no link greys Apply on Policies too", not u.IsWindowEnabled(ap))

        # --- hotkeys: Ctrl+1..7, Ctrl+Tab, Ctrl+Shift+Tab (real keys on the foreground dialog)
        edit = u.GetDlgItem(st, ID_SET_HOST)
        force_foreground(st)
        cur_tid = ctypes.windll.kernel32.GetCurrentThreadId()

        def set_focus(h):
            fg = u.GetForegroundWindow()
            tgt = u.GetWindowThreadProcessId(h, None)
            fgt = u.GetWindowThreadProcessId(fg, None) if fg else 0
            u.AttachThreadInput(cur_tid, tgt, True)
            if fgt and fgt != tgt:
                u.AttachThreadInput(cur_tid, fgt, True)
            u.SetFocus(h)
            got = u.GetFocus()
            if fgt and fgt != tgt:
                u.AttachThreadInput(cur_tid, fgt, False)
            u.AttachThreadInput(cur_tid, tgt, False)
            return got == h

        focused = set_focus(edit)
        ok &= check("P1: a field of the dialog can take focus", focused, str(focused))

        def hotkey(mods, vk):
            for m in mods:
                u.keybd_event(m, 0, 0, 0)
            time.sleep(0.12)
            u.keybd_event(vk, 0, 0, 0)
            time.sleep(0.08)
            u.keybd_event(vk, 0, 2, 0)
            time.sleep(0.06)
            for m in reversed(mods):
                u.keybd_event(m, 0, 2, 0)
            time.sleep(0.2)

        mark = len(read_text(log))
        hotkey([0x11], 0x32)                # Ctrl+2 -> Connection (Ctrl+1 is View)
        ok &= check("P1: Ctrl+2 goes to the Connection tab", wait_for(
            lambda: "settings: tab 1" in read_text(log)[mark:], 3))
        mark = len(read_text(log))
        hotkey([0x11], 0x09)                # Ctrl+Tab -> Node
        ok &= check("P1: Ctrl+Tab goes to the next tab", wait_for(
            lambda: "settings: tab 2" in read_text(log)[mark:], 3))
        mark = len(read_text(log))
        hotkey([0x11, 0x10], 0x09)          # Ctrl+Shift+Tab -> Connection
        ok &= check("P1: Ctrl+Shift+Tab goes back", wait_for(
            lambda: "settings: tab 1" in read_text(log)[mark:], 3))
        mark = len(read_text(log))
        hotkey([0x11], 0x31)                # Ctrl+1 -> View
        ok &= check("P1: Ctrl+1 goes to the View tab", wait_for(
            lambda: "settings: tab 0" in read_text(log)[mark:], 3))

        # --- wheel forwarding: closed combo scrolls the page, open drop-down does not
        click_tab(st, 2)
        wait_for(lambda: "settings: tab 2" in read_text(log), 3)
        time.sleep(0.2)
        u.SendMessageW(st, WM_VSCROLL, SB_TOP, 0)
        rep = u.GetDlgItem(st, ID_SET_RADIO_REPEAT)
        b0 = rect_of(rep)[1]
        combo = u.GetDlgItem(st, ID_SET_HASHMODE)
        u.SendMessageW(combo, WM_MOUSEWHEEL, ((-120) & 0xFFFF) << 16, 0)
        ok &= check("P1: wheel over a closed combo scrolls the page", wait_for(
            lambda: rect_of(rep)[1] == b0 - 48, 2), "delta=%d" % (b0 - rect_of(rep)[1]))
        u.SendMessageW(combo, CB_SHOWDROPDOWN, 1, 0)
        time.sleep(0.25)
        dropped = bool(u.SendMessageW(combo, 0x0157, 0, 0))     # CB_GETDROPPEDSTATE
        u.SendMessageW(combo, WM_MOUSEWHEEL, ((-120) & 0xFFFF) << 16, 0)
        time.sleep(0.2)
        ok &= check("P1: an open drop-down keeps the wheel (page stays)", dropped and
                    rect_of(rep)[1] == b0 - 48, "dropped=%s delta=%d" % (dropped, b0 - rect_of(rep)[1]))
        u.SendMessageW(combo, CB_SHOWDROPDOWN, 0, 0)
        time.sleep(0.2)
        u.SendMessageW(rep, WM_MOUSEWHEEL, (120) << 16, 0)
        ok &= check("P1: wheel over a check box scrolls the page back", wait_for(
            lambda: rect_of(rep)[1] == b0, 2), "delta=%d" % (b0 - rect_of(rep)[1]))

        # --- resize: height only, the page keeps its width; the bar returns with height
        wx0, wy0, wx1, wy1 = rect_of(st)
        u.SetWindowPos(st, 0, wx0, wy0, 860, 900, 0x0004 | 0x0010)   # NOZORDER|NOACTIVATE
        time.sleep(0.4)
        wx, wy, wx2, wy2 = rect_of(st)
        cw, ch = client_size(st)
        ok &= check("P1: a wider rect snaps back to the 580 page", cw == 580 and (wx2 - wx) <= 613,
                    "client=%d outer=%d" % (cw, wx2 - wx))
        ok &= check("P1: taller window keeps its height", (wy2 - wy) == 900, "%d" % (wy2 - wy))
        ok &= check("P1: tall enough: the scroll bar is gone",
                    (u.GetWindowLongW(st, -16) & 0x00200000) == 0)
        u.SetWindowPos(st, 0, wx, wy, wx2 - wx, 650, 0x0004 | 0x0010)
        time.sleep(0.4)
        cw, ch = client_size(st)
        ok &= check("P1: shorter again: scroll bar returns, page still 580",
                    cw == 580 and (u.GetWindowLongW(st, -16) & 0x00200000) != 0,
                    "client=%d style=%s" % (cw, hex(u.GetWindowLongW(st, -16) & 0xFFFFFFFF)))

        # --- remember rect and tab in the ini; restore on the next open
        click_tab(st, 6)
        wait_for(lambda: "settings: tab 6" in read_text(log), 3)
        u.SetWindowPos(st, 0, 250, 130, 640, 720, 0x0004 | 0x0010)
        time.sleep(0.4)
        sx, sy, sx2, sy2 = rect_of(st)
        u.PostMessageW(st, WM_CLOSE, 0, 0)
        ok &= check("P1: settings closes", wait_for(
            lambda: find_window("MeshCoreSettingsW", client.pid) == 0, 4))
        ini_txt = read_text(os.path.join(RUN, "noconnect.ini"))
        ok &= check("P1: ini keeps setrect= and settab=",
                    ("setrect=250,130,%d,%d" % (sx2 - sx, sy2 - sy)) in ini_txt and
                    "settab=6" in ini_txt, [l for l in ini_txt.splitlines()
                                            if l.startswith(("setrect", "settab"))])
        mark = len(read_text(log))
        st = open_settings(main_w, log, mark)
        rx, ry, rx2, ry2 = rect_of(st) if st else (0, 0, 0, 0)
        cw, ch = client_size(st) if st else (0, 0)
        ok &= check("P1: reopened on the saved tab and rect",
                    bool(st) and "settings: window opened (tab 6)" in read_text(log)[mark:] and
                    (rx, ry, rx2 - rx, ry2 - ry) == (sx, sy, sx2 - sx, sy2 - sy) and cw == 580,
                    "rect=%s want=%s cw=%d" % ((rx, ry, rx2 - rx, ry2 - ry),
                                               (sx, sy, sx2 - sx, sy2 - sy), cw))
        u.PostMessageW(st, WM_CLOSE, 0, 0)
        wait_for(lambda: find_window("MeshCoreSettingsW", client.pid) == 0, 4)
        kill_client()

        # --- a tiny off-screen rect from the ini is clamped onto the work area
        wa = w.RECT()
        u.SystemParametersInfoW(0x0030, 0, ctypes.byref(wa), 0)     # SPI_GETWORKAREA
        main_w, log = start_client("setrect=-5000,-5000,50,50\nsettab=2\n")
        ok &= check("P1: client starts with a bad saved rect", bool(main_w))
        st = open_settings(main_w, log) if main_w else 0
        ok &= check("P1: opens on the saved tab 2", bool(st) and
                    "settings: window opened (tab 2)" in read_text(log))
        if st:
            rx, ry, rx2, ry2 = rect_of(st)
            cw, ch = client_size(st)
            ok &= check("P1: tiny rect grows to the minimum height", ch >= 360 and ch <= 480,
                        "client=%d" % ch)
            ok &= check("P1: off-screen rect lands inside the work area",
                        rx >= wa.left and ry >= wa.top and rx2 <= wa.right and ry2 <= wa.bottom,
                        "rect=%s wa=%s" % ((rx, ry, rx2, ry2), (wa.left, wa.top, wa.right, wa.bottom)))
            ok &= check("P1: clamped window keeps the 580 page", cw == 580, "cw=%d" % cw)
            u.PostMessageW(st, WM_CLOSE, 0, 0)
            wait_for(lambda: find_window("MeshCoreSettingsW", client.pid) == 0, 4)
        kill_client()

        # ================= phase 2: against the mock node =================
        print("phase 2: channels validation/reveal, node list rename/forget (mock link)")
        mock = subprocess.Popen([sys.executable, "-u", os.path.join(HERE, "mock_companion.py"),
                                 "--port", str(PORT)],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(0.8)
        with open(os.path.join(RUN, "noconnect.ini"), "w", newline="\r\n") as f:
            f.write("host=127.0.0.1\nport=%d\nsound=0\nlang=ru\nhints=1\n"
                    "saved=Alpha|192.0.2.10|59999\nsaved=Beta|192.0.2.11|59998\n" % PORT)
        for name in ("noconnect.log", "noconnect-history.log"):
            try:
                os.remove(os.path.join(RUN, name))
            except OSError:
                pass
        global_client = subprocess.Popen([os.path.join(RUN, "noconnect.exe"), "--allow-multi"],
                                         cwd=RUN)
        globals()["client"] = global_client
        log = os.path.join(RUN, "noconnect.log")
        ok &= check("P2: client handshakes with the mock", wait_for(
            lambda: "handshake ok" in read_text(log), 20))
        main_w = find_window("MeshCoreMainW", global_client.pid)
        st = open_settings(main_w, log)
        ok &= check("P2: settings opens", bool(st))
        if st:
            # --- channel editor on the Channels tab
            click_tab(st, 6)
            wait_for(lambda: "settings: tab 6" in read_text(log), 3)
            lbc = u.GetDlgItem(st, ID_SET_CH_LIST)
            ok &= check("P2: channels listed from the node", wait_for(
                lambda: "mock" in list_row(lbc, 0), 8), list_row(lbc, 0))
            name_e = u.GetDlgItem(st, ID_SET_CH_NAME)
            sec_e = u.GetDlgItem(st, ID_SET_CH_SECRET)
            save_b = u.GetDlgItem(st, ID_SET_CH_SAVE)
            del_b = u.GetDlgItem(st, ID_SET_CH_DEL)
            ref_b = u.GetDlgItem(st, ID_SET_CH_REFRESH)
            show_b = u.GetDlgItem(st, ID_SET_CH_SHOW)
            u.SendMessageW(lbc, LB_SETCURSEL, 0, 0)
            u.PostMessageW(st, WM_COMMAND, (LBN_SELCHANGE << 16) | ID_SET_CH_LIST, lbc)
            time.sleep(0.3)
            sec_len = u.SendMessageW(sec_e, WM_GETTEXTLENGTH, 0, 0) or 0
            ok &= check("P2: slot 0 loaded (name and masked secret)",
                        text_of(name_e) == "mock" and sec_len == 32 and
                        (u.SendMessageW(sec_e, EM_GETPASSWORDCHAR, 0, 0) or 0) == 0x2A,
                        "name=%r sec=%d chars pwd=%r" % (text_of(name_e), sec_len,
                                                         u.SendMessageW(sec_e, EM_GETPASSWORDCHAR, 0, 0)))
            ok &= check("P2: Save/Delete/Refresh live for a known slot",
                        bool(u.IsWindowEnabled(save_b)) and bool(u.IsWindowEnabled(del_b)) and
                        bool(u.IsWindowEnabled(ref_b)))
            u.SendMessageW(show_b, BM_CLICK, 0, 0)
            ok &= check("P2: show box reveals the secret",
                        wait_for(lambda: (u.SendMessageW(sec_e, EM_GETPASSWORDCHAR, 0, 0) or 0) == 0, 2))
            u.SendMessageW(show_b, BM_CLICK, 0, 0)
            ok &= check("P2: unticking hides the secret again",
                        wait_for(lambda: (u.SendMessageW(sec_e, EM_GETPASSWORDCHAR, 0, 0) or 0) == 0x2A, 2))
            set_text(name_e, "")
            ok &= check("P2: empty name greys Save", wait_for(
                lambda: not u.IsWindowEnabled(save_b), 2))
            set_text(name_e, "abc")
            ok &= check("P2: a name with the saved secret enables Save", wait_for(
                lambda: bool(u.IsWindowEnabled(save_b)), 2))
            set_text(sec_e, "xyz")
            ok &= check("P2: a malformed secret greys Save", wait_for(
                lambda: not u.IsWindowEnabled(save_b), 2))
            set_text(sec_e, "Aa" * 16)
            ok &= check("P2: 32 hex chars enable Save again", wait_for(
                lambda: bool(u.IsWindowEnabled(save_b)), 2))
            set_text(name_e, "   ")
            ok &= check("P2: spaces-only name greys Save", wait_for(
                lambda: not u.IsWindowEnabled(save_b), 2))
            u.SendMessageW(lbc, LB_SETCURSEL, 1, 0)
            u.PostMessageW(st, WM_COMMAND, (LBN_SELCHANGE << 16) | ID_SET_CH_LIST, lbc)
            ok &= check("P2: an empty slot greys Save and Delete", wait_for(
                lambda: (not u.IsWindowEnabled(save_b)) and (not u.IsWindowEnabled(del_b)), 2))
            ok &= check("P2: the secret field stays masked on the new slot",
                        (u.SendMessageW(sec_e, EM_GETPASSWORDCHAR, 0, 0) or 0) == 0x2A)

            # --- node list: rename and forget a saved profile
            click_tab(st, 1)
            wait_for(lambda: "settings: tab 1" in read_text(log), 3)
            time.sleep(0.2)
            lbk = u.GetDlgItem(st, ID_SET_KNOWN_LIST)
            n = u.SendMessageW(lbk, LB_GETCOUNT, 0, 0)
            ok &= check("P2: saved profiles listed", n == 2 and "Alpha" in list_row(lbk, 0) and
                        "Beta" in list_row(lbk, 1), [list_row(lbk, 0), list_row(lbk, 1)])
            u.SendMessageW(lbk, LB_SETCURSEL, 0, 0)
            mark = len(read_text(log))
            u.PostMessageW(st, WM_COMMAND, ID_SET_KNOWN_RENAME, 0)
            dlg = 0
            for _ in range(60):
                dlg = find_window("MeshCoreMsgBoxW", global_client.pid)
                if dlg:
                    break
                time.sleep(0.1)
            ed = u.GetDlgItem(dlg, 1) if dlg else 0
            ok &= check("P2: rename opens the input box with the old name",
                        bool(dlg) and bool(ed) and text_of(ed) == "Alpha",
                        text_of(ed) if ed else "no box")
            if dlg and ed:
                set_text(ed, "Gamma")
                u.PostMessageW(dlg, WM_COMMAND, ID_MB_OK, 0)
            ok &= check("P2: rename logged", wait_for(
                lambda: "settings: profile 'Alpha' renamed to 'Gamma'" in read_text(log)[mark:], 4))
            ok &= check("P2: ini has the new name", wait_for(
                lambda: "saved=Gamma|192.0.2.10|59999" in read_text(
                    os.path.join(RUN, "noconnect.ini")) and
                "saved=Alpha|" not in read_text(os.path.join(RUN, "noconnect.ini")), 2))
            ok &= check("P2: list shows the new name", wait_for(
                lambda: "Gamma" in list_row(lbk, 0), 2), list_row(lbk, 0))

            # empty name: refused, a notice explains, the name stays
            u.SendMessageW(lbk, LB_SETCURSEL, 0, 0)
            mark = len(read_text(log))
            u.PostMessageW(st, WM_COMMAND, ID_SET_KNOWN_RENAME, 0)
            dlg = 0
            for _ in range(60):
                dlg = find_window("MeshCoreMsgBoxW", global_client.pid)
                if dlg:
                    break
                time.sleep(0.1)
            if dlg:
                ed = u.GetDlgItem(dlg, 1)
                set_text(ed, "   ")
                u.PostMessageW(dlg, WM_COMMAND, ID_MB_OK, 0)
            ok &= check("P2: empty name is not saved", wait_for(
                lambda: "settings: rename: empty name not saved" in read_text(log)[mark:], 4))
            note = 0
            for _ in range(40):
                note = find_window("MeshCoreMsgBoxW", global_client.pid)
                if note:
                    break
                time.sleep(0.1)
            ok &= check("P2: a notice box explains the empty name", bool(note))
            if note:
                u.PostMessageW(note, WM_COMMAND, ID_MB_OK, 0)
            time.sleep(0.4)
            ok &= check("P2: the name is still Gamma",
                        "Gamma" in list_row(lbk, 0) and
                        "saved=Gamma|192.0.2.10|59999" in read_text(
                            os.path.join(RUN, "noconnect.ini")))

            # forget Beta: asks first, then removes it from the list and the ini
            u.SendMessageW(lbk, LB_SETCURSEL, 1, 0)
            mark = len(read_text(log))
            u.PostMessageW(st, WM_COMMAND, ID_SET_KNOWN_FORGET, 0)
            dlg = 0
            for _ in range(60):
                dlg = find_window("MeshCoreMsgBoxW", global_client.pid)
                if dlg:
                    break
                time.sleep(0.1)
            ok &= check("P2: forget asks first", bool(dlg))
            if dlg:
                u.PostMessageW(dlg, WM_COMMAND, ID_MB_OK, 0)
            ok &= check("P2: forget logged", wait_for(
                lambda: "settings: saved profile 'Beta' forgotten" in read_text(log)[mark:], 4))
            ok &= check("P2: ini drops the forgotten profile", wait_for(
                lambda: "saved=Beta|" not in read_text(os.path.join(RUN, "noconnect.ini")) and
                "saved=Gamma|" in read_text(os.path.join(RUN, "noconnect.ini")), 2))
            ok &= check("P2: list now has one row", wait_for(
                lambda: u.SendMessageW(lbk, LB_GETCOUNT, 0, 0) == 1 and
                "Gamma" in list_row(lbk, 0), 2),
                "%d rows" % u.SendMessageW(lbk, LB_GETCOUNT, 0, 0))

            # with a link the Node page's Apply is live again
            click_tab(st, 2)
            wait_for(lambda: "settings: tab 2" in read_text(log), 3)
            time.sleep(0.2)
            ok &= check("P2: with a link Apply and reads are live",
                        bool(u.IsWindowEnabled(u.GetDlgItem(st, ID_SET_APPLY_ALL))) and
                        bool(u.IsWindowEnabled(u.GetDlgItem(st, ID_SET_RADIO_READ))) and
                        bool(u.IsWindowEnabled(u.GetDlgItem(st, ID_SET_WIFI_READ))) and
                        not u.IsWindowEnabled(u.GetDlgItem(st, ID_SET_RADIO_REVERT)))
            u.PostMessageW(st, WM_CLOSE, 0, 0)
            wait_for(lambda: find_window("MeshCoreSettingsW", global_client.pid) == 0, 4)
        kill_client()
    finally:
        try:
            kill_client()
        except Exception:
            pass
        if mock is not None:
            mock.terminate()
    print("\nchecks=%d passed=%d" % (len(results), sum(results)))
    print("ok=%d" % (1 if results and all(results) else 0))
    return 0 if results and all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
