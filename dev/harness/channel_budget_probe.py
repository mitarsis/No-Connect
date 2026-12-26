# -*- coding: utf-8 -*-
"""Channel frames must respect the firmware budget: 160 - UTF8(node_name) - 2."""
import ctypes
import os
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time

import winfind

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
EXE = os.environ.get("MC_EXE", os.path.join(REPO, "noconnect.exe"))
u = ctypes.windll.user32
WM_COMMAND = 0x0111
WM_SETTEXT = 0x000C
WM_GETTEXT = 0x000D
ID_TRAY_EXIT = 934
ID_TAB_MESSAGES = 901
ID_EDIT_INPUT = 911
ID_BTN_SEND = 912


def frame(payload, marker=b"\x3e"):
    return marker + struct.pack("<H", len(payload)) + payload


def self_info(name):
    p = bytearray(66)
    p[0] = 0x05
    p[1] = 1
    p[2] = 20
    p[46] = 1 | (1 << 2) | (1 << 4)
    p[48:52] = struct.pack("<I", 868731)
    p[52:56] = struct.pack("<I", 62500)
    p[56] = 7
    p[57] = 7
    nb = name.encode("utf-8")
    p[58:58 + len(nb)] = nb
    return bytes(p)


def channel_info(slot):
    p = bytearray(50)
    p[0] = 0x12
    p[1] = slot
    if slot == 0:
        p[2:6] = b"test"
    return bytes(p)


def device_info():
    p = bytearray(90)
    p[0] = 0x0D
    p[1] = 3
    p[2] = 50
    p[3] = 8
    p[20:24] = b"Mock"
    p[60:65] = b"1.0"
    return bytes(p)


def find_child_id(root, cid):
    out = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND, ctypes.wintypes.LPARAM)
    def cb(hwnd, _):
        out.append(hwnd)
        return True

    u.EnumChildWindows(root, cb, 0)
    for hwnd in out:
        if u.GetDlgCtrlID(hwnd) == cid:
            return hwnd
    return 0


