# -*- coding: utf-8 -*-
"""Delivery regressions for audit findings 6 and 7 (no radio, localhost mocks only).

Phase A (finding 6): two hub nodes, one primary and one secondary.  An incoming DM through
each node pins the contact's reply route.  A reply through the secondary must reach the
client's pending table with its node context: MSG_SENT and ACK from a secondary are
forwarded wrapped, tags are matched per route (both mocks use the same tag number), each
contact is confirmed in its own slot, and neither message is retried or queued.

Phase B (finding 7): one companion with scripted MSG_SENT/ACK delays reproduces the audit
table: M1 gets a tag, M2 is delayed, M1 is ACKed and frees slot 0, M3 takes slot 0 before
M2's MSG_SENT arrives.  The delayed tag must go to M2 (slot 1), and M3 must wait for its
own ACK.

    python dev/harness/hub_dm_probe.py
"""
import ctypes
import ctypes.wintypes as w
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time

import winfind

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
EXE = os.environ.get("MC_EXE", os.path.join(REPO, "noconnect.exe"))
RUN_A = os.path.join(HERE, "run-hub-dm-a")
RUN_B = os.path.join(HERE, "run-hub-dm-b")

u = ctypes.windll.user32
WM_COMMAND = 0x0111
WM_SETTEXT = 0x000C
ID_CHAT_INPUT = 941
ID_CHAT_SEND = 942
ID_TRAY_EXIT = 934
ID_CTX_OPENCHAT = 9010
PANE_OFF = 0

results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    d = detail if isinstance(detail, str) else str(detail)
    print("  %-54s %-6s %s" % (name, "ok" if ok else "FAIL",
                               d.encode("ascii", "backslashreplace").decode("ascii")))
    return bool(ok)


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


def class_windows(cls, pid):
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
    def cb(h, l):
        p = w.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(p))
        b = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(h, b, 64)
        if p.value == pid and b.value == cls:
            found.append(h)
        return True

    u.EnumWindows(cb, 0)
    return found


def close_client(proc):
    h = winfind.main_window(proc.pid)
    if h:
        u.PostMessageW(h, WM_COMMAND, ID_TRAY_EXIT, 0)
    end = time.time() + 12
    while time.time() < end and proc.poll() is None:
        time.sleep(0.1)
    if proc.poll() is None:
        proc.kill()


def read_mock_out(buf):
    return "".join(buf)


