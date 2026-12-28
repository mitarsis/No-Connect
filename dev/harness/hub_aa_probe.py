# -*- coding: utf-8 -*-
"""Auto-add through the hub: the setting must reach every node, not just the primary.

    python dev/harness/hub_aa_probe.py

Starts two mock companions (5099, 5100), points the client at its own embedded hub
(127.0.0.1:5098, hubnodes=MockA@...,MockB@...), opens Settings -> Policies, ticks
"overwrite the least recently heard contact" and presses Apply. Then checks:

  * the client logs a SET for both node names;
  * both mocks see the 0x3A frame;
  * the client reads the mask back from the secondary too (the hub forwards the 0x19,
    which it used to drop because a secondary's reply is not channel traffic);
  * the readback line names the node it came from.
"""
import ctypes
import io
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
RUN = os.path.join(HERE, "run-hubaa")
PORT_A, PORT_B, HUB_PORT = 5099, 5100, 5097

u = ctypes.windll.user32
WM_COMMAND = 0x0111
BM_SETCHECK = 0x00F1
BST_CHECKED = 1
BM_CLICK = 0x00F5
WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0201, 0x0202
ID_SET_OPEN = 1003
ID_SET_TAB = 1017
ID_SET_APPLY_ALL = 1026
ID_SET_AA_OVERWRITE = 1029
ID_INFO_TEXT = 1200
ID_TRAY_EXIT = 934

