# -*- coding: utf-8 -*-
"""A radio-mangled repost quote must stay clickable (live case 28.12.2026 22:48):
the original from AShackiy was "Чёт сообщения не все долетают"; the repost quoted it
with Latin lookalikes and dropped the diaeresis: "@[AShackiy] >Чeт cooбщeния...".
quote_fold() mapped neither "ё" nor the Latin "e" to the same letter, so
quote_find_target() missed the stored original and the drawn quote stayed dead.

    python dev/harness/repost_yo_probe.py
"""
import ctypes
import ctypes.wintypes
import os
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time

import winfind
import channel_budget_probe as wire

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
EXE = os.environ.get("MC_EXE", os.path.join(REPO, "noconnect.exe"))
RUN = os.path.join(HERE, "run-repost-yo")
u = ctypes.windll.user32
gdi = ctypes.windll.gdi32
QUOTE_INK = (100, 112, 126)

# author, original -> author, colon repost; wire channel text is "Name: body"
PAIRS = [
    ("AShackiy", "Чёт сообщения не все долетают",
     "BB_3🐈‍⬛", "@[AShackiy] >Чeт cooбщeния... Этo нopмaльнo)) Paдиoвoлнa-c.. 😃"),
]
MSGS = []
for a, b, c, d in PAIRS:
    MSGS.append(a + ": " + b)
    MSGS.append(c + ": " + d)


def chan_at(text, ts):
    head = bytes([0x11, 0x24, 0, 0, 0, 0, 0]) + struct.pack("<I", int(ts))
    return head + text.encode("utf-8")


def log_window(main):
    best = [0, 0]

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def cb(h, l):
        cls = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(h, cls, 64)
        if cls.value != "MeshCoreLog" or not u.IsWindowVisible(h):
            return True
        r = ctypes.wintypes.RECT()
        u.GetClientRect(h, ctypes.byref(r))
        area = (r.right - r.left) * (r.bottom - r.top)
        if area > best[1]:
            best[0], best[1] = h, area
        return True

    u.EnumChildWindows(main, cb, 0)
    return best[0]


def find_quote_pixels(hwnd):
    """One pixel per quote line, bottom line first."""
    r = ctypes.wintypes.RECT()
    u.GetClientRect(hwnd, ctypes.byref(r))
    dc = u.GetDC(hwnd)
    rows = []
    y = r.bottom - 2
    xmax = min(r.right, r.left + 120)      # quote ink starts at the left indent (~x=28)
    while y > r.top:
        x = r.left + 2
        while x < xmax:
            c = gdi.GetPixel(dc, x, y)
            rgb = (c & 0xFF, (c >> 8) & 0xFF, (c >> 16) & 0xFF)
            if rgb == QUOTE_INK:
                rows.append((x, y))
                break
            x += 1
        y -= 1
    u.ReleaseDC(hwnd, dc)
    out = []
    prev_y = None
    for x, y in rows:
        if prev_y is None or prev_y - y > 3:
            out.append((x, y))
        prev_y = y
    return out


def click(hwnd, x, y):
    lp = (y << 16) | (x & 0xFFFF)
    u.PostMessageW(hwnd, 0x0201, 1, lp)
    time.sleep(0.05)
    u.PostMessageW(hwnd, 0x0202, 0, lp)


