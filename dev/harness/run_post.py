"""Reader-thread updates: the UI must still get them when they are posted.

    python dev/harness/run_post.py

A fake node handshakes, then floods device/battery/stats frames at a few hundred per second
with the settings window open and the Info tab active. Before the reader posted its UI work,
every one of those frames was a synchronous SendMessage from the reader into the UI thread;
now they are queued. The checks: the client survives, the window answers (SendMessageTimeout),
the status bar shows the device line, and the Info tab has its data.

Prints ok=1 per check and a final ok=1 when everything holds.
"""
import ctypes
import ctypes.wintypes as w
import os
import shutil
import socket
import struct
import subprocess
import time

import winfind

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
EXE = os.environ.get("MC_EXE", os.path.join(REPO, "noconnect.exe"))
RUN = os.path.join(HERE, "run-post")
PORT = 5115

u = ctypes.windll.user32
k32 = ctypes.windll.kernel32

results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print("  %-40s %-4s %s" % (name, "ok" if ok else "FAIL", detail))


def frame(p):
    return b"\x3e" + struct.pack("<H", len(p)) + p


def self_info():
    p = bytearray(66)
    p[0] = 0x05
    p[1] = 1
    p[2] = 20
    p[46] = 1 | (1 << 2) | (1 << 4)
    p[48:52] = struct.pack("<I", 868731)
    p[52:56] = struct.pack("<I", 62500)
    p[56] = 7
    p[57] = 7
    p[58:66] = b"PostNode"
    return bytes(p)


def contact(pub, ntype, name):
    r = bytearray(147)
    r[0] = 0x03
    r[1:33] = pub
    r[33] = ntype
    r[100:100 + len(name)] = name
    r[132:136] = struct.pack("<I", int(time.time()))
    r[136:140] = struct.pack("<i", 55755800)
    r[140:144] = struct.pack("<i", 37617300)
    return bytes(r)


def device_info():
    p = bytearray(82)
    p[0] = 0x0D
    p[1] = 11                              # fw 11: the repeat control is enabled
    p[2] = 60
    p[3] = 8
    p[20:30] = b"Mock board"
    p[60:68] = b"mock-1.0"
    p[80] = 1                              # client repeat on
    p[81] = 1
    return bytes(p)


def batt():
    return bytes([0x0C]) + struct.pack("<H", 4050) + struct.pack("<I", 312) + struct.pack("<I", 1024)


def stats():
    return bytes([0x18, 0]) + struct.pack("<I", 100) + struct.pack("<I", 10) + struct.pack("<I", 1234)


def read_log(p):
    try:
        with open(p, "rb") as f:
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def main_window(pid):
    """The window of the process this script started - never the live client's."""
    holder = [0]

    @ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
    def cb(h, l):
        p = w.DWORD(0)
        cls = ctypes.create_unicode_buffer(64)
        u.GetWindowThreadProcessId(h, ctypes.byref(p))
        u.GetClassNameW(h, cls, 64)
        if p.value == pid and cls.value == "MeshCoreMainW":
            holder[0] = h
        return True

    u.EnumWindows(cb, 0)
    return holder[0]


def wait_for(pred, t):
    end = time.time() + t
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.25)
    return False