results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    detail = detail if isinstance(detail, str) else str(detail)
    print("  %-34s %-6s %s" % (name, "ok" if ok else "FAIL",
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


def find_child_id(root, cid):
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
    def cb(h, l):
        if u.GetDlgCtrlID(h) == cid:
            found.append(h)
        return True

    u.EnumChildWindows(root, cb, 0)
    return found[0] if found else 0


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



def lb_item(lb, idx):
    n = u.SendMessageW(lb, 0x018A, idx, 0)
    buf = ctypes.create_unicode_buffer(n + 2)
    u.SendMessageW(lb, 0x0189, idx, buf)
    return buf.value


def cb_items(cb):
    n = u.SendMessageW(cb, 0x0146, 0, 0)
    out = []
    for i in range(n):
        buf = ctypes.create_unicode_buffer(128)
        u.SendMessageW(cb, 0x0148, i, buf)
        out.append(buf.value)
    return out


def click_tab(st, idx):
    tab = u.GetDlgItem(st, ID_SET_TAB)
    x, y = idx * 80 + 40, 15
    lp = (y << 16) | x
    u.PostMessageW(tab, WM_LBUTTONDOWN, 1, lp)
    u.PostMessageW(tab, WM_LBUTTONUP, 0, lp)


def main():
    exe = EXE
    if not os.path.exists(exe):
        print("no noconnect.exe - build it first")
        return 1
    os.makedirs(RUN, exist_ok=True)
    shutil.copy2(exe, os.path.join(RUN, "noconnect.exe"))
    with open(os.path.join(RUN, "noconnect.ini"), "w", newline="\r\n") as f:
        f.write("host=127.0.0.1\nport=%d\nsound=0\n"
                "hubnodes=MockA@127.0.0.1:%d,MockB@127.0.0.1:%d\n"
                % (HUB_PORT, PORT_A, PORT_B))
    log_path = os.path.join(RUN, "noconnect.log")
    for name in ("noconnect.log", "noconnect-history.log", "hub.log"):
        try:
            os.remove(os.path.join(RUN, name))
        except OSError:
            pass

    mock_a, out_a = start_mock(PORT_A)
    mock_b, out_b = start_mock(PORT_B, ["--chan-name", "other"])
    time.sleep(0.8)
    if mock_a.poll() is not None or mock_b.poll() is not None:
        print("a mock died (port busy?)")
        return 1
    client = subprocess.Popen([os.path.join(RUN, "noconnect.exe"), "--allow-multi"], cwd=RUN)
    ok = True
    try:
        ok &= check("embedded hub started", wait_for(
            lambda: "starting the embedded hub" in read_log(log_path), 6))
        ok &= check("hub has two nodes", wait_for(
            lambda: "hub: 2 node(s): 0=MockA, 1=MockB" in read_log(log_path), 10))
        ok &= check("primary handshake", wait_for(
            lambda: "handshake ok" in read_log(log_path), 20))
        ok &= check("AA read back from both nodes", wait_for(
            lambda: ("via 'MockA'" in read_log(log_path) and "via 'MockB'" in read_log(log_path))
                    and "autoadd: mask=0x0e" in read_log(log_path), 10))

        main_w = find_window("MeshCoreMainW", client.pid)
        ok &= check("main window", bool(main_w))
        ok &= check("device info from both nodes", wait_for(
            lambda: "device: fw=3" in read_log(log_path) and
                    "device: node 'MockB'" in read_log(log_path), 10))
        ok &= check("channels asked from MockB", wait_for(
            lambda: "channels: asking 'MockB'" in read_log(log_path), 10))
        ok &= check("MockB channel count", wait_for(
            lambda: "channels: 'MockB' has 1 named channel(s)" in read_log(log_path), 12))
        ok &= check("slot conflict is named", wait_for(
            lambda: "channels: slot 0 is 'other' on 'MockB' but 'mock' on the primary" in read_log(log_path), 12))
        ok &= check("radio read from MockA", wait_for(
            lambda: "hub node 'MockA': radio 868.731 MHz 62.5 kHz SF7 CR7 20 dBm" in read_log(log_path), 10))
        ok &= check("radio read from MockB", wait_for(
            lambda: "hub node 'MockB': radio 868.731 MHz 62.5 kHz SF7 CR7 20 dBm" in read_log(log_path), 10))
        info0 = find_child_id(main_w, ID_INFO_TEXT)
        ok &= check("radio shown per node", wait_for(
            lambda: text_of(info0).count("SF7 868.7") >= 2, 12),
            text_of(info0).count("SF7"))
        ok &= check("snapshot is labelled", wait_for(
            lambda: "\u0441\u043d\u0438\u043c\u043e\u043a" in text_of(info0), 12))
        ok &= check("snapshot carries the time", wait_for(
            lambda: text_of(info0).count(" (") >= 2, 5), text_of(info0).count(" ("))
        ok &= check("hash length shown per node", wait_for(
            lambda: text_of(info0).count("\u0445\u0435\u0448 1 \u0431.") >= 2, 12),
            text_of(info0).count("\u0445\u0435\u0448"))
        ok &= check("channels shown per node", wait_for(
            lambda: text_of(info0).count("\u043a\u0430\u043d\u0430\u043b\u043e\u0432: 1") >= 2, 12),
            text_of(info0).count("\u043a\u0430\u043d\u0430\u043b\u043e\u0432"))
        ok &= check("channel conflict is marked", wait_for(
            lambda: "\u0440\u0430\u0441\u0445\u043e\u0434\u044f\u0442\u0441\u044f" in text_of(info0), 12))
        if not main_w:
            return 1

        u.PostMessageW(main_w, WM_COMMAND, ID_SET_OPEN, 0)
        st = 0
        end = time.time() + 10
        while time.time() < end and not st:
            st = find_window("MeshCoreSettingsW", client.pid)
            time.sleep(0.2)
        ok &= check("settings window", bool(st))
        if not st:
            return 1

        click_tab(st, 4)                       # Policies
        time.sleep(0.4)
        tgt = text_of(u.GetDlgItem(st, 1133))
        ok &= check("policies page says: all nodes", "\u0432\u0441\u0435\u043c \u0443\u0437\u043b\u0430\u043c" in tgt, tgt)
        click_tab(st, 2)                       # Node + Radio + Wi-Fi
        time.sleep(0.4)
        tgt = text_of(u.GetDlgItem(st, 1133))
        ok &= check("node/radio page says: primary only",
                    "\u0440\u0430\u0434\u0438\u043e \u0438 Wi-Fi \u2014 \u0433\u043b\u0430\u0432\u043d\u043e\u043c\u0443" in tgt, tgt)
        click_tab(st, 4)
        time.sleep(0.3)
        cb = u.GetDlgItem(st, ID_SET_AA_OVERWRITE)
        u.SendMessageW(cb, BM_SETCHECK, BST_CHECKED, 0)
        # flip multi-ACK so the policies page really sends, and both nodes must get 0x26
        acks = u.GetDlgItem(st, 1050)
        cur = u.SendMessageW(acks, 0x00F0, 0, 0)
        u.SendMessageW(acks, BM_SETCHECK, 0 if cur else 1, 0)
        for cid in (1036, 1037, 1038, 1039):   # chat, repeater, room, sensor: off
            u.SendMessageW(u.GetDlgItem(st, cid), BM_SETCHECK, 0, 0)
        mark = len(read_log(log_path))
        u.PostMessageW(st, WM_COMMAND, ID_SET_APPLY_ALL, 0)

        log = lambda: read_log(log_path)[mark:]
        ok &= check("SET to MockA", wait_for(
            lambda: "autoadd: set mask=0x01 hops=2 on 'MockA'" in log(), 6))
        ok &= check("SET to MockB", wait_for(
            lambda: "autoadd: set mask=0x01 hops=2 on 'MockB'" in log(), 6))
        time.sleep(1.5)
        ok &= check("MockA got 0x3A",
                    "autoadd: client set mask=0x01 hops=2" in out_a[0])
        ok &= check("MockB got 0x3A",
                    "autoadd: client set mask=0x01 hops=2" in out_b[0])
        ok &= check("readback from both nodes",
                    log().count("autoadd: mask=0x01 hops=2 (overwrite=1") >= 2)
        ok &= check("secondary readback is named", "via 'MockB'" in log())
        ok &= check("policies sent to MockA", wait_for(
            lambda: "policies: sent to 'MockA'" in log(), 5))
        ok &= check("policies sent to MockB", wait_for(
            lambda: "policies: sent to 'MockB'" in log(), 5))
        ok &= check("MockA got 0x26", "policies: client set" in out_a[0])
        ok &= check("MockB got 0x26", "policies: client set" in out_b[0])
        # scope is per node too when the user applies it explicitly
        click_tab(st, 1)
        time.sleep(0.4)
        sb = ctypes.create_unicode_buffer("mow")
        u.SendMessageW(u.GetDlgItem(st, 1013), 0x000C, 0, sb)
        mark2 = len(read_log(log_path))
        u.SendMessageW(st, WM_COMMAND, 1026, 0)
        ok &= check("scope sent to MockA", wait_for(
            lambda: "scope: sent to 'MockA'" in read_log(log_path)[mark2:], 5))
        ok &= check("scope sent to MockB", wait_for(
            lambda: "scope: sent to 'MockB'" in read_log(log_path)[mark2:], 5))
        time.sleep(0.8)
        ok &= check("MockB got 0x36", "scope set (18 bytes)" in out_b[0])
        # path hash length is mesh-wide: every hub node must get 0x3D
        click_tab(st, 2)
        time.sleep(0.4)
        combo = u.GetDlgItem(st, 1028)
        u.SendMessageW(combo, 0x014E, 1, 0)             # CB_SETCURSEL -> 2 bytes
        mark3 = len(read_log(log_path))
        u.PostMessageW(st, WM_COMMAND, (1 << 16) | 1028, combo)  # CBN_SELCHANGE
        ok &= check("hash mode sent to MockA", wait_for(
            lambda: "path hash mode: sent to 'MockA'" in read_log(log_path)[mark3:], 5))
        ok &= check("hash mode sent to MockB", wait_for(
            lambda: "path hash mode: sent to 'MockB'" in read_log(log_path)[mark3:], 5))
        ok &= check("hash mode is 2 bytes", wait_for(
            lambda: "hash mode -> 2 byte(s) on every hub node" in read_log(log_path)[mark3:], 5))
        time.sleep(0.8)
        ok &= check("MockA got 0x3D", "path: hash mode -> 2" in out_a[0])
        ok &= check("MockB got 0x3D", "path: hash mode -> 2" in out_b[0])
        ok &= check("primary read hash_mode=2", wait_for(
            lambda: "device: fw=3" in read_log(log_path)[mark3:] and
                    "hash_mode=2" in read_log(log_path)[mark3:], 6))
        ok &= check("secondary read hash_mode=2", wait_for(
            lambda: "device: node 'MockB' fw=3 hash_mode=2" in read_log(log_path)[mark3:], 6))
        # re-read button: reopen the secondary session and take a fresh SELF_INFO
        click_tab(st, 3)
        time.sleep(0.4)
        mark4 = len(read_log(log_path))
        u.SendMessageW(st, WM_COMMAND, 1134, 0)
        ok &= check("re-read asked", wait_for(
            lambda: "hub: asked to re-read the secondary nodes" in read_log(log_path)[mark4:], 5))
        hub_log = os.path.join(RUN, "hub.log")
        ok &= check("secondary session reopened", wait_for(
            lambda: "re-reading 'MockB'" in read_log(hub_log)[-4000:], 8))
        ok &= check("fresh snapshot arrived", wait_for(
            lambda: read_log(log_path)[mark4:].count("hub node 'MockB': radio") >= 1, 12))
        ok &= check("hash length updated in the panel", wait_for(
            lambda: text_of(info0).count("\u0445\u0435\u0448 2 \u0431.") >= 2, 12),
            text_of(info0).count("\u0445\u0435\u0448 2"))
        # the channel window: per-node manager with combos and slot lists
        u.PostMessageW(st, WM_COMMAND, 1144, 0)
        hc = 0
        end = time.time() + 5
        while time.time() < end and not hc:
            hc = find_window("MeshCoreHubChansW", client.pid)
            time.sleep(0.2)
        ok &= check("channel window opens", bool(hc))
        if hc:
            src = u.GetDlgItem(hc, 1204)
            dst = u.GetDlgItem(hc, 1205)
            left = u.GetDlgItem(hc, 1202)
            right = u.GetDlgItem(hc, 1203)
            ok &= check("node combos list both nodes",
                        cb_items(src) == ["MockA *", "MockB"] and cb_items(dst) == ["MockA *", "MockB"],
                        "%r %r" % (cb_items(src), cb_items(dst)))
            ok &= check("primary slot 0 is 'mock'", wait_for(
                lambda: lb_item(left, 0) == "#0  mock", 8), lb_item(left, 0))
            ok &= check("secondary slot 0 is 'other'", wait_for(
                lambda: lb_item(right, 0) == "#0  other", 8), lb_item(right, 0))
            mark5 = len(read_log(log_path))
            u.PostMessageW(hc, WM_COMMAND, 1145, 0)   # Refresh
            ok &= check("refresh asks the secondary again", wait_for(
                lambda: "hub channels: asked the primary and 1 secondary node(s)" in read_log(log_path)[mark5:] and
                        "channels: asking 'MockB'" in read_log(log_path)[mark5:], 8))
            u.PostMessageW(hc, WM_COMMAND, 1146, 0)
        # clock sync through the hub goes to every node, not only the primary
        click_tab(st, 5)                       # Actions
        time.sleep(0.4)
        la, lb = len(out_a[0]), len(out_b[0])
        mark6 = len(read_log(log_path))
        u.PostMessageW(st, WM_COMMAND, 1081, 0)   # Sync the time
        ok &= check("time sent to MockA", wait_for(
            lambda: "time: sent to 'MockA'" in read_log(log_path)[mark6:], 5))
        ok &= check("time sent to MockB", wait_for(
            lambda: "time: sent to 'MockB'" in read_log(log_path)[mark6:], 5))
        ok &= check("clock set logged on every hub node", wait_for(
            lambda: "on every hub node" in read_log(log_path)[mark6:], 5))
        time.sleep(0.8)
        ok &= check("MockA got 0x06", "clock: client set node time" in out_a[0][la:])
        ok &= check("MockB got 0x06", "clock: client set node time" in out_b[0][lb:])
        u.PostMessageW(st, WM_COMMAND, 1016, 0)   # Close
        info = find_child_id(main_w, ID_INFO_TEXT)
        ok &= check("per-node mask in the hub block", wait_for(
            lambda: "AA 0x01" in text_of(info), 15), "ctrl=%d" % info)
        ok &= check("union refreshed on 0x8F", wait_for(
            lambda: ("union refresh after the eviction" in read_log(log_path) or
                     "deferred union refresh after the eviction" in read_log(log_path)), 12))

        # failover: kill the primary, the hub switches and the client reconnects to it
        mock_a.terminate()
        ok &= check("primary change is named", wait_for(
            lambda: "hub: primary is 'MockB'" in read_log(log_path), 40))
    finally:
        u.PostMessageW(find_window("MeshCoreMainW", client.pid), WM_COMMAND, ID_TRAY_EXIT, 0)
        end = time.time() + 10
        while time.time() < end and client.poll() is None:
            time.sleep(0.2)
        if client.poll() is None:
            client.kill()
        for m in (mock_a, mock_b):
            m.terminate()

    print("\nchecks=%d passed=%d" % (len(results), sum(1 for r in results if r)))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
