# -*- coding: utf-8 -*-
"""Connection-mode separation and node-outage resilience.

    python dev/harness/hub_resilience_probe.py

Phases (no radio, local mocks only):
A  hub -> direct via the Node menu stops the embedded hub, persists huboff=1,
   survives a restart, and editing the hub list while direct does not switch
   back to hub; choosing the saved hub profile returns to hub and remembers
   the direct endpoint.
B  Settings -> Connection direct stops a live hub; switching back starts it
   on the new port; changing the hub port while it runs restarts the listener.
C  a TCP endpoint that accepts but never sends SELF_INFO is dropped by the
   handshake timeout and the Node-menu switch rolls back to the working node.
D  a primary node whose TCP stays open but stops answering is detected by the
   hub keepalive and the hub fails over to the secondary.
"""
import ctypes
import ctypes.wintypes as w
import os
import select
import shutil
import socket
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
EXE = os.environ.get("MC_EXE", os.path.join(REPO, "noconnect.exe"))

WM_COMMAND = 0x0111
WM_SETTEXT = 0x000C
ID_SET_OPEN = 1003
ID_SET_HOST = 1010
ID_SET_PORT = 1011
ID_SET_APPLY_CONN = 1012
ID_SET_TAB = 1017
ID_SET_CLOSE = 1016
ID_SET_HUB_LIST = 1123
ID_SET_HUB_NAME = 1124
ID_SET_HUB_SAVE = 1127
ID_SET_MODE_DIRECT = 1156
ID_SET_MODE_HUB = 1157
ID_SET_MODE_HINT = 1158
ID_SET_HUB_USE = 1131
ID_SET_TAB = 1017
ID_NODE_BASE = 9100
ID_TRAY_EXIT = 934

u = ctypes.windll.user32
results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print("  %-58s %-6s %s" % (name, "ok" if ok else "FAIL",
                               str(detail).encode("ascii", "backslashreplace").decode("ascii")))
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
        time.sleep(0.2)
    return False


def free_port(host="127.0.0.1"):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind((host, 0))
    p = s.getsockname()[1]
    s.close()
    return p