def main():
    winfind.close_under(RUN)
    shutil.rmtree(RUN, ignore_errors=True)
    os.makedirs(RUN)
    shutil.copy2(EXE, os.path.join(RUN, "noconnect.exe"))
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    port = srv.getsockname()[1]
    srv.listen(1)
    srv.settimeout(15)
    with open(os.path.join(RUN, "noconnect.ini"), "w", newline="\r\n") as f:
        f.write("host=127.0.0.1\nport=%d\nsound=0\nhints=1\nchan=0\npane=1\nsplit=35\n" % port)
    done = threading.Event()

    def serve():
        try:
            c, _ = srv.accept()
            c.settimeout(0.2)
            data = b""
            sent = False
            while not done.is_set():
                try:
                    part = c.recv(4096)
                except socket.timeout:
                    continue
                if not part:
                    break
                data += part
                while True:
                    s = data.find(b"\x3c")
                    if s < 0:
                        data = b""
                        break
                    if len(data) < s + 3:
                        break
                    ln = data[s + 1] | data[s + 2] << 8
                    if len(data) < s + 3 + ln:
                        break
                    body = data[s + 3:s + 3 + ln]
                    data = data[s + 3 + ln:]
                    if not body:
                        continue
                    cmd = body[0]
                    if cmd == 0x01:
                        c.sendall(wire.frame(wire.self_info("Mock node")))
                    elif cmd == 0x04:
                        c.sendall(wire.frame(b"\x02"))
                        c.sendall(wire.frame(b"\x04" + struct.pack("<I", int(time.time()))))
                    elif cmd == 0x1F and len(body) > 1:
                        c.sendall(wire.frame(wire.channel_info(body[1])))
                    elif cmd == 0x16:
                        c.sendall(wire.frame(wire.device_info()))
                        if not sent:
                            sent = True
                            base = int(time.time())
                            for i, m in enumerate(MSGS):
                                c.sendall(wire.frame(chan_at(m, base + i)))
                                time.sleep(0.25)
        except OSError:
            pass

    threading.Thread(target=serve, daemon=True).start()
    p = subprocess.Popen([os.path.join(RUN, "noconnect.exe"), "--allow-multi"], cwd=RUN)
    hmain = 0
    try:
        for _ in range(60):
            hmain = winfind.main_window(p.pid)
            if hmain:
                break
            time.sleep(0.2)
        if hmain:
            u.PostMessageW(hmain, 0x0111, 901, 0)
        time.sleep(8)
        hlog = log_window(hmain)
        print("pid=%d main=%d log=%d" % (p.pid, hmain, hlog or 0))
        if not hlog:
            print("FAIL: no log window")
            return 2
        subprocess.call([sys.executable, os.path.join(REPO, "dev", "shot_window.py"),
                         "MeshCoreMainW", "repost-yo-before", str(hmain)], cwd=REPO)
        logpath = os.path.join(RUN, "noconnect.log")

        def hits():
            try:
                lines = open(logpath, "r", encoding="utf-8", errors="replace").read().splitlines()
            except OSError:
                return []
            return [l for l in lines if "quote click -> message" in l]

        got = 0
        targets = set()
        steps = [(7, 0)]          # one pair: the quote line at the bottom
        for idx, (scroll, pick) in enumerate(steps):
            u.SendMessageW(hlog, 0x0115, scroll, 0)  # WM_VSCROLL
            time.sleep(0.5)
            px = find_quote_pixels(hlog)
            print("quote lines bottom-up:", px[:4])
            if not px or abs(pick) > len(px):
                print("FAIL: quote line %d not found" % idx)
                break
            qp = px[pick]
            before = len(hits())
            click(hlog, qp[0], qp[1])
            ok = False
            for _ in range(60):
                time.sleep(0.1)
                if len(hits()) > before:
                    ok = True
                    break
            newhits = hits()[before:]
            for h in newhits:
                tail = h.rsplit("message ", 1)[-1].split()[0]
                if tail.isdigit():
                    targets.add(int(tail))
            print("click %d at %s -> %s %s" %
                  (idx, qp, "ok" if ok else "FAIL", newhits[-1] if newhits else ""))
            if ok:
                got += 1
        print("ok=%d clicked=%d distinct_targets=%d want=%d" %
              (1 if (got == len(PAIRS) and len(targets) == len(PAIRS)) else 0,
               got, len(targets), len(PAIRS)))
        return 0 if (got == len(PAIRS) and len(targets) == len(PAIRS)) else 2
    finally:
        h = winfind.main_window(p.pid)
        if h:
            u.PostMessageW(h, 0x0111, 934, 0)
        done.set()
        srv.close()
        try:
            p.wait(timeout=8)
        except subprocess.TimeoutExpired:
            pass


if __name__ == "__main__":
    sys.exit(main())
