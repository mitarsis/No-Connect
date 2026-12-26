# -*- coding: utf-8 -*-
"""Contacts pane tool layout: font size and notification sound sit right of the
recent-message combo in the top row, then copy/clear/search follow about one button
gap (~28 px) right of sound; the input spans the full width up to the list/card edge,
Send and the "more" arrow sit under it in the bottom row (arrow left of Send), and the
composer helpers (smiley, attach, share-position) are at the left of that row; the font
button also sizes the input text; the position button appends the own position from
the composer (not sent).

    python dev/harness/pane_tools_probe.py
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
RUN = os.path.join(HERE, "run-pane-tools")

u = ctypes.windll.user32
k = ctypes.windll.kernel32
u.OpenClipboard.argtypes = [w.HWND]
u.GetClipboardData.restype = w.HANDLE
k.GlobalLock.argtypes = [w.HGLOBAL]
k.GlobalLock.restype = ctypes.c_void_p
k.GlobalUnlock.argtypes = [w.HGLOBAL]
WM_COMMAND = 0x0111
WM_SETTEXT = 0x000C
WM_GETTEXT = 0x000D
WM_GETTEXTLENGTH = 0x000E
WM_KEYDOWN = 0x0100
VK_UP = 0x26
ID_PANE_IN = 981
ID_PANE_SEND = 982
ID_PANE_SMILE = 984
ID_PANE_FONT = 985
ID_PANE_COPY = 986
ID_PANE_CLEAR = 987
ID_PANE_LOG = 988
ID_PANE_ARROW = 990
ID_PANE_HIST = 1326
ID_PANE_ATTACH = 1106
ID_PANE_FIND_BTN = 1314
ID_PANE_POS = 1328
ID_PANE_SOUND = 1352
ID_IN_COUNT = 998
ID_TRAY_EXIT = 934
CBN_DROPDOWN = 7
CBN_SELCHANGE = 1
CB_GETCOUNT = 0x0146
CB_GETLBTEXT = 0x0148
CB_SETCURSEL = 0x014E

SendMessageW = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, w.HWND, ctypes.c_uint, w.WPARAM, w.LPARAM)(
    ("SendMessageW", ctypes.windll.user32))
gdi = ctypes.windll.gdi32


def font_height(h):
    """lfHeight of the HFONT currently set on a control (negative px)."""
    hf = SendMessageW(h, 0x0031, 0, 0)      # WM_GETFONT
    if not hf:
        return 0
    buf = ctypes.create_string_buffer(92)   # LOGFONTW, lfHeight is the first LONG
    gdi.GetObjectW.argtypes = [w.HGDIOBJ, ctypes.c_int, ctypes.c_void_p]
    gdi.GetObjectW.restype = ctypes.c_int
    if not gdi.GetObjectW(w.HGDIOBJ(hf), 92, buf):
        return 0
    return ctypes.c_long.from_buffer(buf).value


results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print("  %-52s %-6s %s" % (name, "ok" if ok else "FAIL", detail))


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


def find_visible_log(root):
    """Active pane tab log: tab logs are MeshCoreLog children with no control id."""
    out = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
    def cb(h, l):
        out.append(h)
        return True

    u.EnumChildWindows(root, cb, 0)
    for h in out:
        buf = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(h, buf, 64)
        if buf.value == "MeshCoreLog" and u.IsWindowVisible(h):
            return h
    return 0


def rect_of(h):
    r = w.RECT()
    if not h or not u.GetWindowRect(h, ctypes.byref(r)):
        return None
    return r


def text_of(h):
    if not h:
        return ""
    n = u.SendMessageW(h, WM_GETTEXTLENGTH, 0, 0)
    buf = ctypes.create_unicode_buffer(n + 2)
    u.SendMessageW(h, WM_GETTEXT, n + 1, buf)
    return buf.value


def combo_items(h):
    n = int(u.SendMessageW(h, CB_GETCOUNT, 0, 0))
    out = []
    for i in range(n):
        buf = ctypes.create_unicode_buffer(512)
        u.SendMessageW(h, CB_GETLBTEXT, i, buf)
        out.append(buf.value)
    return out


def clipboard_text():
    if not u.OpenClipboard(0):
        return ""
    try:
        h = u.GetClipboardData(13)          # CF_UNICODETEXT
        if not h:
            return ""
        p = k.GlobalLock(h)
        if not p:
            return ""
        try:
            return ctypes.wstring_at(p)
        finally:
            k.GlobalUnlock(h)
    finally:
        u.CloseClipboard()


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
        f.write("host=127.0.0.1\nport=%d\nsound=0\nlang=ru\npane=1\nchan=0\n"
                "mylat=55755800\nmylon=37617000\n" % port)
    mock = subprocess.Popen([sys.executable, os.path.join(HERE, "mock_companion.py"),
                             "--port", str(port)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(0.6)
    app = subprocess.Popen([os.path.join(RUN, "noconnect.exe"), "--allow-multi",
                            "--open=222222222222"], cwd=RUN)
    log_path = os.path.join(RUN, "noconnect.log")
    try:
        ok = wait_for(lambda: "link: connected" in read_text(log_path), 25)
        ok = ok and wait_for(lambda: "pane: tab opened" in read_text(log_path), 20)
        check("pane tab opened against the mock", ok)
        if not ok:
            return 1
        time.sleep(0.5)
        main_h = winfind.main_window(app.pid)
        inp = find_child_in(main_h, ID_PANE_IN)
        combo = find_child_in(main_h, ID_PANE_HIST)
        check("pane combo and input exist", bool(inp) and bool(combo))
        ri, rc = rect_of(inp), rect_of(combo)
        top_ids = [ID_PANE_FONT, ID_PANE_SOUND]
        trects = [(cid, rect_of(find_child_in(main_h, cid))) for cid in top_ids]
        ok_top = all(r is not None for _, r in trects)
        if ok_top:
            ok_top = (all(r.left >= rc.right + 2 for _, r in trects) and
                      all(abs(r.top - rc.top) <= 4 for _, r in trects) and
                      all(r.bottom <= ri.top for _, r in trects) and
                      trects[0][1].left < trects[1][1].left)
        check("font/sound sit right of the history combo in the top row", ok_top,
              " ".join("%d:%s" % (cid, ("%d,%d" % (r.left, r.top)) if r else "-")
                       for cid, r in trects))
        send = find_child_in(main_h, ID_PANE_SEND)
        rs = rect_of(send)
        arrow = find_child_in(main_h, ID_PANE_ARROW)
        ra = rect_of(arrow)
        ok_in = (rs is not None and ra is not None and
                 abs(ri.right - rs.right) <= 1 and
                 rs.top >= ri.bottom + 2 and ra.top >= ri.bottom + 2)
        check("input spans to the card edge, Send and arrow sit under it", ok_in,
              "input=%d..%d,%d..%d send=%s arrow=%s" %
              (ri.left, ri.right, ri.top, ri.bottom,
               "%d..%d,%d" % (rs.left, rs.right, rs.top) if rs else "-",
               "%d..%d,%d" % (ra.left, ra.right, ra.top) if ra else "-"))
        over_ids = [ID_PANE_COPY, ID_PANE_FIND_BTN, ID_PANE_CLEAR]
        orects = [(cid, rect_of(find_child_in(main_h, cid))) for cid in over_ids]
        ok_over = (ok_top and all(r is not None for _, r in orects))
        gap = 0
        if ok_over:
            gap = orects[0][1].left - trects[1][1].right
            ok_over = (len({r.top for _, r in orects}) == 1 and
                       all(abs(r.top - trects[1][1].top) <= 4 for _, r in orects) and
                       all(r.top <= ri.top for _, r in orects) and
                       all(r.left >= trects[1][1].right + 20 for _, r in orects) and
                       20 <= gap <= 34 and
                       all(orects[i][1].left < orects[i + 1][1].left for i in range(2)))
        check("copy/search/clear sit one-button gap right of sound", ok_over,
              " ".join("%d:%s" % (cid, ("%d,%d" % (r.left, r.top)) if r else "-")
                       for cid, r in orects) +
              (" gap=%d sound_right=%d" % (gap, trects[1][1].right) if ok_top else ""))
        bottom_ids = [ID_PANE_SMILE, ID_PANE_ATTACH, ID_PANE_POS]
        brects = [(cid, rect_of(find_child_in(main_h, cid))) for cid in bottom_ids]
        ok_bot = all(r is not None for _, r in brects)
        if ok_bot:
            ok_bot = (len({r.top for _, r in brects}) == 1 and
                      all(r.top > ri.bottom for _, r in brects) and
                      rs is not None and all(abs(r.top - rs.top) <= 2 for _, r in brects) and
                      all(brects[i][1].left < brects[i + 1][1].left for i in range(2)))
        check("smiley/attach/position sit in the bottom row", ok_bot,
              " ".join("%d:%s" % (cid, ("%d,%d" % (r.left, r.top)) if r else "-")
                       for cid, r in brects))
        cnt_h = find_child_in(u.GetParent(inp), ID_IN_COUNT)
        rcnt = rect_of(cnt_h)
        ok_cnt = (ok_bot and rs is not None and ra is not None and
                  rcnt is not None and bool(u.IsWindowVisible(cnt_h)) and
                  abs(rcnt.top - rs.top) <= 2 and rcnt.right <= ra.left - 2 and
                  rcnt.left >= brects[-1][1].right + 2)
        check("counter sits in the bottom row left of the arrow", ok_cnt,
              "cnt=%s arrow=%s tools_right=%d" %
              ("%d..%d,%d" % (rcnt.left, rcnt.right, rcnt.top) if rcnt else "-",
               "%d" % ra.left if ra else "-", brects[-1][1].right if ok_bot else -1))
        ok_arrow = (ra is not None and rs is not None and
                    abs(ra.top - rs.top) <= 2 and ra.right <= rs.left - 2 and
                    ra.left >= ri.left and ra.top >= ri.bottom + 2)
        check("more arrow sits under the input, left of Send", ok_arrow,
              "arrow=%s send=%s inp_right=%d" %
              ("%d..%d,%d" % (ra.left, ra.right, ra.top) if ra else "-",
               "%d,%d" % (rs.left, rs.top) if rs else "-", ri.right))
        h0 = font_height(inp)
        u.PostMessageW(main_h, WM_COMMAND, ID_PANE_FONT, 0)
        ok_font = wait_for(lambda: font_height(inp) not in (0, h0), 4)
        h1 = font_height(inp)
        check("font button resizes the pane input text",
              ok_font and h0 != 0 and h1 != 0 and abs(h1) > abs(h0),
              "%s -> %s" % (h0, h1))
        u.SendMessageW(inp, 0x000C, 0, ctypes.c_wchar_p(""))
        mark = len(read_text(log_path))
        u.PostMessageW(main_h, WM_COMMAND, ID_PANE_POS, 0)
        ok_pos = wait_for(lambda: "position: inserted into the input" in read_text(log_path)[mark:], 6)
        txt = text_of(inp)
        check("position button appends the position to the composer",
              ok_pos and "55.755800" in txt and "37.617000" in txt, txt[:90])
        mark = len(read_text(log_path))
        u.PostMessageW(main_h, WM_COMMAND, ID_PANE_SOUND, 0)
        ok_snd = wait_for(lambda: "notify: mode=" in read_text(log_path)[mark:] and
                          "(sound button)" in read_text(log_path)[mark:], 6)
        check("sound button toggles notification mode", ok_snd)

        # Send side of the pane mirrors the channel: Send button, history combo,
        # Up recalls, copy to clipboard and local clear of the active log.
        ok_send = True
        for msg in ("pane history one", "pane history two"):
            u.SendMessageW(inp, WM_SETTEXT, 0, ctypes.c_wchar_p(msg))
            mark = len(read_text(log_path))
            u.PostMessageW(main_h, WM_COMMAND, ID_PANE_SEND, 0)
            ok_one = wait_for(
                lambda m=msg, k0=mark: any(
                    "dm -> Mock" in l and l.rstrip().endswith(": %d bytes" % len(m))
                    for l in read_text(log_path)[k0:].splitlines()), 8)
            ok_send = ok_send and ok_one
            time.sleep(0.5)
        check("pane Send sends both DM texts", ok_send,
              "input=%r" % text_of(inp))
        u.SendMessageW(main_h, WM_COMMAND, (CBN_DROPDOWN << 16) | ID_PANE_HIST, combo)
        items = combo_items(combo)
        check("pane combo lists the two sent phrases, newest first",
              items[:2] == ["pane history two", "pane history one"], repr(items[:2]))
        u.SendMessageW(combo, CB_SETCURSEL, 1, 0)
        before = read_text(log_path).count("pane: picked a message from the history list")
        u.SendMessageW(main_h, WM_COMMAND, (CBN_SELCHANGE << 16) | ID_PANE_HIST, combo)
        time.sleep(0.2)
        check("picking an entry fills the pane input",
              text_of(inp) == "pane history one", repr(text_of(inp)))
        check("picking an entry is logged",
              read_text(log_path).count("pane: picked a message from the history list") > before)
        u.SendMessageW(inp, WM_SETTEXT, 0, ctypes.c_wchar_p(""))
        u.SendMessageW(inp, WM_KEYDOWN, VK_UP, 0)
        time.sleep(0.2)
        check("Up arrow recalls the pane history",
              text_of(inp) == "pane history two", repr(text_of(inp)))
        pane_log = find_visible_log(u.GetParent(inp))
        mark = len(read_text(log_path))
        u.PostMessageW(main_h, WM_COMMAND, ID_PANE_COPY, 0)
        wait_for(lambda: "log: copied" in read_text(log_path)[mark:], 6)
        time.sleep(0.2)
        seg = read_text(log_path)[mark:]
        clip = clipboard_text()
        check("pane copy button copies the log, not the map",
              "log: copied" in seg and "map:" not in seg and "pane history one" in clip,
              "clip=%r log=%r" % (clip[:60], seg[:120]))
        before_txt = text_of(pane_log)
        u.PostMessageW(main_h, WM_COMMAND, ID_PANE_CLEAR, 0)
        ok_clear = wait_for(lambda: text_of(pane_log) == "", 4)
        check("pane clear button clears the active tab log",
              bool(before_txt) and ok_clear, "before=%d" % len(before_txt))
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