def main():
    exe = EXE
    if not os.path.exists(exe):
        print("no noconnect.exe - build it first")
        return 1
    if os.path.isdir(RUN):
        shutil.rmtree(RUN)
    os.makedirs(RUN)
    shutil.copy2(exe, os.path.join(RUN, "noconnect.exe"))
    with open(os.path.join(RUN, "noconnect.ini"), "w", newline="\r\n") as f:
        f.write("host=127.0.0.1\nport=%d\nsound=0\npane=0\n" % PORT)

    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", PORT))
    srv.listen(1)
    srv.settimeout(20)
    client = subprocess.Popen([os.path.join(RUN, "noconnect.exe"), "--allow-multi"], cwd=RUN)
    logp = os.path.join(RUN, "noconnect.log")
    conn = None
    try:
        conn, _ = srv.accept()
        conn.sendall(frame(self_info()))
        time.sleep(0.4)
        conn.sendall(frame(bytes([0x02])))
        conn.sendall(frame(contact(bytes([0x77]) * 32, 1, b"Post node")))
        conn.sendall(frame(bytes([0x04]) + struct.pack("<I", int(time.time()))))
        time.sleep(1.5)
        main_hwnd = main_window(client.pid)
        check("client window", bool(main_hwnd))
        u.PostMessageW(main_hwnd, 0x0111, 901, 0)      # the Messages tab
        time.sleep(0.3)
        u.PostMessageW(main_hwnd, 0x0111, 903, 0)      # the Info tab
        u.PostMessageW(main_hwnd, 0x0111, 1003, 0)     # the settings window (open)
        time.sleep(1.0)

        # flood the reader with frames that all touch the UI when handled
        sent = 0
        t0 = time.time()
        frames = [device_info(), batt(), stats()]
        while time.time() - t0 < 6.0:
            for p in frames:
                conn.sendall(frame(p))
                sent += 1
            time.sleep(0.004)
        print("  flood: %d frames in %.1f s" % (sent, time.time() - t0))
        time.sleep(3.0)

        alive = client.poll() is None
        check("client alive after the flood", alive)

        # the window must answer: a posted flood must not keep the UI thread busy
        t1 = time.perf_counter()
        r = u.SendMessageTimeoutW(main_hwnd, 0x0000, 0, 0, 0x0002, 3000, None)
        dt = (time.perf_counter() - t1) * 1000.0
        check("window answers", r != 0 and dt < 3000, "%.0f ms" % dt)

        # The status bar is read through SB_GETTEXTLENGTHW (WM_USER+12): it takes no pointer,
        # so the length comes back through the message result even across processes. Part 2 is
        # written only by the DEVICE_INFO handler ("Mock board / mock-1.0").
        status_holder = [0]

        @ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
        def cb(h, l):
            b = ctypes.create_unicode_buffer(64)
            u.GetClassNameW(h, b, 64)
            if b.value == "msctls_statusbar32":
                status_holder[0] = h
            return True

        u.EnumChildWindows(main_hwnd, cb, 0)
        status = status_holder[0]
        want = len("Mock board / mock-1.0")
        got = u.SendMessageW(status, 0x040C, 2, 0) & 0xFFFF if status else -1
        check("status bar got the device line", got == want, "part 2 length %d, want %d" % (got, want))

        # the Info tab: ID_INFO_TEXT is a hidden static that info_render fills with the same
        # facts the panel paints. WM_GETTEXT is a system message, so the system marshals it.
        info_holder = [0]

        @ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
        def cb2(h, l):
            if u.GetDlgCtrlID(h) == 1200:
                info_holder[0] = h
            return True

        u.EnumChildWindows(main_hwnd, cb2, 0)
        info = info_holder[0]
        txt = ""
        if info:
            n = u.SendMessageW(info, 0x000E, 0, 0)
            b = ctypes.create_unicode_buffer(n + 2)
            u.SendMessageW(info, 0x000D, n + 1, b)
            txt = b.value
        check("Info tab has data", ("Mock board" in txt) or ("\u041c\u0413\u0446" in txt),
              "%d chars" % len(txt))

        # the settings window was opened while the client still thought fw 0, so its repeat
        # check started unchecked and disabled: only the posted snapshot (WM_APP+75) from the
        # reader can have flipped it to checked + enabled at fw 11 / repeat on.
        sw = winfind.window_of_class("MeshCoreSettingsW", client.pid)
        rep_holder = [0]

        @ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
        def cbr(h, l):
            if u.GetDlgCtrlID(h) == 1066:      # ID_SET_RADIO_REPEAT
                rep_holder[0] = h
            return True

        if sw:
            u.EnumChildWindows(sw, cbr, 0)
        rep = rep_holder[0]
        state = u.SendMessageW(rep, 0x00F0, 0, 0) if rep else -1   # BM_GETCHECK
        check("settings repeat follows the node", state == 1, "check=%d" % state)
        check("repeat control enabled at fw 11", bool(rep) and bool(u.IsWindowEnabled(rep)))

        log = read_log(logp)
        check("no crash marker", "fatal" not in log.lower() and "exception" not in log.lower())
    finally:
        if conn:
            try:
                conn.close()
            except OSError:
                pass
        srv.close()
        h = main_window(client.pid)
        if h:
            u.PostMessageW(h, 0x0111, 934, 0)
        try:
            client.wait(timeout=10)
        except subprocess.TimeoutExpired:
            client.terminate()
    ok = all(results)
    print("ok=%d" % (1 if ok else 0))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
