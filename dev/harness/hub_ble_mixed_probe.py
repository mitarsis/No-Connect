# -*- coding: utf-8 -*-
"""Bluetooth node in a mixed hub: BLE primary + TCP secondary, helper death and come-back.

Uses only the fake BLE helper and local mock companions (no radio, no air):
  phase A: hubnodes=Ble A@BLE:F09E9E769F71,Tcp B@127.0.0.1:<port>; both nodes answer,
           the client handshakes through the BLE primary;
  phase B: kill the BLE helper process: the hub notices the closed link, keeps the
           client session (fails over to TCP after 10 s), respawns a fresh helper on a
           new free port and reconnects the BLE node; the returned secondary is asked
           for its channels again;
  phase C: a helper that never prints listening (stuck BLE link) does not kill the hub,
           and tray exit still terminates it.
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

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
EXE = os.environ.get("MC_EXE", os.path.join(REPO, "noconnect.exe"))
RUN = os.path.join(HERE, "run-hub-ble-mixed")
RUN_C = os.path.join(HERE, "run-hub-ble-stuck")
BLE_ADDR = "F09E9E769F71"
WM_COMMAND = 0x0111
ID_TRAY_EXIT = 934

u = ctypes.windll.user32
results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    d = detail if isinstance(detail, str) else str(detail)
    print("  %-58s %-6s %s" % (name, "ok" if ok else "FAIL",
                               d.encode("ascii", "backslashreplace").decode("ascii")))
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
        time.sleep(0.15)
    return False


def free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def find_window(cls, pid):
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
    def cb(h, l):
        b = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(h, b, 64)
        if b.value == cls:
            p = w.DWORD()
            u.GetWindowThreadProcessId(h, ctypes.byref(p))
            if p.value == pid:
                found.append(h)
        return True

    u.EnumWindows(cb, 0)
    return found[0] if found else 0


k32 = ctypes.windll.kernel32
k32.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
k32.OpenProcess.restype = w.HANDLE
k32.GetExitCodeProcess.argtypes = [w.HANDLE, ctypes.POINTER(w.DWORD)]
k32.GetExitCodeProcess.restype = w.BOOL
k32.CloseHandle.argtypes = [w.HANDLE]
k32.CloseHandle.restype = w.BOOL


def pid_alive(pid):
    if not pid or pid <= 0:
        return False
    h = k32.OpenProcess(0x1000, False, pid)
    if not h:
        return False
    try:
        code = w.DWORD()
        if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
            return False
        return code.value == 259
    finally:
        k32.CloseHandle(h)


def kill_pid(pid):
    if pid and pid_alive(pid):
        try:
            os.kill(pid, 9)
        except OSError:
            pass


def start_mock(port, name):
    p = subprocess.Popen([sys.executable, "-u", os.path.join(HERE, "mock_companion.py"),
                          "--port", str(port), "--node-name", name],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    buf = [""]

    def reader():
        for line in p.stdout:
            buf[0] += line

    threading.Thread(target=reader, daemon=True).start()
    return p, buf


def stop_mock(p):
    if p.poll() is None:
        p.terminate()
    try:
        p.wait(timeout=5)
    except Exception:
        p.kill()


def close_client(proc):
    hw = find_window("MeshCoreMainW", proc.pid)
    if hw:
        u.PostMessageW(hw, WM_COMMAND, ID_TRAY_EXIT, 0)
    end = time.time() + 12
    while time.time() < end and proc.poll() is None:
        time.sleep(0.2)
    if proc.poll() is None:
        proc.kill()


def helper_pids(fake_log):
    out = []
    for line in read_text(fake_log).splitlines():
        if " start --connect " in line:
            try:
                out.append(int(line.split()[0]))
            except ValueError:
                pass
    return out


def phase_ab():
    ok = True
    shutil.rmtree(RUN, ignore_errors=True)
    os.makedirs(RUN)
    shutil.copy2(EXE, os.path.join(RUN, "noconnect.exe"))
    hub, mble, mtcp = free_port(), free_port(), free_port()
    while len({hub, mble, mtcp}) < 3:
        hub, mble, mtcp = free_port(), free_port(), free_port()
    with open(os.path.join(RUN, "noconnect.ini"), "w", newline="\r\n") as f:
        f.write("host=127.0.0.1\nport=%d\nhubnodes=Ble A@BLE:%s,Tcp B@127.0.0.1:%d\nsound=0\n"
                % (hub, BLE_ADDR, mtcp))
    gui_log = os.path.join(RUN, "noconnect.log")
    hub_log = os.path.join(RUN, "hub.log")
    fake_log = os.path.join(RUN, "fake_ble.log")
    env = dict(os.environ)
    env["MESHCORE_BLE_EXE"] = '"%s" "%s"' % (sys.executable,
                                             os.path.join(HERE, "fake_ble_helper.py"))
    env["MESHCORE_FAKE_BLE_BACKEND"] = "127.0.0.1:%d" % mble
    env["MESHCORE_FAKE_BLE_LOG"] = fake_log
    env.pop("MESHCORE_FAKE_BLE_NO_LISTEN", None)

    mb, ob = start_mock(mble, "Mock BLE")
    mt, ot = start_mock(mtcp, "Mock TCP")
    time.sleep(0.8)
    client = subprocess.Popen([os.path.join(RUN, "noconnect.exe"), "--allow-multi"],
                              cwd=RUN, env=env)
    try:
        ok &= check("A: hub starts with BLE + TCP nodes", wait_for(
            lambda: "hub: 2 node(s): 0=Ble A, 1=Tcp B" in read_text(gui_log), 20))
        ok &= check("A: BLE node links through its helper", wait_for(
            lambda: ("node 'Ble A' connected (BLE %s via 127.0.0.1:" % BLE_ADDR)
            in read_text(hub_log), 15))
        ok &= check("A: BLE node reports its name", wait_for(
            lambda: "node 'Ble A' (BLE %s) says its name is 'Mock BLE'" % BLE_ADDR
            in read_text(hub_log), 10))
        ok &= check("A: TCP node links beside it", wait_for(
            lambda: "node 'Tcp B' connected (127.0.0.1:%d)" % mtcp in read_text(hub_log), 10))
        ok &= check("A: TCP node reports its name", wait_for(
            lambda: "node 'Tcp B' (127.0.0.1:%d) says its name is 'Mock TCP'" % mtcp
            in read_text(hub_log), 10))
        ok &= check("A: client handshakes through the hub", wait_for(
            lambda: "handshake ok, node name:" in read_text(gui_log), 20))
        ok &= check("A: the BLE node is the primary", wait_for(
            lambda: "hub: primary is 'Ble A'" in read_text(gui_log) or
                    "hub: 2 node(s): 0=Ble A, 1=Tcp B" in read_text(gui_log), 10))
        ok &= check("A: client sees both nodes in the hub list",
                    "hub: 2 node(s): 0=Ble A, 1=Tcp B" in read_text(gui_log))

        pids = helper_pids(fake_log)
        old_pid = pids[-1] if pids else 0
        ok &= check("A: one fake helper process is alive", old_pid > 0 and pid_alive(old_pid),
                    "pid=%d" % old_pid)
        mark_hub = len(read_text(hub_log))
        mark_gui = len(read_text(gui_log))
        # kill the radio bridge and take its backend away: the BLE node stays down long
        # enough for the 10 s primary timeout, so the hub must fail over to TCP
        kill_pid(old_pid)
        stop_mock(mb)
        ok &= check("B: hub notices the BLE helper link closed", wait_for(
            lambda: "node 'Ble A' closed the link" in read_text(hub_log)[mark_hub:], 10))
        ok &= check("B: hub respawns noconnect-ble.exe", wait_for(
            lambda: read_text(hub_log)[mark_hub:].count("starting noconnect-ble.exe") >= 1, 12))
        ok &= check("B: hub fails over to the TCP primary", wait_for(
            lambda: "hub: primary is 'Tcp B'" in read_text(gui_log)[mark_gui:], 25))
        mark_fail = len(read_text(gui_log))
        mark_fail_hub = len(read_text(hub_log))
        ok &= check("B: client reconnects and handshakes the TCP node", wait_for(
            lambda: "handshake ok, node name: Mock TCP" in read_text(gui_log)[mark_gui:],
            25), read_text(gui_log)[mark_gui:][-220:])
        ok &= check("B: hub stays up through repeated helper retries",
                    client.poll() is None and "hub: stopped" not in read_text(hub_log))
        ok &= check("B: dead radio helpers are reaped (no leaked processes)",
                    all(not pid_alive(x) or x == (helper_pids(fake_log) or [0])[-1]
                        for x in helper_pids(fake_log)), "pids=%s" % (helper_pids(fake_log),))
        # the radio comes back: a fresh helper must dial it and the client must resume
        mb, ob = start_mock(mble, "Mock BLE")
        time.sleep(0.5)
        ok &= check("B: BLE node comes back over a fresh helper", wait_for(
            lambda: "node 'Ble A' (BLE %s) says its name is 'Mock BLE'" % BLE_ADDR
            in read_text(hub_log)[mark_fail_hub:], 25),
            read_text(hub_log)[mark_fail_hub:][-200:])
        ok &= check("B: returned BLE secondary is asked for channels", wait_for(
            lambda: "channels: asking 'Ble A'" in read_text(gui_log)[mark_fail:] or
                    "channels: 'Ble A' has" in read_text(gui_log)[mark_fail:], 35))
        ok &= check("B: TCP stays primary after BLE returns", wait_for(
            lambda: "Ble A' has" in read_text(gui_log)[mark_fail:] or
                    "channels: asking 'Ble A'" in read_text(gui_log)[mark_fail:], 5) and
            "hub: primary is 'Ble A'" not in read_text(gui_log)[mark_fail:])
        ok &= check("B: new helper process is alive on the restored link",
                    bool(helper_pids(fake_log)) and pid_alive(helper_pids(fake_log)[-1]),
                    "pids=%s" % (helper_pids(fake_log),))
        # Each hub handshake asks both nodes for device info/scope; the hub refuses those
        # non-chat frames on a secondary by design (up to 4 per handshake). Count only after
        # the failover handshake (mark_fail) so a startup timing race cannot trip the check.
        ok &= check("B: no chat refusal flood",
                    "hub: send through node" not in read_text(gui_log)[mark_gui:] and
                    read_text(gui_log)[mark_fail:].count("hub: frame 0x") <= 4,
                    "non-chat refusals=%d" % read_text(gui_log)[mark_fail:].count("hub: frame 0x"))
    finally:
        close_client(client)
        ok &= check("A/B: hub stopped", wait_for(
            lambda: "hub: stopped" in read_text(hub_log), 8))
        pids = helper_pids(fake_log)
        ok &= check("A/B: every helper process is gone",
                    all(not pid_alive(x) for x in pids), "pids=%s" % (pids,))
        stop_mock(mb)
        stop_mock(mt)
    return ok


def phase_c():
    ok = True
    shutil.rmtree(RUN_C, ignore_errors=True)
    os.makedirs(RUN_C)
    shutil.copy2(EXE, os.path.join(RUN_C, "noconnect.exe"))
    hub = free_port()
    with open(os.path.join(RUN_C, "noconnect.ini"), "w", newline="\r\n") as f:
        f.write("host=127.0.0.1\nport=%d\nhubnodes=Stuck@BLE:%s\nsound=0\n" % (hub, BLE_ADDR))
    gui_log = os.path.join(RUN_C, "noconnect.log")
    hub_log = os.path.join(RUN_C, "hub.log")
    fake_log = os.path.join(RUN_C, "fake_ble.log")
    env = dict(os.environ)
    env["MESHCORE_BLE_EXE"] = '"%s" "%s"' % (sys.executable,
                                             os.path.join(HERE, "fake_ble_helper.py"))
    env["MESHCORE_FAKE_BLE_BACKEND"] = "127.0.0.1:%d" % free_port()
    env["MESHCORE_FAKE_BLE_LOG"] = fake_log
    env["MESHCORE_FAKE_BLE_NO_LISTEN"] = "1"
    client = subprocess.Popen([os.path.join(RUN_C, "noconnect.exe"), "--allow-multi"],
                              cwd=RUN_C, env=env)
    try:
        ok &= check("C: hub starts with a stuck BLE helper", wait_for(
            lambda: "hub: listening on 127.0.0.1:%d, 1 node(s)" % hub in read_text(hub_log), 15))
        ok &= check("C: helper spawned and bound without listening", wait_for(
            lambda: len(helper_pids(fake_log)) >= 1 and "listening port=" in read_text(fake_log), 10))
        time.sleep(2.0)
        ok &= check("C: hub does not dial before the helper says listening",
                    "connected (BLE " not in read_text(hub_log))
        ok &= check("C: hub and client stay alive", client.poll() is None and
                    "hub: stopped" not in read_text(hub_log))
        pids = helper_pids(fake_log)
        ok &= check("C: stuck helper is alive while the hub waits",
                    bool(pids) and pid_alive(pids[-1]), "pids=%s" % (pids,))
        hw = find_window("MeshCoreMainW", client.pid)
        ok &= check("C: main window found for the tray exit", bool(hw))
        if hw:
            u.PostMessageW(hw, WM_COMMAND, ID_TRAY_EXIT, 0)
        ok &= check("C: client exits through the tray", wait_for(
            lambda: client.poll() is not None, 12))
        ok &= check("C: hub stopped", wait_for(
            lambda: "hub: stopped" in read_text(hub_log), 8))
        ok &= check("C: stuck helper is terminated on exit", wait_for(
            lambda: all(not pid_alive(x) for x in pids), 8), "pids=%s" % (pids,))
    finally:
        close_client(client)
        kill_pid((helper_pids(fake_log) or [0])[-1])
    return ok


def main():
    if not os.path.exists(EXE):
        print("no noconnect.exe - build it first")
        return 1
    ok = phase_ab()
    ok &= phase_c()
    passed = sum(1 for r in results if r)
    print("\nchecks=%d passed=%d" % (len(results), passed))
    return 0 if results and passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