def port_open(host, port, timeout=0.35):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect((host, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def find_windows(cls, pid=None):
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
    def cb(h, l):
        b = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(h, b, 64)
        if b.value == cls:
            p = w.DWORD()
            u.GetWindowThreadProcessId(h, ctypes.byref(p))
            if pid is None or p.value == pid:
                found.append(h)
        return True

    u.EnumWindows(cb, 0)
    return found


def find_window(cls, pid=None):
    found = find_windows(cls, pid)
    return found[0] if found else 0


def text_of(h):
    if not h:
        return ""
    n = u.SendMessageW(h, 0x000E, 0, 0)
    buf = ctypes.create_unicode_buffer(n + 2)
    u.SendMessageW(h, 0x000D, n + 1, buf)
    return buf.value


def set_text(h, s):
    buf = ctypes.create_unicode_buffer(s)
    u.SendMessageW(h, WM_SETTEXT, 0, buf)


def start_mock(host, port, name):
    p = subprocess.Popen([sys.executable, "-u", os.path.join(HERE, "mock_companion.py"),
                          "--host", host, "--port", str(port), "--node-name", name],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    threading.Thread(target=lambda: [None for _ in p.stdout], daemon=True).start()
    return p


def stop_mock(p):
    if p is None:
        return
    if p.poll() is None:
        p.terminate()
    try:
        p.wait(timeout=5)
    except Exception:
        p.kill()


def launch(run, ini, fresh=True):
    if fresh:
        shutil.rmtree(run, ignore_errors=True)
        os.makedirs(run)
        shutil.copy2(EXE, os.path.join(run, "noconnect.exe"))
        with open(os.path.join(run, "noconnect.ini"), "w", newline="\r\n") as f:
            f.write(ini)
    for name in ("noconnect.log", "hub.log"):
        try:
            os.remove(os.path.join(run, name))
        except OSError:
            pass
    return subprocess.Popen([os.path.join(run, "noconnect.exe"), "--allow-multi"], cwd=run)


def close_client(proc):
    if proc is None:
        return
    hw = find_window("MeshCoreMainW", proc.pid)
    if hw:
        u.PostMessageW(hw, WM_COMMAND, ID_TRAY_EXIT, 0)
    end = time.time() + 10
    while time.time() < end and proc.poll() is None:
        time.sleep(0.2)
    if proc.poll() is None:
        proc.kill()


def open_settings(pid):
    main = find_window("MeshCoreMainW", pid)
    if not main:
        return 0
    u.PostMessageW(main, WM_COMMAND, ID_SET_OPEN, 0)
    end = time.time() + 10
    st = 0
    while time.time() < end and not st:
        st = find_window("MeshCoreSettingsW", pid)
        if not st:
            time.sleep(0.2)
    return st


def list_row(st, idx):
    lb = u.GetDlgItem(st, ID_SET_HUB_LIST)
    buf = ctypes.create_unicode_buffer(320)
    u.SendMessageW(lb, 0x0189, idx, buf)            # LB_GETTEXT
    return buf.value


def radio_state(st, cid):
    return u.SendMessageW(u.GetDlgItem(st, cid), 0x00F0, 0, 0)     # BM_GETCHECK


def click_tab(st, idx):
    tab = u.GetDlgItem(st, ID_SET_TAB)
    x, y = idx * 80 + 40, 15
    lp = (y << 16) | x
    u.PostMessageW(tab, 0x0201, 1, lp)
    u.PostMessageW(tab, 0x0202, 0, lp)


def ini_value(path, key):
    for line in read_text(path).splitlines():
        if line.startswith(key + "="):
            return line.split("=", 1)[1]
    return None


class SilentServer(threading.Thread):
    """accepts TCP and holds every socket open without sending a single byte"""
    def __init__(self, host, port):
        super().__init__(daemon=True)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((host, port))
        self.sock.listen(8)
        self.sock.settimeout(0.2)
        self.stop = False
        self.held = []

    def run(self):
        while not self.stop:
            try:
                c, _ = self.sock.accept()
                self.held.append(c)
            except socket.timeout:
                continue
            except OSError:
                break

    def shutdown(self):
        self.stop = True
        try:
            self.sock.close()
        except OSError:
            pass
        for c in self.held:
            try:
                c.close()
            except OSError:
                pass


class MuteProxy(threading.Thread):
    """forwards one TCP endpoint to the mock; mute() stops forwarding and closes the
    listener while keeping the established sockets open (a zombie TCP session)."""
    def __init__(self, target_host, target_port):
        super().__init__(daemon=True)
        self.ls = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.ls.bind(("127.0.0.1", 0))
        self.port = self.ls.getsockname()[1]
        self.ls.listen(8)
        self.ls.settimeout(0.2)
        self.target = (target_host, target_port)
        self.muted = False
        self.stop = False
        self.lock = threading.Lock()
        self.socks = []

    def run(self):
        while not self.stop and not self.muted:
            try:
                c, _ = self.ls.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                r = socket.create_connection(self.target, timeout=2)
            except OSError:
                try:
                    c.close()
                except OSError:
                    pass
                continue
            with self.lock:
                self.socks.extend([c, r])
            threading.Thread(target=self.pipe, args=(c, r), daemon=True).start()
            threading.Thread(target=self.pipe, args=(r, c), daemon=True).start()

    def pipe(self, src, dst):
        while not self.stop:
            if self.muted:
                time.sleep(0.05)
                continue
            try:
                rd, _, _ = select.select([src], [], [], 0.05)
            except (OSError, ValueError):
                break
            if not rd:
                continue
            if self.muted:
                continue
            try:
                data = src.recv(4096)
            except OSError:
                break
            if not data:
                break
            if self.muted:
                continue
            try:
                dst.sendall(data)
            except OSError:
                break

    def mute(self):
        self.muted = True
        try:
            self.ls.close()
        except OSError:
            pass

    def shutdown(self):
        self.stop = True
        try:
            self.ls.close()
        except OSError:
            pass
        with self.lock:
            for s in self.socks:
                try:
                    s.close()
                except OSError:
                    pass


def phase_a():
    print("A: hub -> direct via Node menu, restart, no hijack, back to hub")
    ok = True
    run = os.path.join(HERE, "run-hub-res-a")
    pa, pb, pc, hub = free_port(), free_port(), free_port("127.0.0.2"), free_port()
    while len({pa, pb, pc, hub}) < 4:
        pa, pb, pc, hub = free_port(), free_port(), free_port("127.0.0.2"), free_port()
    ma = start_mock("127.0.0.1", pa, "Node_A")
    mb = start_mock("127.0.0.1", pb, "Node_B")
    mc = start_mock("127.0.0.2", pc, "DirectC")
    time.sleep(0.8)
    ini = ("host=127.0.0.1\nport=%d\n"
           "hubnodes=Node_A@127.0.0.1:%d,Node_B@127.0.0.1:%d\n"
           "saved=DirectC|127.0.0.2|%d\nsound=0\nlang=ru\n" % (hub, pa, pb, pc))
    client = launch(run, ini)
    log = os.path.join(run, "noconnect.log")
    hub_log = os.path.join(run, "hub.log")
    ini_path = os.path.join(run, "noconnect.ini")
    try:
        ok &= check("A: embedded hub starts with 2 nodes", wait_for(
            lambda: "hub: 2 node(s): 0=Node_A, 1=Node_B" in read_text(log), 20))
        ok &= check("A: client connected through the hub", wait_for(
            lambda: "handshake ok, node name: Node_A" in read_text(log), 20))
        ok &= check("A: status bar names the hub and primary", wait_for(
            lambda: "link: status 'Хаб · 2 узла · на связи 2 · главный Node_A'" in read_text(log), 8))
        st0 = open_settings(client.pid)
        click_tab(st0, 1)
        wait_for(lambda: "settings: tab 1" in read_text(log), 4)
        ok &= check("A: Connection shows mode radios, Hub selected",
                    radio_state(st0, ID_SET_MODE_HUB) == 1 and
                    radio_state(st0, ID_SET_MODE_DIRECT) == 0 and
                    "Режим: хаб" in text_of(u.GetDlgItem(st0, ID_SET_MODE_HINT)),
                    text_of(u.GetDlgItem(st0, ID_SET_MODE_HINT)))
        u.PostMessageW(st0, WM_COMMAND, 1016, 0)     # ID_SET_CLOSE
        time.sleep(0.4)
        mark = read_text(log)
        u.PostMessageW(find_window("MeshCoreMainW", client.pid), WM_COMMAND, ID_NODE_BASE, 0)
        ok &= check("A: Node menu switches to the direct profile", wait_for(
            lambda: "nodes: switching to 'DirectC' (127.0.0.2:%d) directly" % pc in read_text(log), 8))
        ok &= check("A: leaving hub stops the embedded hub", wait_for(
            lambda: "hub: stopped, the client takes the radio directly" in read_text(log)[len(mark):], 8))
        ok &= check("A: direct node answers", wait_for(
            lambda: "handshake ok, node name: DirectC" in read_text(log)[len(mark):], 15))
        ok &= check("A: hub port is closed", wait_for(lambda: not port_open("127.0.0.1", hub), 5))
        txt = read_text(ini_path)
        ok &= check("A: ini host/port are direct", "host=127.0.0.2\nport=%d\n" % pc in txt.replace("\r\n", "\n"),
                    txt.split("hubnodes=")[0].strip().replace("\n", " | "))
        ok &= check("A: ini huboff=1", "huboff=1" in txt)
        ok &= check("A: hub node list kept", "hubnodes=Node_A@127.0.0.1:%d,Node_B@127.0.0.1:%d" % (pa, pb) in txt)
        close_client(client)
        # the mock serves one connection at a time; give the restarted client a fresh one
        stop_mock(mc)
        time.sleep(0.3)
        mc = start_mock("127.0.0.2", pc, "DirectC")
        time.sleep(0.8)
        client = launch(run, None, fresh=False)
        ok &= check("A: direct survives a restart", wait_for(
            lambda: "handshake ok, node name: DirectC" in read_text(log), 20))
        fresh_txt = read_text(log)
        ok &= check("A: restart loaded huboff=1", "conn: huboff=1" in fresh_txt)
        ok &= check("A: restart did not auto-enter hub",
                    "hubnodes list has 2+ nodes" not in fresh_txt and
                    "starting the embedded hub" not in fresh_txt)
        ok &= check("A: status bar names the direct node", wait_for(
            lambda: "link: status 'Узел · DirectC · TCP 127.0.0.2:%d'" % pc in read_text(log), 8))
        # editing the hub list while direct must not steal the live direct link
        st = open_settings(client.pid)
        ok &= check("A: settings opens", bool(st))
        click_tab(st, 1)
        time.sleep(0.4)
        ok &= check("A: Connection shows direct mode selected",
                    radio_state(st, ID_SET_MODE_DIRECT) == 1 and
                    radio_state(st, ID_SET_MODE_HUB) == 0 and
                    "Режим: обычный узел" in text_of(u.GetDlgItem(st, ID_SET_MODE_HINT)),
                    text_of(u.GetDlgItem(st, ID_SET_MODE_HINT)))
        mark = len(read_text(log))
        click_tab(st, 3)
        wait_for(lambda: "settings: tab 3" in read_text(log)[mark:], 4)
        lb = u.GetDlgItem(st, ID_SET_HUB_LIST)
        u.SendMessageW(lb, 0x0186, 0, 0)            # LB_SETCURSEL -> 0
        u.SendMessageW(st, WM_COMMAND, (1 << 16) | ID_SET_HUB_LIST, lb)
        set_text(u.GetDlgItem(st, ID_SET_HUB_NAME), "Node_A2")
        mark = len(read_text(log))
        u.PostMessageW(st, WM_COMMAND, ID_SET_HUB_SAVE, 0)
        ok &= check("A: hub list edit saved while direct", wait_for(
            lambda: "hub: node 0 changed" in read_text(log)[mark:], 8))
        ok &= check("A: list edit did not switch to hub", wait_for(
            lambda: "hub: node list saved; hub mode is off" in read_text(log)[mark:], 8))
        ok &= check("A: direct link stayed up during the edit",
                    "hub: hub list has 2+ nodes" not in read_text(log)[mark:] and
                    "starting the embedded hub" not in read_text(log)[mark:])
        ok &= check("A: ini still direct + huboff=1",
                    "host=127.0.0.2\nport=%d\n" % pc in read_text(ini_path).replace("\r\n", "\n") and
                    "huboff=1" in read_text(ini_path) and
                    "hubnodes=Node_A2@127.0.0.1:%d,Node_B@127.0.0.1:%d" % (pa, pb) in read_text(ini_path))
        # the saved hub profile is index 1 (DirectC is 0, hub was appended)
        mark = len(read_text(log))
        u.PostMessageW(find_window("MeshCoreMainW", client.pid), WM_COMMAND, ID_NODE_BASE + 1, 0)
        ok &= check("A: saved hub profile switches back to hub", wait_for(
            lambda: "via hub" in read_text(log)[mark:] and
                    "starting the embedded hub from hubnodes=" in read_text(log)[mark:], 12))
        ok &= check("A: hub link works again", wait_for(
            lambda: "handshake ok, node name: Node_A" in read_text(log)[mark:], 20))
        ok &= check("A: status bar is back in hub mode", wait_for(
            lambda: "link: status 'Хаб · 3 узла · на связи 3 · главный Node_A2'"
                    in read_text(log)[mark:], 8))
        txt = read_text(ini_path)
        ok &= check("A: ini is loopback hub again", "host=127.0.0.1\nport=%d\n" % hub in txt.replace("\r\n", "\n"))
        ok &= check("A: huboff cleared and direct remembered",
                    "huboff=1" not in txt and "directhost=127.0.0.2" in txt and
                    "directport=%d" % pc in txt, [l for l in txt.splitlines() if l.startswith(("direct", "huboff"))])
    finally:
        close_client(client)
        stop_mock(ma)
        stop_mock(mb)
        stop_mock(mc)
    return ok


def phase_b():
    print("B: Settings Apply direct stops hub; hub port changes restart it")
    ok = True
    run = os.path.join(HERE, "run-hub-res-b")
    pa, pb, pc, h1, h2, h3 = (free_port(), free_port(), free_port("127.0.0.2"),
                              free_port(), free_port(), free_port())
    while len({pa, pb, pc, h1, h2, h3}) < 6:
        pa, pb, pc, h1, h2, h3 = (free_port(), free_port(), free_port("127.0.0.2"),
                                  free_port(), free_port(), free_port())
    ma = start_mock("127.0.0.1", pa, "Node_A")
    mb = start_mock("127.0.0.1", pb, "Node_B")
    mc = start_mock("127.0.0.2", pc, "DirectC")
    time.sleep(0.8)
    ini = ("host=127.0.0.1\nport=%d\nhubnodes=Node_A@127.0.0.1:%d,Node_B@127.0.0.1:%d\n"
           "sound=0\nlang=ru\n" % (h1, pa, pb))
    client = launch(run, ini)
    log = os.path.join(run, "noconnect.log")
    hub_log = os.path.join(run, "hub.log")
    ini_path = os.path.join(run, "noconnect.ini")
    try:
        ok &= check("B: hub starts on h1", wait_for(
            lambda: "hub: listening on 127.0.0.1:%d, 2 node(s)" % h1 in read_text(hub_log), 20))
        ok &= check("B: client handshakes through hub", wait_for(
            lambda: "handshake ok, node name: Node_A" in read_text(log), 20))
        st = open_settings(client.pid)
        ok &= check("B: settings opens", bool(st))
        click_tab(st, 1)
        time.sleep(0.4)
        set_text(u.GetDlgItem(st, ID_SET_HOST), "127.0.0.2")
        set_text(u.GetDlgItem(st, ID_SET_PORT), str(pc))
        mark = len(read_text(log))
        mark_hub = len(read_text(hub_log))
        u.PostMessageW(st, WM_COMMAND, ID_SET_APPLY_CONN, 0)
        ok &= check("B: Apply direct stops the embedded hub", wait_for(
            lambda: "hub: stopped, the client takes the radio directly" in read_text(log)[mark:], 10))
        ok &= check("B: hub thread really ended", wait_for(
            lambda: "hub: stopped" in read_text(hub_log)[mark_hub:], 8))
        ok &= check("B: direct node answers", wait_for(
            lambda: "handshake ok, node name: DirectC" in read_text(log)[mark:], 15))
        ok &= check("B: old hub port closed", wait_for(lambda: not port_open("127.0.0.1", h1), 5))
        ok &= check("B: status bar and radio follow direct mode", wait_for(
            lambda: "link: status 'Узел · DirectC · TCP 127.0.0.2:%d'" % pc
                    in read_text(log)[mark:] and
                    radio_state(st, ID_SET_MODE_DIRECT) == 1, 8))
        txt = read_text(ini_path)
        ok &= check("B: ini direct + huboff=1",
                    "host=127.0.0.2\nport=%d\n" % pc in txt.replace("\r\n", "\n") and "huboff=1" in txt)
        # back to hub on a new port
        set_text(u.GetDlgItem(st, ID_SET_HOST), "127.0.0.1")
        set_text(u.GetDlgItem(st, ID_SET_PORT), str(h2))
        mark = len(read_text(log))
        mark_hub = len(read_text(hub_log))
        u.PostMessageW(st, WM_COMMAND, ID_SET_APPLY_CONN, 0)
        ok &= check("B: hub starts on the new port h2", wait_for(
            lambda: "hub: listening on 127.0.0.1:%d, 2 node(s)" % h2 in read_text(hub_log)[mark_hub:], 15))
        ok &= check("B: client connects to h2", wait_for(
            lambda: "connecting to 127.0.0.1:%d" % h2 in read_text(log)[mark:] and
                    "handshake ok, node name: Node_A" in read_text(log)[mark:], 20))
        ok &= check("B: radio follows hub mode again", wait_for(
            lambda: radio_state(st, ID_SET_MODE_HUB) == 1, 5))
        txt = read_text(ini_path)
        ok &= check("B: direct memory updated, huboff cleared",
                    "host=127.0.0.1\nport=%d\n" % h2 in txt.replace("\r\n", "\n") and
                    "huboff=1" not in txt and "directhost=127.0.0.2" in txt and
                    "directport=%d" % pc in txt)
        # change the hub listen port while it is running
        mark = len(read_text(log))
        mark_hub = len(read_text(hub_log))
        set_text(u.GetDlgItem(st, ID_SET_PORT), str(h3))
        u.PostMessageW(st, WM_COMMAND, ID_SET_APPLY_CONN, 0)
        ok &= check("B: old hub stopped for the port change", wait_for(
            lambda: "hub: stopped, the client takes the radio directly" in read_text(log)[mark:], 10))
        ok &= check("B: new hub listens on h3", wait_for(
            lambda: "hub: listening on 127.0.0.1:%d, 2 node(s)" % h3 in read_text(hub_log)[mark_hub:], 15))
        ok &= check("B: client reconnects on h3", wait_for(
            lambda: "connecting to 127.0.0.1:%d" % h3 in read_text(log)[mark:] and
                    "handshake ok, node name: Node_A" in read_text(log)[mark:], 20))
        ok &= check("B: h2 no longer listens", wait_for(lambda: not port_open("127.0.0.1", h2), 5))
        ok &= check("B: ini port is h3", "port=%d\n" % h3 in read_text(ini_path).replace("\r\n", "\n"))
    finally:
        close_client(client)
        stop_mock(ma)
        stop_mock(mb)
        stop_mock(mc)
    return ok


def phase_c():
    print("C: silent TCP endpoint times out and Node-menu switch rolls back")
    ok = True
    run = os.path.join(HERE, "run-hub-res-c")
    pa, ps = free_port("127.0.0.2"), free_port("127.0.0.3")
    while pa == ps:
        ps = free_port("127.0.0.3")
    ma = start_mock("127.0.0.2", pa, "Working")
    silent = SilentServer("127.0.0.3", ps)
    silent.start()
    time.sleep(0.8)
    ini = ("host=127.0.0.2\nport=%d\n"
           "saved=Working|127.0.0.2|%d\nsaved=Silent|127.0.0.3|%d\n"
           "sound=0\nlang=ru\n" % (pa, pa, ps))
    client = launch(run, ini)
    log = os.path.join(run, "noconnect.log")
    ini_path = os.path.join(run, "noconnect.ini")
    try:
        ok &= check("C: direct working node answers", wait_for(
            lambda: "handshake ok, node name: Working" in read_text(log), 20))
        mark = read_text(log)
        u.PostMessageW(find_window("MeshCoreMainW", client.pid), WM_COMMAND, ID_NODE_BASE + 1, 0)
        ok &= check("C: switch to the silent endpoint starts", wait_for(
            lambda: "nodes: switching to 'Silent' (127.0.0.3:%d) directly" % ps in read_text(log), 8))
        # the mock serves one session; make sure the working node is ready for the rollback
        time.sleep(0.5)
        stop_mock(ma)
        time.sleep(0.3)
        ma = start_mock("127.0.0.2", pa, "Working")
        time.sleep(0.8)
        ok &= check("C: connected socket waits for SELF_INFO", wait_for(
            lambda: "connected, handshake sent" in read_text(log)[len(mark):], 8))
        ok &= check("C: handshake timeout drops it", wait_for(
            lambda: "handshake: no SELF_INFO in 8 s, reconnecting" in read_text(log)[len(mark):], 18))
        ok &= check("C: rollback returns to Working", wait_for(
            lambda: "nodes: no answer from 127.0.0.3:%d, back on '127.0.0.2'" % ps
                    in read_text(log)[len(mark):], 15))
        ok &= check("C: old node answers again", wait_for(
            lambda: "handshake ok, node name: Working" in read_text(log)[len(mark):], 15))
        ok &= check("C: silent endpoint never became live", "nodes: the switch is live" not in read_text(log)[len(mark):])
        ok &= check("C: ini restored to Working", "host=127.0.0.2\nport=%d\n" % pa in read_text(ini_path).replace("\r\n", "\n"))
    finally:
        close_client(client)
        silent.shutdown()
        stop_mock(ma)
    return ok


def phase_d():
    print("D: silently dead primary is reopened and hub fails over")
    ok = True
    run = os.path.join(HERE, "run-hub-res-d")
    pa, pb, hub = free_port(), free_port(), free_port()
    while len({pa, pb, hub}) < 3:
        pa, pb, hub = free_port(), free_port(), free_port()
    ma = start_mock("127.0.0.1", pa, "Node_A")
    mb = start_mock("127.0.0.1", pb, "Node_B")
    proxy = MuteProxy("127.0.0.1", pa)
    proxy.start()
    time.sleep(0.8)
    ini = ("host=127.0.0.1\nport=%d\n"
           "hubnodes=Node_A@127.0.0.1:%d,Node_B@127.0.0.1:%d\nsound=0\nlang=ru\n"
           % (hub, proxy.port, pb))
    client = launch(run, ini)
    log = os.path.join(run, "noconnect.log")
    hub_log = os.path.join(run, "hub.log")
    try:
        ok &= check("D: hub starts with both nodes", wait_for(
            lambda: "hub: 2 node(s): 0=Node_A, 1=Node_B" in read_text(log), 20))
        ok &= check("D: client speaks to primary Node_A", wait_for(
            lambda: "handshake ok, node name: Node_A" in read_text(log), 20))
        ok &= check("D: secondary Node_B channels settle", wait_for(
            lambda: "channels: 'Node_B' has" in read_text(log), 20))
        time.sleep(1.0)
        mark = len(read_text(log))
        mark_hub = len(read_text(hub_log))
        proxy.mute()
        ok &= check("D: hub detects the silent primary", wait_for(
            lambda: "node 'Node_A': silent for 15 s, reopening the link" in read_text(hub_log)[mark_hub:], 28))
        ok &= check("D: hub fails over to Node_B", wait_for(
            lambda: "hub: primary 'Node_A' has been down for 10 s, switching to 'Node_B'"
                    in read_text(hub_log)[mark_hub:], 20))
        ok &= check("D: client reconnects and gets Node_B", wait_for(
            lambda: "handshake ok, node name: Node_B" in read_text(log)[mark:], 30))
        ok &= check("D: client stayed alive through failover", client.poll() is None)
        ok &= check("D: hub accepted the reconnect", wait_for(
            lambda: "client connected" in read_text(hub_log)[mark_hub:], 5))
        ok &= check("D: status bar names Node_B as primary", wait_for(
            lambda: "link: status 'Хаб · 2 узла · на связи 1 · главный Node_B'"
                    in read_text(log)[mark:], 8))
        st = open_settings(client.pid)
        click_tab(st, 3)
        wait_for(lambda: "settings: tab 3" in read_text(log), 4)
        ok &= check("D: hub list marks the live primary Node_B", wait_for(
            lambda: len(list_row(st, 0)) > 0 and list_row(st, 0).startswith("- ") and
                    list_row(st, 1).startswith("* ") and "Node_B" in list_row(st, 1), 8),
            (list_row(st, 0), list_row(st, 1)))
    finally:
        close_client(client)
        proxy.shutdown()
        stop_mock(ma)
        stop_mock(mb)
    return ok


def phase_e():
    print("E: unchecking hub with no remembered direct gives a clean direct setup")
    ok = True
    run = os.path.join(HERE, "run-hub-res-e")
    hub = free_port()
    ini = ("host=127.0.0.1\nport=%d\nhubnodes=Dead@192.0.2.9:5000\nsound=0\nlang=ru\n" % hub)
    client = launch(run, ini)
    log = os.path.join(run, "noconnect.log")
    hub_log = os.path.join(run, "hub.log")
    ini_path = os.path.join(run, "noconnect.ini")
    try:
        ok &= check("E: hub starts with the dead node", wait_for(
            lambda: "hub: 1 node(s): 0=Dead" in read_text(log), 20))
        st = open_settings(client.pid)
        ok &= check("E: settings opens", bool(st))
        click_tab(st, 3)
        wait_for(lambda: "settings: tab 3" in read_text(log), 4)
        chk = u.GetDlgItem(st, ID_SET_HUB_USE)
        ok &= check("E: hub checkbox is ticked", u.SendMessageW(chk, 0x00F0, 0, 0) == 1)
        mark = len(read_text(log))
        u.SendMessageW(chk, 0x00F1, 0, 0)               # BM_SETCHECK 0
        u.PostMessageW(st, WM_COMMAND, ID_SET_HUB_USE, 0)
        ok &= check("E: untick leaves hub mode cleanly", wait_for(
            lambda: "hub: hub mode off, no direct address remembered" in read_text(log)[mark:], 8))
        ok &= check("E: embedded hub stopped", wait_for(
            lambda: "hub: listening" in read_text(hub_log) and
                    "hub: stopped" in read_text(hub_log), 8),
            repr(read_text(hub_log)[-160:]))
        ok &= check("E: hub checkbox is now unticked", wait_for(
            lambda: u.SendMessageW(u.GetDlgItem(st, ID_SET_HUB_USE), 0x00F0, 0, 0) == 0, 3))
        ok &= check("E: host field is empty, port default 5000",
                    text_of(u.GetDlgItem(st, ID_SET_HOST)) == "" and
                    text_of(u.GetDlgItem(st, ID_SET_PORT)) == "5000",
                    (text_of(u.GetDlgItem(st, ID_SET_HOST)), text_of(u.GetDlgItem(st, ID_SET_PORT))))
        ok &= check("E: switched to Connection tab, direct radio selected", wait_for(
            lambda: u.SendMessageW(u.GetDlgItem(st, ID_SET_TAB), 0x130B, 0, 0) == 1 and
                    radio_state(st, ID_SET_MODE_DIRECT) == 1 and
                    u.IsWindowVisible(u.GetDlgItem(st, ID_SET_HOST)), 5))
        ok &= check("E: hint says direct mode", "Режим: обычный узел" in
                    text_of(u.GetDlgItem(st, ID_SET_MODE_HINT)),
                    text_of(u.GetDlgItem(st, ID_SET_MODE_HINT)))
        ok &= check("E: hub port closed", wait_for(lambda: not port_open("127.0.0.1", hub), 5))
        txt = read_text(ini_path).replace("\r\n", "\n")
        ok &= check("E: ini is clean direct + huboff=1",
                    "host=\nport=5000\n" in txt and "huboff=1" in txt and
                    "hubnodes=Dead@192.0.2.9:5000" in txt)
        ok &= check("E: client alive without a link", client.poll() is None)
        close_client(client)
        client = launch(run, None, fresh=False)
        ok &= check("E: restart does not start hub or spin on empty host", wait_for(
            lambda: "connect: no node address configured" in read_text(log), 15))
        time.sleep(4.0)
        rest = read_text(log)
        ok &= check("E: empty address stays quiet and hub stays off",
                    "starting the embedded hub" not in rest and
                    "hubnodes list has 2+ nodes" not in rest and
                    rest.count("connect: no node address configured") == 1,
                    "count=%d" % rest.count("connect: no node address configured"))
    finally:
        close_client(client)
    return ok


def main():
    if not os.path.exists(EXE):
        print("no exe at %s - build it first" % EXE)
        return 1
    ok = True
    ok &= phase_a()
    ok &= phase_b()
    ok &= phase_c()
    ok &= phase_d()
    ok &= phase_e()
    passed = sum(1 for r in results if r)
    print("\nchecks=%d passed=%d" % (len(results), passed))
    print("ok=%d" % (1 if results and all(results) else 0))
    return 0 if results and all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
