# -*- coding: utf-8 -*-
"""Channel history and tool rows: the combo above the channel input lists the recent
messages sent in this channel (picking one puts it back); font size and notification
sound sit right of it in the top row, then copy/clear/find follow about one button gap
(~28 px) right of sound; the input spans the full width up to the list/card edge, Send
and the "more" arrow sit under it in the bottom row (arrow left of Send), the composer
helpers (smiley, position, attach) are at the left of that row, and the font button
also sizes the input text. Also checks the channel "more" menu's clear command.

    python dev/harness/chan_hist_probe.py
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
RUN = os.path.join(HERE, "run-chan-hist")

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
ID_EDIT_INPUT = 911
ID_BTN_SEND = 912
ID_CHAN_HIST = 1327
ID_CHAN_FONT = 1100
ID_CHAN_FIND_BTN = 1324
ID_CHAN_SMILE = 1103
ID_CHAN_ATTACH = 1104
ID_CHAN_POS = 1306
ID_CHAN_ARROW = 1329
ID_CHAN_COPY = 1350
ID_CHAN_CLEAR = 1351
ID_CHAN_SOUND = 1353
ID_IN_COUNT = 998
ID_TAB_MESSAGES = 901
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
    print("  %-50s %-6s %s" % (name, "ok" if ok else "FAIL", detail))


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
        u.PostMessageW(h, WM_COMMAND, 934, 0)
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
        f.write("host=127.0.0.1\nport=%d\nsound=0\nlang=ru\npane=0\nchan=0\n" % port)
    mock = subprocess.Popen([sys.executable, os.path.join(HERE, "mock_companion.py"),
                             "--port", str(port)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(0.6)
    app = subprocess.Popen([os.path.join(RUN, "noconnect.exe"), "--allow-multi"], cwd=RUN)
    log_path = os.path.join(RUN, "noconnect.log")
    try:
        ok = wait_for(lambda: "link: connected" in read_text(log_path), 25)
        ok = ok and wait_for(lambda: "contacts sync done: 3" in read_text(log_path), 20)
        ok = ok and wait_for(lambda: "chan: view #0 'mock'" in read_text(log_path), 15)
        check("client linked, channel view ready", ok)
        if not ok:
            return 1
        main_h = winfind.main_window(app.pid)
        u.PostMessageW(main_h, WM_COMMAND, ID_TAB_MESSAGES, 0)
        time.sleep(0.4)
        inp = find_child_in(main_h, ID_EDIT_INPUT)
        combo = find_child_in(main_h, ID_CHAN_HIST)
        check("channel history combo exists next to the input",
              bool(inp) and bool(combo) and bool(u.IsWindowVisible(combo)))
        if not inp or not combo:
            return 1
        ri, rc = w.RECT(), w.RECT()
        u.GetWindowRect(inp, ctypes.byref(ri))
        u.GetWindowRect(combo, ctypes.byref(rc))
        check("combo sits above the input", rc.top < ri.top and rc.left <= ri.left,
              "combo=%d,%d input=%d,%d" % (rc.left, rc.top, ri.left, ri.top))
        send = find_child_in(main_h, ID_BTN_SEND)
        arrow = find_child_in(main_h, ID_CHAN_ARROW)
        ra, rsnd = w.RECT(), w.RECT()
        ok_sa = (bool(send) and bool(arrow) and
                 u.GetWindowRect(send, ctypes.byref(rsnd)) and
                 u.GetWindowRect(arrow, ctypes.byref(ra)))
        ok_in = (ok_sa and abs(ri.right - rsnd.right) <= 1 and
                 rsnd.top >= ri.bottom + 2 and ra.top >= ri.bottom + 2)
        check("input spans to the card edge, Send and arrow sit under it", ok_in,
              "input=%d..%d,%d..%d send=%s arrow=%s" %
              (ri.left, ri.right, ri.top, ri.bottom,
               "%d..%d,%d" % (rsnd.left, rsnd.right, rsnd.top) if ok_sa else "-",
               "%d..%d,%d" % (ra.left, ra.right, ra.top) if ok_sa else "-"))
        # font and sound moved up beside the combo, on the history row
        top_tools = [(cid, find_child_in(main_h, cid)) for cid in
                     (ID_CHAN_FONT, ID_CHAN_SOUND)]
        trects = [(cid, w.RECT()) for cid, _ in top_tools]
        ok_top = all(h and u.GetWindowRect(h, ctypes.byref(r))
                     for (cid, h), (_, r) in zip(top_tools, trects))
        if ok_top:
            ok_top = (all(r.left >= rc.right + 2 for _, r in trects) and
                      all(abs(r.top - rc.top) <= 4 for _, r in trects) and
                      all(r.bottom <= ri.top for _, r in trects) and
                      trects[0][1].left < trects[1][1].left)
        check("font and sound sit right of the history combo", ok_top,
              " ".join("%d:%s" % (cid, ("%d,%d" % (r.left, r.top)) if r.left else "-")
                       for cid, r in trects))
        # copy/search/clear sit in the top row about one button gap right of sound
        over_tools = [(cid, find_child_in(main_h, cid)) for cid in
                      (ID_CHAN_COPY, ID_CHAN_FIND_BTN, ID_CHAN_CLEAR)]
        orects = [(cid, w.RECT()) for cid, _ in over_tools]
        ok_over = ok_top and all(h and u.GetWindowRect(h, ctypes.byref(r))
                                 for (cid, h), (_, r) in zip(over_tools, orects))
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
              " ".join("%d:%s" % (cid, ("%d,%d" % (r.left, r.top)) if r.left else "-")
                       for cid, r in orects) +
              (" gap=%d sound_right=%d" % (gap, trects[1][1].right) if ok_top else ""))
        # smiley/position/attach moved down to the bottom row under the input
        helpers = [(cid, find_child_in(main_h, cid)) for cid in
                   (ID_CHAN_SMILE, ID_CHAN_POS, ID_CHAN_ATTACH)]
        hrects = [(cid, w.RECT()) for cid, _ in helpers]
        ok_helpers = all(h and u.GetWindowRect(h, ctypes.byref(r))
                         for (cid, h), (_, r) in zip(helpers, hrects))
        if ok_helpers:
            ok_helpers = (len({r.top for _, r in hrects}) == 1 and
                          all(r.top > ri.bottom for _, r in hrects) and
                          ok_sa and all(abs(r.top - rsnd.top) <= 2 for _, r in hrects) and
                          all(hrects[i][1].left < hrects[i + 1][1].left for i in range(2)))
        check("smiley, position and attach sit in the bottom row", ok_helpers,
              " ".join("%d:%s" % (cid, ("%d,%d" % (r.left, r.top)) if r.left else "-")
                       for cid, r in hrects))
        cnt_h = find_child_in(u.GetParent(inp), ID_IN_COUNT)
        rcnt = w.RECT()
        ok_cnt = (ok_helpers and ok_sa and bool(cnt_h) and
                  u.GetWindowRect(cnt_h, ctypes.byref(rcnt)) and
                  bool(u.IsWindowVisible(cnt_h)) and
                  abs(rcnt.top - rsnd.top) <= 2 and rcnt.right <= ra.left - 2 and
                  rcnt.left >= hrects[-1][1].right + 2)
        check("counter sits in the bottom row left of the arrow", ok_cnt,
              "cnt=%s arrow=%s tools_right=%d" %
              ("%d..%d,%d" % (rcnt.left, rcnt.right, rcnt.top) if cnt_h else "-",
               "%d" % ra.left if ok_sa else "-", hrects[-1][1].right if ok_helpers else -1))
        # the "more" arrow sits under the input, left of Send in the bottom row
        ok_arrow = (ok_sa and abs(ra.top - rsnd.top) <= 2 and
                    ra.right <= rsnd.left - 2 and ra.left >= ri.left and
                    ra.top >= ri.bottom + 2)
        check("more arrow sits under the input, left of Send", ok_arrow,
              "arrow=%d..%d,%d send=%d,%d inp_right=%d" %
              (ra.left, ra.right, ra.top, rsnd.left, rsnd.top, ri.right))
        h0 = font_height(inp)
        u.PostMessageW(main_h, WM_COMMAND, ID_CHAN_FONT, 0)
        ok_font = wait_for(lambda: font_height(inp) not in (0, h0), 4)
        h1 = font_height(inp)
        check("font button resizes the channel input text",
              ok_font and h0 != 0 and h1 != 0 and abs(h1) > abs(h0),
              "%s -> %s" % (h0, h1))

        for msg in ("channel history one", "channel history two"):
            u.SendMessageW(inp, WM_SETTEXT, 0, ctypes.c_wchar_p(msg))
            u.PostMessageW(main_h, WM_COMMAND, ID_BTN_SEND, 0)
            wait_for(lambda m=msg: ("chan #0: sent %d bytes" % len(m)) in read_text(log_path),
                     8)
            time.sleep(1.7)        # the channel flood guard wants 1.5 s between sends

        # opening the dropdown fills it with this channel's own recent messages
        u.SendMessageW(main_h, WM_COMMAND, (CBN_DROPDOWN << 16) | ID_CHAN_HIST, combo)
        items = combo_items(combo)
        check("combo lists the two sent phrases, newest first",
              items[:2] == ["channel history two", "channel history one"], repr(items[:2]))
        # selecting an entry puts it into the channel input
        u.SendMessageW(combo, CB_SETCURSEL, 1, 0)
        before = read_text(log_path).count("chan: picked a message from the history list")
        u.SendMessageW(main_h, WM_COMMAND, (CBN_SELCHANGE << 16) | ID_CHAN_HIST, combo)
        time.sleep(0.2)
        check("picking an entry fills the channel input", text_of(inp) == "channel history one",
              repr(text_of(inp)))
        check("picking an entry is logged",
              read_text(log_path).count("chan: picked a message from the history list") > before)

        # Up/Down in the channel field walks the same channel's history
        u.SendMessageW(inp, WM_SETTEXT, 0, ctypes.c_wchar_p(""))
        u.SendMessageW(inp, WM_KEYDOWN, VK_UP, 0)
        time.sleep(0.2)
        check("Up arrow recalls the channel history", text_of(inp) == "channel history two",
              repr(text_of(inp)))

        # the copy button copies the channel log and must not hit the map command
        mark = len(read_text(log_path))
        u.PostMessageW(main_h, WM_COMMAND, ID_CHAN_COPY, 0)
        wait_for(lambda: "log: copied" in read_text(log_path)[mark:], 6)
        time.sleep(0.2)
        seg = read_text(log_path)[mark:]
        clip = clipboard_text()
        check("channel copy button copies the log, not the map",
              "log: copied" in seg and "map:" not in seg and
              "channel history one" in clip,
              "clip=%r log=%r" % (clip[:60], seg[:120]))

        # the channel "more" menu's clear command clears the local view
        mark = len(read_text(log_path))
        u.PostMessageW(main_h, WM_COMMAND, ID_CHAN_CLEAR, 0)
        ok_clear = wait_for(lambda: "chan: view cleared (local)" in read_text(log_path)[mark:], 6)
        check("channel more-menu clears the view (local)", ok_clear)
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
