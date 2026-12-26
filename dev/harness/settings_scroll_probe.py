# -*- coding: utf-8 -*-
"""Settings -> Node page: smooth scrolling, clipped edges, wheel fractions.

    python dev/harness/settings_scroll_probe.py

Checks the scroll behaviour of the settings window (the Node page is the only one
that scrolls): partial wheel deltas move by whole pixels, page/line/thumb scroll
commands land on the right offset, controls crossing the tab strip / footer keep
their real height and are clipped instead of squashed, and a burst of wheel steps
stays fast. Saves screenshots dev/shots/settings-scroll-*.png.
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
RUN = os.path.join(HERE, "run-settings-scroll")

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
u.ClientToScreen.argtypes = [w.HWND, ctypes.POINTER(w.POINT)]
u.ClientToScreen.restype = w.BOOL
u.PostMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
u.PostMessageW.restype = w.BOOL
u.SendMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
u.SendMessageW.restype = ctypes.c_void_p
u.IsWindowVisible.argtypes = [w.HWND]
u.IsWindowVisible.restype = w.BOOL

WM_COMMAND = 0x0111
WM_VSCROLL = 0x0115
WM_MOUSEWHEEL = 0x020A
WM_GETTEXT = 0x000D
WM_GETTEXTLENGTH = 0x000E
ID_SET_OPEN = 1003
ID_SET_CLOSE = 1016
ID_SET_NAME = 1020
ID_SET_RADIO_REPEAT = 1066
ID_TRAY_EXIT = 934
SB_LINEUP = 0
SB_LINEDOWN = 1
SB_TOP = 6
SB_BOTTOM = 7
SB_PAGEUP = 2
SB_PAGEDOWN = 3

results = []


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


def top_of(h):
    r = w.RECT()
    u.GetWindowRect(h, ctypes.byref(r))
    return r.top


def height_of(h):
    r = w.RECT()
    u.GetWindowRect(h, ctypes.byref(r))
    return r.bottom - r.top


def client_origin(st):
    pt = w.POINT(0, 0)
    u.ClientToScreen(st, ctypes.byref(pt))
    rc = w.RECT()
    u.GetClientRect(st, ctypes.byref(rc))
    return pt.x, pt.y, rc.right, rc.bottom


def text_of(h):
    try:
        n = u.SendMessageW(h, WM_GETTEXTLENGTH, 0, 0) or 0
        if n <= 0 or n > 4096:
            return ""
        buf = ctypes.create_unicode_buffer(n + 2)
        u.SendMessageW(h, WM_GETTEXT, n + 1, ctypes.addressof(buf))
        return buf.value
    except Exception:
        return ""


def find_child(st, prefix):
    out = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
    def cb(h, l):
        if text_of(h).startswith(prefix):
            out.append(h)
            return False
        return True

    u.EnumChildWindows(st, cb, 0)
    return out[0] if out else 0


def wheel(st, delta):
    wp = (delta & 0xFFFF) << 16
    u.SendMessageW(st, WM_MOUSEWHEEL, wp, 0)


def vscroll(st, code):
    u.SendMessageW(st, WM_VSCROLL, code, 0)


def shot(st, name):
    subprocess.run([sys.executable, os.path.join(REPO, "dev", "shot_window.py"),
                    "MeshCoreSettingsW", name, str(int(st))],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
    print("  shot dev/shots/%s.png" % name)


def main():
    if not os.path.exists(EXE):
        print("no noconnect.exe - build it first")
        return 2
    shutil.rmtree(RUN, ignore_errors=True)
    os.makedirs(RUN)
    shutil.copy2(EXE, os.path.join(RUN, "noconnect.exe"))
    with open(os.path.join(RUN, "noconnect.ini"), "w", newline="\r\n") as f:
        f.write("host=127.0.0.1\nport=1\nsound=0\nlang=ru\nhints=1\n")
    log = os.path.join(RUN, "noconnect.log")
    app = subprocess.Popen([os.path.join(RUN, "noconnect.exe"), "--allow-multi",
                            "--settings-page=2"], cwd=RUN)
    try:
        wait_for(lambda: "init: main window created" in read_text(log), 20)
        mainw = find_window("MeshCoreMainW", app.pid)
        u.PostMessageW(mainw, WM_COMMAND, ID_SET_OPEN, 0)
        st = 0
        for _ in range(60):
            st = find_window("MeshCoreSettingsW", app.pid)
            if st:
                break
            time.sleep(0.15)
        check("settings opens on the Node page", bool(st))
        if not st:
            return 1
        time.sleep(0.6)
        rep = u.GetDlgItem(st, ID_SET_RADIO_REPEAT)
        check("Node page is the scrollable one (radio controls visible)", bool(rep) and
              u.IsWindowVisible(rep))
        ox, oy, cw, ch = client_origin(st)
        cbottom = oy + ch - 68
        b0 = top_of(rep)
        page_y = b0 - oy          # screen offset of the control with scroll 0

        # 1. partial wheel deltas: 4 x 30 = 120 -> 48 px (the old integer division
        #    dropped every 30-delta event and did nothing until a whole notch piled up)
        for _ in range(3):
            wheel(st, -30)
        check("three 30-delta wheel events move 12 px each", wait_for(
            lambda: top_of(rep) == b0 - 36, 1), "top=%d want=%d" % (top_of(rep), b0 - 36))
        wheel(st, -30)
        check("four 30-delta events total one notch (48 px)",
              wait_for(lambda: top_of(rep) == b0 - 48, 1),
              "top=%d want=%d" % (top_of(rep), b0 - 48))
        wheel(st, -120)
        check("one full notch scrolls another 48 px", wait_for(
            lambda: top_of(rep) == b0 - 96, 1), "top=%d want=%d" % (top_of(rep), b0 - 96))

        # 2. the scrollbar commands: line, page, top, bottom, clamping
        vscroll(st, SB_TOP)
        check("SB_TOP returns to the top", wait_for(lambda: top_of(rep) == b0, 1))
        vscroll(st, SB_LINEDOWN)
        check("SB_LINEDOWN scrolls one line (28 px)", wait_for(
            lambda: top_of(rep) == b0 - 28, 1), "top=%d" % (top_of(rep) - b0))
        vscroll(st, SB_BOTTOM)
        bot_top = top_of(rep)
        maxs = b0 - bot_top
        view = ch - 68
        check("SB_BOTTOM reaches the bottom", maxs > 60, "scroll max=%d view=%d" % (maxs, view))
        vscroll(st, SB_TOP)
        vscroll(st, SB_PAGEDOWN)
        want = min(view - 28, maxs)
        check("SB_PAGEDOWN scrolls a page minus one line (clamped)", wait_for(
            lambda: top_of(rep) == b0 - want, 1),
            "top=%d want=%d" % (top_of(rep) - b0, -want))
        for _ in range(20):
            wheel(st, -120)
        check("wheel past the bottom clamps at the same offset", top_of(rep) == bot_top,
              "top=%d bottom=%d" % (top_of(rep), bot_top))
        for _ in range(20):
            wheel(st, 120)
        check("wheel up past the top clamps at 0", top_of(rep) == b0)

        # 3. bottom crossing: the Wi-Fi note slides under the footer with its real height
        vscroll(st, SB_TOP)
        vscroll(st, SB_LINEDOWN)          # 28
        wheel(st, -30)                    # +12 -> 40
        check("landed at scroll 40", top_of(rep) == b0 - 40, "top=%d" % (top_of(rep) - b0))
        note = find_child(st, "\u0437\u0430\u043f\u0438\u0441\u044c \u2014 \u043a\u043d\u043e\u043f\u043a\u0430")
        ok = bool(note) and u.IsWindowVisible(note) and height_of(note) == 58
        detail = "hwnd=%s h=%s" % (bool(note), height_of(note) if note else "-")
        if note:
            detail += " top=%d bottom=%d fold=%d" % (top_of(note), top_of(note) + height_of(note), cbottom)
            ok &= (top_of(note) < cbottom < top_of(note) + height_of(note))
        check("note crossing the footer keeps full height (clipped)", ok, detail)
        shot(st, "settings-scroll-bottom")

        # 4. top crossing: the latitude label slides under the tab strip, stays visible with
        #    its real height; the name edit already above the strip is hidden
        vscroll(st, SB_TOP)
        vscroll(st, SB_LINEDOWN)
        vscroll(st, SB_LINEDOWN)          # 56
        wheel(st, -60)                    # +24 -> 80
        check("landed at scroll 80", top_of(rep) == b0 - 80, "top=%d" % (top_of(rep) - b0))
        lat = find_child(st, "\u0448\u0438\u0440\u043e\u0442\u0430")
        band_top = oy + 34
        ok = bool(lat) and u.IsWindowVisible(lat) and height_of(lat) == 16
        detail = "hwnd=%s visible=%s h=%s" % (bool(lat), bool(u.IsWindowVisible(lat)) if lat else "-",
                                              height_of(lat) if lat else "-")
        if lat:
            detail += " top=%d bottom=%d strip=%d" % (top_of(lat), top_of(lat) + height_of(lat), band_top)
            ok &= (top_of(lat) < band_top < top_of(lat) + height_of(lat))
        check("latitude label crossing the tab strip keeps height 16", ok, detail)
        name = u.GetDlgItem(st, ID_SET_NAME)
        check("name edit above the strip is hidden", not u.IsWindowVisible(name))
        shot(st, "settings-scroll-top")

        # 5. burst timing: 24 full-notch wheel steps synchronously
        vscroll(st, SB_TOP)
        t0 = time.perf_counter()
        for i in range(24):
            wheel(st, -120 if i < 12 else 120)
        dt = (time.perf_counter() - t0) * 1000.0
        print("  timing: 24 wheel steps = %.1f ms (%.2f ms/step)" % (dt, dt / 24.0))
        check("24 wheel steps stay fast (< 800 ms)", dt < 800.0, "%.1f ms" % dt)
        check("client still alive", app.poll() is None)
        u.PostMessageW(st, WM_COMMAND, ID_SET_CLOSE, 0)
    finally:
        h = find_window("MeshCoreMainW", app.pid)
        if h:
            u.PostMessageW(h, WM_COMMAND, ID_TRAY_EXIT, 0)
        try:
            app.wait(timeout=8)
        except Exception:
            app.kill()
    passed = sum(1 for r in results if r)
    print("\nchecks=%d passed=%d" % (len(results), passed))
    return 0 if results and passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