def start_mock(port, name, extra=()):
    p = subprocess.Popen([sys.executable, "-u", os.path.join(HERE, "mock_companion.py"),
                          "--port", str(port), "--node-name", name] + list(extra),
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    lines = []

    def reader():
        for line in p.stdout:
            lines.append(line)

    threading.Thread(target=reader, daemon=True).start()
    return p, lines


def stop_mock(p):
    if p.poll() is None:
        p.terminate()
    try:
        p.wait(timeout=5)
    except Exception:
        p.kill()


def contact_index(run, prefix, timeout=15):
    path = os.path.join(run, "noconnect-contacts.txt")
    end = time.time() + timeout
    while time.time() < end:
        txt = read_text(path)
        n = 0
        for line in txt.splitlines():
            if not line.startswith("contact "):
                continue
            parts = line.split()
            if len(parts) > 1 and parts[1].startswith(prefix):
                return n
            n += 1
        time.sleep(0.2)
    return -1


def open_chat(pid, ci, known):
    u.PostMessageW(winfind.main_window(pid), WM_COMMAND, ID_CTX_OPENCHAT, ci)
    end = time.time() + 8
    while time.time() < end:
        for h in class_windows("MeshCoreChatW", pid):
            if h not in known:
                return h
        time.sleep(0.1)
    return 0


def send_in_chat(pid, chat, text):
    inp = u.GetDlgItem(chat, ID_CHAT_INPUT)
    if not inp:
        return False
    buf = ctypes.create_unicode_buffer(text)
    u.SendMessageW(inp, WM_SETTEXT, 0, ctypes.byref(buf))
    u.PostMessageW(chat, WM_COMMAND, ID_CHAT_SEND, 0)
    return True


def pending_for(log, contact):
    m = re.findall(r"dm: pending slot=(\d+) contact='%s'" % re.escape(contact), log)
    return int(m[-1]) if m else -1


def ack_pending(log, route, tag="5a5a0001"):
    m = re.findall(r"ack tag=%s .*?route=%d \(pending=(\d+)\)" % (tag, route), log)
    return int(m[-1]) if m else -1


def dm_sent_has(log, route, tag, slot):
    # dm sent: route=1 tag=5a5a0001 timeout=15000 ms slot=0
    pat = r"dm sent: route=%d tag=%s timeout=\d+ ms slot=%d" % (route, tag, slot)
    return re.search(pat, log) is not None


def phase_a():
    ok = True
    shutil.rmtree(RUN_A, ignore_errors=True)
    os.makedirs(RUN_A)
    shutil.copy2(EXE, os.path.join(RUN_A, "noconnect.exe"))
    hub, pa, pb = free_port(), free_port(), free_port()
    while len({hub, pa, pb}) < 3:
        hub, pa, pb = free_port(), free_port(), free_port()
    with open(os.path.join(RUN_A, "noconnect.ini"), "w", newline="\r\n") as f:
        f.write("host=127.0.0.1\nport=%d\n"
                "hubnodes=NodeA@127.0.0.1:%d,NodeB@127.0.0.1:%d\n"
                "sound=0\nlang=ru\npane=%d\n" % (hub, pa, pb, PANE_OFF))
    gui_log = os.path.join(RUN_A, "noconnect.log")
    hub_log = os.path.join(RUN_A, "hub.log")
    # the hub connects its nodes before the client attaches: delay the pushes so the
    # client already holds the contact table and can pin the reply source
    ma, out_a = start_mock(pa, "NodeA", ["--push-dm", "111111111111=hello from A",
                                          "--push-dm-delay", "8"])
    # NodeB holds its ACK for 1.5 s: both pending sends use tag 5A5A0001 at once, and
    # NodeA's immediate ACK must only confirm NodeA's dialog, not the older NodeB slot
    mb, out_b = start_mock(pb, "NodeB", ["--push-dm", "222222222222=hello from B",
                                          "--push-dm-delay", "8",
                                          "--dm-ack-delay", "1.5"])
    time.sleep(0.6)
    app = subprocess.Popen([os.path.join(RUN_A, "noconnect.exe"), "--allow-multi"], cwd=RUN_A)
    try:
        ok &= check("A: hub names both nodes",
                    wait_for(lambda: "hub: 2 node(s): 0=NodeA, 1=NodeB" in read_text(gui_log), 25))
        ok &= check("A: both mocks reached the handshake",
                    wait_for(lambda: "app start" in read_mock_out(out_a) and
                             "app start" in read_mock_out(out_b), 20))
        ok &= check("A: primary DM push arrived",
                    wait_for(lambda: "dm from 111111111111" in read_text(gui_log), 20))
        ok &= check("A: secondary DM push arrived wrapped",
                    wait_for(lambda: "dm from 222222222222" in read_text(gui_log), 20))
        # let the union finish and the contact cache land
        wait_for(lambda: "contacts sync done: 3" in read_text(gui_log), 20)
        ci_rep = contact_index(RUN_A, "111111111111")
        ci_node = contact_index(RUN_A, "222222222222")
        ok &= check("A: contact indices from the cache", ci_rep >= 0 and ci_node >= 0,
                    "rep=%d node=%d" % (ci_rep, ci_node))
        known = set(class_windows("MeshCoreChatW", app.pid))
        ch_rep = open_chat(app.pid, ci_rep, known)
        known.add(ch_rep)
        ch_node = open_chat(app.pid, ci_node, known)
        ok &= check("A: both conversations opened", bool(ch_rep and ch_node),
                    "rep=%s node=%s" % (bool(ch_rep), bool(ch_node)))
        mark = len(read_text(gui_log))
        mhub = len(read_text(hub_log))
        # NodeB's reply goes first (slot 0), NodeA's second (slot 1); NodeA's ACK is
        # immediate while NodeB's ACK is delayed, so a route-blind matcher swaps them
        send_in_chat(app.pid, ch_node, "reply via secondary B")
        time.sleep(0.15)
        send_in_chat(app.pid, ch_rep, "reply via primary A")
        ok &= check("A: both sends entered pending",
                    wait_for(lambda: pending_for(read_text(gui_log), "Mock repeater") >= 0 and
                             pending_for(read_text(gui_log), "Mock node") >= 0, 8))
        # both mocks start their tag counter at 5A5A0001: the ACKs collide numerically
        ok &= check("A: MSG_SENT from the secondary reached the client",
                    wait_for(lambda: "hub: MSG_SENT from 'NodeB' forwarded to the client"
                             in read_text(hub_log)[mhub:], 8))
        ok &= check("A: ACK from the secondary reached the client",
                    wait_for(lambda: "hub: ACK from 'NodeB' forwarded to the client"
                             in read_text(hub_log)[mhub:], 8))
        ok &= check("A: both routes saw their own tag",
                    wait_for(lambda: "dm sent: route=-1 tag=5a5a0001" in read_text(gui_log)[mark:]
                             and "dm sent: route=1 tag=5a5a0001" in read_text(gui_log)[mark:], 8))
        ok &= check("A: both ACKs were matched by route",
                    wait_for(lambda: "route=-1 (pending=" in read_text(gui_log)[mark:] and
                             "route=1 (pending=" in read_text(gui_log)[mark:] and
                             "ack tag=5a5a0001" in read_text(gui_log)[mark:], 8))
        body = read_text(gui_log)
        s_rep = pending_for(body, "Mock repeater")
        s_node = pending_for(body, "Mock node")
        a_rep = ack_pending(body, -1)
        a_node = ack_pending(body, 1)
        ok &= check("A: primary ACK confirmed the primary dialog", a_rep == s_rep and s_rep >= 0,
                    "ack=%d slot=%d" % (a_rep, s_rep))
        ok &= check("A: secondary ACK confirmed the secondary dialog",
                    a_node == s_node and s_node >= 0, "ack=%d slot=%d" % (a_node, s_node))
        ok &= check("A: same tag on two routes stayed in separate slots",
                    s_rep != s_node and {s_rep, s_node} == {0, 1},
                    "slots rep=%d node=%d" % (s_rep, s_node))
        ok &= check("A: route-specific MSG_SENT went to the right slots",
                    dm_sent_has(body[mark:], -1, "5a5a0001", s_rep) and
                    dm_sent_has(body[mark:], 1, "5a5a0001", s_node),
                    "slots rep=%d node=%d" % (s_rep, s_node))
        time.sleep(2.5)
        tail = read_text(gui_log)[mark:]
        ok &= check("A: no retry or queue after both ACKs",
                    "attempt 1 of 5" not in tail and "queued for later" not in tail and
                    "outq: queued" not in tail, "")
        oa = read_mock_out(out_a)
        ob = read_mock_out(out_b)
        ok &= check("A: each node received exactly one send",
                    oa.count("dm: acked tag=5a5a0001") == 1 and
                    ob.count("dm: acked tag=5a5a0001") == 1,
                    "A=%d B=%d" % (oa.count("dm: acked tag="), ob.count("dm: acked tag=")))
    finally:
        close_client(app)
        stop_mock(ma)
        stop_mock(mb)
    return ok


def phase_b():
    ok = True
    shutil.rmtree(RUN_B, ignore_errors=True)
    os.makedirs(RUN_B)
    shutil.copy2(EXE, os.path.join(RUN_B, "noconnect.exe"))
    port = free_port()
    with open(os.path.join(RUN_B, "noconnect.ini"), "w", newline="\r\n") as f:
        f.write("host=127.0.0.1\nport=%d\nsound=0\nlang=ru\npane=%d\n" % (port, PANE_OFF))
    gui_log = os.path.join(RUN_B, "noconnect.log")
    mock, out = start_mock(port, "Mock node",
                           ["--dm-sent-delay", "0,3.0,0",
                            "--dm-ack-delay", "1.2,0,1.5"])
    time.sleep(0.6)
    app = subprocess.Popen([os.path.join(RUN_B, "noconnect.exe"), "--allow-multi"], cwd=RUN_B)
    try:
        ok &= check("B: client linked", wait_for(lambda: "link: connected" in read_text(gui_log), 25))
        wait_for(lambda: "contacts sync done: 3" in read_text(gui_log), 20)
        ci1 = contact_index(RUN_B, "111111111111")
        ci2 = contact_index(RUN_B, "222222222222")
        ci3 = contact_index(RUN_B, "a1b2c3d4e5f6")
        ok &= check("B: three contacts resolved", min(ci1, ci2, ci3) >= 0,
                    "ci=%d,%d,%d" % (ci1, ci2, ci3))
        known = set()
        chats = []
        for ci in (ci1, ci2, ci3):
            ch = open_chat(app.pid, ci, known)
            if ch:
                known.add(ch)
            chats.append(ch)
        ok &= check("B: three conversation windows opened", all(chats),
                    "open=%d" % sum(1 for c in chats if c))
        if not all(chats):
            return False
        mark = len(read_text(gui_log))
        send_in_chat(app.pid, chats[0], "M1 first")
        ok &= check("B: M1 took slot 0 and got tag 1",
                    wait_for(lambda: pending_for(read_text(gui_log)[mark:], "Mock repeater") == 0 and
                             dm_sent_has(read_text(gui_log)[mark:], -1, "5a5a0001", 0), 8))
        send_in_chat(app.pid, chats[1], "M2 delayed")
        ok &= check("B: M2 took slot 1 while M1 still holds slot 0",
                    wait_for(lambda: pending_for(read_text(gui_log)[mark:], "Mock node") == 1, 6))
        ok &= check("B: M1 was ACKed and slot 0 freed",
                    wait_for(lambda: "ack tag=5a5a0001" in read_text(gui_log)[mark:] and
                             ack_pending(read_text(gui_log)[mark:], -1, "5a5a0001") == 0, 6))
        send_in_chat(app.pid, chats[2], "M3 reuses slot 0")
        ok &= check("B: M3 reused slot 0 before M2's MSG_SENT",
                    wait_for(lambda: pending_for(read_text(gui_log)[mark:], "Mock room") == 0 and
                             "dm sent: route=-1 tag=5a5a0002" not in read_text(gui_log)[mark:], 2.2))
        ok &= check("B: delayed MSG_SENT tag went to M2 (slot 1), not M3",
                    wait_for(lambda: dm_sent_has(read_text(gui_log)[mark:], -1, "5a5a0002", 1), 8))
        ok &= check("B: M2 ACK confirmed slot 1",
                    wait_for(lambda: ack_pending(read_text(gui_log)[mark:], -1, "5a5a0002") == 1, 5))
        body = read_text(gui_log)[mark:]
        ok &= check("B: M3 got its own tag in slot 0",
                    wait_for(lambda: dm_sent_has(read_text(gui_log)[mark:], -1, "5a5a0003", 0), 4))
        early = "ack tag=5a5a0003" in read_text(gui_log)[mark:]
        ok &= check("B: M3 was still waiting before its own delayed ACK", not early)
        ok &= check("B: M3 ACK then confirmed slot 0",
                    wait_for(lambda: ack_pending(read_text(gui_log)[mark:], -1, "5a5a0003") == 0, 6))
        time.sleep(1.2)
        tail = read_text(gui_log)[mark:]
        ok &= check("B: no retry or queue during the scripted exchange",
                    "attempt 1 of 5" not in tail and "queued for later" not in tail and
                    "outq: queued" not in tail)
        ok &= check("B: mock received all three sends", read_mock_out(out).count("dm: acked tag=") == 3,
                    "count=%d" % read_mock_out(out).count("dm: acked tag="))
    finally:
        close_client(app)
        stop_mock(mock)
    return ok


def main():
    ok = True
    ok &= phase_a()
    ok &= phase_b()
    passed = sum(1 for r in results if r)
    print("\nchecks=%d passed=%d" % (len(results), passed))
    return 0 if results and passed == len(results) and ok else 1


if __name__ == "__main__":
    sys.exit(main())