def run_case(index, node_name, text, expected):
    port = 5210 + index
    run = os.path.join(HERE, "run-channel-budget-%d" % port)
    winfind.close_under(run)
    os.makedirs(run, exist_ok=True)
    shutil.copy2(EXE, os.path.join(run, "noconnect.exe"))
    with open(os.path.join(run, "noconnect.ini"), "w", newline="\r\n") as f:
        f.write("host=127.0.0.1\nport=%d\nsound=0\nhints=1\nchan=0\nframedump=0\n" % port)
    try:
        os.remove(os.path.join(run, "noconnect.log"))
    except OSError:
        pass

    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", port))
    srv.listen(1)
    srv.settimeout(15)
    sent = []
    done = threading.Event()

    def serve():
        try:
            conn, _ = srv.accept()
            conn.settimeout(0.2)
            data = b""
            while not done.is_set():
                try:
                    part = conn.recv(4096)
                    if not part:
                        break
                    data += part
                except socket.timeout:
                    pass
                while True:
                    start = data.find(b"\x3c")
                    if start < 0:
                        data = b""
                        break
                    if len(data) < start + 3:
                        break
                    length = data[start + 1] | (data[start + 2] << 8)
                    if len(data) < start + 3 + length:
                        break
                    body = data[start + 3:start + 3 + length]
                    data = data[start + 3 + length:]
                    if not body:
                        continue
                    cmd = body[0]
                    if cmd == 0x01:
                        conn.sendall(frame(self_info(node_name)))
                    elif cmd == 0x04:
                        conn.sendall(frame(b"\x02"))
                        conn.sendall(frame(b"\x04" + struct.pack("<I", int(time.time()))))
                    elif cmd == 0x1F and len(body) > 1:
                        conn.sendall(frame(channel_info(body[1])))
                    elif cmd == 0x16:
                        conn.sendall(frame(device_info()))
                    elif cmd == 0x03:
                        sent.append(body[7:])
            conn.close()
        except (OSError, ValueError):
            pass

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    client = subprocess.Popen([os.path.join(run, "noconnect.exe"), "--allow-multi"], cwd=run)
    try:
        main = 0
        for _ in range(60):
            main = winfind.main_window(client.pid)
            if main:
                break
            time.sleep(0.2)
        if not main:
            raise RuntimeError("no main window")
        u.PostMessageW(main, WM_COMMAND, ID_TAB_MESSAGES, 0)
        entry = 0
        for _ in range(60):
            entry = find_child_id(main, ID_EDIT_INPUT)
            if entry:
                break
            time.sleep(0.2)
        if not entry:
            raise RuntimeError("no channel input")
        # Wait until SELF_INFO and the initial channel records have arrived; sending before
        # the handshake would test the offline path instead of the frame budget.
        log_path = os.path.join(run, "noconnect.log")
        deadline = time.time() + 12
        while time.time() < deadline:
            try:
                with open(log_path, "rb") as lf:
                    log = lf.read().decode("utf-8", "replace")
            except OSError:
                log = ""
            if "handshake ok" in log and "chan: view #0" in log:
                break
            time.sleep(0.2)
        else:
            raise RuntimeError("handshake/channel view did not become ready")
        time.sleep(0.5)
        u.SendMessageW(entry, WM_SETTEXT, 0, ctypes.c_wchar_p(text))
        u.PostMessageW(main, WM_COMMAND, ID_BTN_SEND, 0)
        deadline = time.time() + 10
        need = 0 if expected is None else len(expected)
        while len(sent) < need and time.time() < deadline:
            time.sleep(0.1)
        time.sleep(1.5 if expected is None else 0.5)
        actual = [len(x) for x in sent]
        joined = b"".join(sent).decode("utf-8", "replace")
        if expected is None:
            # no character boundary fits two frames: the send must be refused whole, not
            # torn into a partial emoji or a surprise third frame
            try:
                with open(log_path, "rb") as lf:
                    refused_log = "refused" in lf.read().decode("utf-8", "replace")
            except OSError:
                refused_log = False
            ok = actual == [] and refused_log
            print("  name=%r text_bytes=%d expected=REFUSED actual=%s refused_log=%s %s" %
                  (node_name, len(text.encode("utf-8")), actual, refused_log, "ok" if ok else "FAIL"))
        else:
            ok = actual == expected and joined == text
            print("  name=%r text_bytes=%d expected=%s actual=%s preserved=%d %s" %
                  (node_name, len(text.encode("utf-8")), expected, actual, joined == text,
                   "ok" if ok else "FAIL"))
        if index == 1:
            # Enter must send exactly one frame; the WM_CHAR(13) that follows the keydown
            # used to reach the single-line edit and Windows beeped at every send
            time.sleep(1.3)       # the channel send rate limiter needs its second
            base = len(sent)
            u.SendMessageW(entry, WM_SETTEXT, 0, ctypes.c_wchar_p("enter key"))
            u.PostMessageW(entry, 0x0100, 0x0D, 0x001C0001)     # WM_KEYDOWN VK_RETURN
            u.PostMessageW(entry, 0x0102, 0x0D, 0x001C0001)     # WM_CHAR 13
            deadline = time.time() + 5
            while len(sent) <= base and time.time() < deadline:
                time.sleep(0.1)
            time.sleep(0.4)
            got = sent[base].decode("utf-8", "replace") if len(sent) > base else ""
            one = (len(sent) == base + 1 and got == "enter key")
            print("  Enter sends once: frames=%d text=%r %s" %
                  (len(sent) - base, got, "ok" if one else "FAIL"))
            ok = ok and one
        return ok
    finally:
        main = winfind.main_window(client.pid)
        if main:
            u.PostMessageW(main, WM_COMMAND, ID_TRAY_EXIT, 0)
        done.set()
        srv.close()
        try:
            client.wait(timeout=8)
        except subprocess.TimeoutExpired:
            print("  WARN client did not exit through tray")


def main():
    cases = [
        ("123456789", "x" * 150, [149, 1]),
        ("abc", "x" * 157, [155, 2]),
        ("12345678901234567890123456789012", "x" * 200, [126, 74]),
        # UTF-8 name is 11 bytes, so the byte budget is 147; a two-byte codepoint
        # cannot straddle a frame, hence 146 bytes in the first frame and 54 in the second.
        ("Узел123", "я" * 100, [146, 54]),
        # budget 149: a 4-byte emoji at bytes 146..149 straddles the only boundary that
        # could keep both frames within 149 bytes (298 = 2*149) -> refuse, never 3 frames
        ("123456789", "a" * 146 + "\U0001F600" + "a" * 148, None),
        # emoji just past the boundary stays whole in the second frame
        ("123456789", "a" * 146 + "\U0001F600" + "a", [146, 5]),
    ]
    results = [run_case(i + 1, *case) for i, case in enumerate(cases)]
    print("checks=%d passed=%d" % (len(results), sum(results)))
    print("ok=%d" % (all(results) and len(results) == len(cases)))
    return 0 if all(results) and len(results) == len(cases) else 1


if __name__ == "__main__":
    sys.exit(main())
