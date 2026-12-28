# -*- coding: utf-8 -*-
"""Live passive path trace over the RX log (0x88 TRACE echoes); no radio, no air TX.

    python dev/harness/passive_signals_probe.py

Starts the client against one mock companion on localhost. The mock answers
CMD_SEND_TRACE_PATH with 0x88 TRACE echoes before the final 0x89
(--trace-live --trace-partial 2). Checks:
  * live hop lines in the contact chat with relay SNR, local SNR and RSSI,
    followed by the final trace summary;
  * a second request that stops after 2 of 3 stages still shows the hops reached;
  * a plain channel line carries no SNR/RSSI or extra-route clutter in its header.
"""
import ctypes
import ctypes.wintypes as w
import os
import shutil
import socket
import subprocess
import sys
import threading
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
EXE = os.environ.get("MC_EXE", os.path.join(REPO, "noconnect.exe"))
MOCK = os.path.join(HERE, "mock_companion.py")
RUN = os.path.join(HERE, "run-passive")

u = ctypes.windll.user32
WM_COMMAND = 0x0111
ID_TRAY_EXIT = 934
WM_GETTEXT, WM_GETTEXTLENGTH = 0x000D, 0x000E
TRACE_CMD = 9006

results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    safe = str(detail).encode("ascii", "replace").decode("ascii")
    print("  %-46s %-6s %s" % (str(name).encode("ascii", "replace").decode("ascii"),
                               "ok" if ok else "FAIL", safe))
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
        time.sleep(0.15)
    return False


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def children(root):
    out = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
    def cb(h, l):
        out.append(h)
        return True

    u.EnumChildWindows(root, cb, 0)
    return out


def class_name(h):
    b = ctypes.create_unicode_buffer(128)
    u.GetClassNameW(h, b, 128)
    return b.value


def top_windows():
    out = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
    def cb(h, l):
        out.append(h)
        return True

    u.EnumWindows(cb, 0)
    return out


def pid_of(h):
    owner = w.DWORD()
    u.GetWindowThreadProcessId(h, ctypes.byref(owner))
    return owner.value


def windows_of(cls, pid):
    return [h for h in top_windows() if class_name(h) == cls and pid_of(h) == pid]


def find_window(cls, pid):
    hs = windows_of(cls, pid)
    return hs[0] if hs else 0


def find_child_id(root, cid):
    for h in children(root):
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


def logs_of(pid, chat_only=False):
    out = []
    if not chat_only:
        for main in windows_of("MeshCoreMainW", pid):
            for h in children(main):
                if class_name(h) == "MeshCoreLog":
                    out.append(text_of(h))
    for cw in windows_of("MeshCoreChatW", pid):
        for h in children(cw):
            if class_name(h) == "MeshCoreLog":
                out.append(text_of(h))
    return "\n".join(out)


def contact_index(run_dir, prefix):
    path = os.path.join(run_dir, "noconnect-contacts.txt")
    try:
        n = 0
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                if not line.startswith("contact "):
                    continue
                if prefix in line.split()[1]:
                    return n
                n += 1
    except OSError:
        pass
    return -1


def start_mock(port, extra):
    p = subprocess.Popen([sys.executable, "-u", MOCK, "--port", str(port)] + list(extra),
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    buf = [""]

    def reader():
        for line in p.stdout:
            buf[0] += line

    threading.Thread(target=reader, daemon=True).start()
    return p, buf


def close_client(client):
    if client.poll() is not None:
        return
    h = find_window("MeshCoreMainW", client.pid)
    if h:
        u.PostMessageW(h, WM_COMMAND, ID_TRAY_EXIT, 0)
    try:
        client.wait(timeout=8)
    except subprocess.TimeoutExpired:
        client.terminate()


def stop_mock(p):
    p.terminate()
    try:
        p.wait(timeout=4)
    except subprocess.TimeoutExpired:
        p.kill()


def run_pane():
    """Pane ("Chat beside") mode: the visible Trace button must work there too."""
    print("== pane mode")
    run = os.path.join(HERE, "run-passive-pane")
    shutil.rmtree(run, ignore_errors=True)
    os.makedirs(run)
    shutil.copy2(EXE, os.path.join(run, "noconnect.exe"))
    pa = free_port()
    with open(os.path.join(run, "noconnect.ini"), "w", newline="\r\n") as f:
        f.write("host=127.0.0.1\nport=%d\nsound=0\npane=1\nlang=ru\n" % pa)
    log_path = os.path.join(run, "noconnect.log")
    args = ["--node-name", "MockA", "--quiet-chan",
            "--mock-node-path-len", "3", "--mock-node-path", "c1c2c3",
            "--trace-live"]
    ma, oa = start_mock(pa, args)
    time.sleep(0.5)
    ok = True
    client = None
    try:
        if ma.poll() is not None:
            return False
        client = subprocess.Popen([os.path.join(run, "noconnect.exe"), "--allow-multi"], cwd=run)
        pid = client.pid
        ok &= check("pane: main window", wait_for(lambda: bool(find_window("MeshCoreMainW", pid)), 10))
        main_hw = find_window("MeshCoreMainW", pid)
        if not main_hw:
            return False
        ok &= check("pane: contacts synced", wait_for(
            lambda: "contacts sync done: 3" in read_log(log_path), 15))
        ci = contact_index(run, "222222222222")
        if ci < 0:
            ci = 1
        mark = read_log(log_path)
        u.PostMessageW(main_hw, WM_COMMAND, TRACE_CMD, ci)
        ok &= check("pane: trace 1 hops shown", wait_for(
            lambda: "trace: hop 3/3" in read_log(log_path)[len(mark):], 10))
        tb = find_child_id(main_hw, 1356)
        ok &= check("pane: visible Trace icon button", bool(tb) and u.IsWindowVisible(tb) != 0 and
                    text_of(tb) == "",
                    "vis=%s text=%r" % (bool(tb) and u.IsWindowVisible(tb) != 0, text_of(tb)))
        mark = read_log(log_path)
        u.PostMessageW(main_hw, WM_COMMAND, 1356, 0)
        ok &= check("pane: Trace button starts a new trace", wait_for(
            lambda: read_log(log_path)[len(mark):].count("trace: sent to 'Mock node'") >= 1, 10))
    finally:
        if client:
            close_client(client)
        stop_mock(ma)
    return ok


def run_unknown():
    """Right-click Trace on a contact whose route is unknown (path_len 0xFF)."""
    print("== trace with unknown route")
    run = os.path.join(HERE, "run-passive-unknown")
    shutil.rmtree(run, ignore_errors=True)
    os.makedirs(run)
    shutil.copy2(EXE, os.path.join(run, "noconnect.exe"))
    pa = free_port()
    with open(os.path.join(run, "noconnect.ini"), "w", newline="\r\n") as f:
        f.write("host=127.0.0.1\nport=%d\nsound=0\npane=0\nlang=ru\n" % pa)
    log_path = os.path.join(run, "noconnect.log")
    args = ["--node-name", "MockA", "--quiet-chan", "--mock-node-path-len", "255"]
    ma, oa = start_mock(pa, args)
    time.sleep(0.5)
    ok = True
    client = None
    try:
        if ma.poll() is not None:
            return False
        client = subprocess.Popen([os.path.join(run, "noconnect.exe"), "--allow-multi"], cwd=run)
        pid = client.pid
        ok &= check("unknown: main window", wait_for(lambda: bool(find_window("MeshCoreMainW", pid)), 10))
        main_hw = find_window("MeshCoreMainW", pid)
        if not main_hw:
            return False
        ok &= check("unknown: contacts synced", wait_for(
            lambda: "contacts sync done: 3" in read_log(log_path), 15))
        ci = contact_index(run, "222222222222")
        if ci < 0:
            ci = 1
        mark = read_log(log_path)
        # the right-click menu posts WM_COMMAND 9006 with lParam = contact index
        u.PostMessageW(main_hw, WM_COMMAND, TRACE_CMD, ci)
        ok &= check("unknown: trace reports no known path", wait_for(
            lambda: "trace: no known path to 'Mock node'" in read_log(log_path)[len(mark):], 8))
        ok &= check("unknown: no trace request was sent", "trace: sent to" not in read_log(log_path)[len(mark):])
        ok &= check("unknown: user sees the hint in the contact chat", wait_for(
            lambda: ("\u043f\u0443\u0442\u044c \u043d\u0435\u0438\u0437\u0432\u0435\u0441\u0442\u0435\u043d" in logs_of(pid) and
                     "\u0417\u0430\u043f\u0440\u043e\u0441\u0438\u0442\u044c \u043f\u0443\u0442\u044c" in logs_of(pid)), 8),
            "chat=%r" % logs_of(pid, chat_only=True)[:80])
    finally:
        if client:
            close_client(client)
        stop_mock(ma)
    return ok


def main():
    if not os.path.exists(EXE):
        print("no client exe - build it first")
        return 1
    shutil.rmtree(RUN, ignore_errors=True)
    os.makedirs(RUN)
    shutil.copy2(EXE, os.path.join(RUN, "noconnect.exe"))
    pa = free_port()
    with open(os.path.join(RUN, "noconnect.ini"), "w", newline="\r\n") as f:
        f.write("host=127.0.0.1\nport=%d\nsound=0\npane=0\nlang=ru\n" % pa)
    log_path = os.path.join(RUN, "noconnect.log")
    args = ["--node-name", "MockA", "--quiet-chan",
            "--chan-text", "Peter: plain line", "--chan-text-after", "1",
            "--mock-node-path-len", "3", "--mock-node-path", "c1c2c3",
            "--trace-live", "--trace-partial", "2"]
    ma, oa = start_mock(pa, args)
    time.sleep(0.5)
    ok = True
    client = None
    try:
        if ma.poll() is not None:
            print("the mock died (port busy?)")
            return 1
        client = subprocess.Popen([os.path.join(RUN, "noconnect.exe"), "--allow-multi"], cwd=RUN)
        pid = client.pid
        ok &= check("main window", wait_for(lambda: bool(find_window("MeshCoreMainW", pid)), 10))
        main_hw = find_window("MeshCoreMainW", pid)
        if not main_hw:
            return 1
        ok &= check("contacts synced", wait_for(
            lambda: "contacts sync done: 3" in read_log(log_path), 15))
        ok &= check("plain channel line shown", wait_for(
            lambda: "plain line" in logs_of(pid), 10))
        ctext = logs_of(pid)
        ok &= check("channel line has no SNR/RSSI clutter",
                    "plain line" in ctext and "RSSI" not in ctext and
                    "\u0435\u0449\u0451 \u043c\u0430\u0440\u0448\u0440\u0443\u0442" not in ctext)
        ok &= check("received channel line shows via even for the direct node",
                    "\u0447\u0435\u0440\u0435\u0437 MockA" in ctext)

        # own message: drawn with "via <node>" in its header and kept in history
        inp = find_child_id(main_hw, 911)
        ok &= check("channel input found", bool(inp))
        if inp:
            u.SendMessageW(inp, 0x000C, 0, ctypes.c_wchar_p("probe out"))
            u.PostMessageW(main_hw, WM_COMMAND, 912, 0)
            ok &= check("own channel message shown", wait_for(
                lambda: "probe out" in logs_of(pid) and "chan send: #0" in read_log(log_path), 10))
            ok &= check("own message header shows via node", wait_for(
                lambda: logs_of(pid).count("\u0447\u0435\u0440\u0435\u0437 MockA") >= 2, 8),
                "count=%d" % logs_of(pid).count("\u0447\u0435\u0440\u0435\u0437 MockA"))

        # "Sent to the channel" window: human wording, via node, no frame/byte numbers
        u.PostMessageW(main_hw, WM_COMMAND, 1309, 0)
        ok &= check("sent window opens", wait_for(
            lambda: bool(find_window("MeshCoreChanSentW", pid)), 8))
        sw = find_window("MeshCoreChanSentW", pid)
        if sw:
            se = find_child_id(sw, 1)
            stext = text_of(se)
            ok &= check("sent window lists the message with via node",
                        "probe out" in stext and "\u0447\u0435\u0440\u0435\u0437 MockA" in stext and
                        "\u0443\u0448\u043b\u043e \u0432 \u044d\u0444\u0438\u0440" in stext)
            ok &= check("sent window has no frame/byte jargon",
                        "\u043a\u0430\u0434\u0440\u043e\u0432" not in stext and
                        "\u0431\u0430\u0439\u0442" not in stext and
                        "\u0441\u0432\u044f\u0437\u044c \u043f\u0440\u0438 \u043e\u0442\u043f\u0440\u0430\u0432\u043a\u0435" not in stext)
            u.PostMessageW(sw, 0x0010, 0, 0)

        # View menu setting: hide hops and "via" in channel headers
        u.PostMessageW(main_hw, WM_COMMAND, 1357, 0)
        ok &= check("View: hide hops/via toggled on", wait_for(
            lambda: "chan: hide hops/via in headers = 1" in read_log(log_path), 8))
        ok &= check("hidden headers drop via/hops in the channel view", wait_for(
            lambda: ("plain line" in logs_of(pid) and
                     "\u0447\u0435\u0440\u0435\u0437 MockA" not in logs_of(pid)), 8))
        ok &= check("hide setting saved to ini", wait_for(
            lambda: "hidechanmeta=1" in read_log(os.path.join(RUN, "noconnect.ini")), 5))
        u.PostMessageW(main_hw, WM_COMMAND, 1357, 0)
        ok &= check("View: hide hops/via toggled off", wait_for(
            lambda: "chan: hide hops/via in headers = 0" in read_log(log_path), 8))
        ok &= check("headers show via again after toggling off", wait_for(
            lambda: "\u0447\u0435\u0440\u0435\u0437 MockA" in logs_of(pid), 8))

        ok &= check("Mock node contact keeps its path", wait_for(
            lambda: contact_index(RUN, "222222222222") >= 0, 10))
        ci = contact_index(RUN, "222222222222")
        if ci < 0:
            ci = 1
        mark = read_log(log_path)
        u.PostMessageW(main_hw, WM_COMMAND, TRACE_CMD, ci)
        ok &= check("trace 1 sent (3 stages of 1 byte)", wait_for(
            lambda: "3 stage(s) of 1 byte(s)" in read_log(log_path)[len(mark):], 10),
            "ci=%d" % ci)
        ok &= check("trace 1 hop 1/3 logged", wait_for(
            lambda: "trace: hop 1/3 relay=c1 relaySnr=-2.00 localSnr=2.00 rssi=-82"
            in read_log(log_path)[len(mark):], 10))
        ok &= check("trace 1 hop 2/3 logged", wait_for(
            lambda: "trace: hop 2/3 relay=c2 relaySnr=1.00 localSnr=2.00 rssi=-82"
            in read_log(log_path)[len(mark):], 10))
        ok &= check("trace 1 hop 3/3 logged", wait_for(
            lambda: "trace: hop 3/3 relay=c3 relaySnr=3.00 localSnr=2.00 rssi=-82"
            in read_log(log_path)[len(mark):], 10))
        ok &= check("trace 1 final answer logged", wait_for(
            lambda: "trace from Mock node: 4 hop(s)" in read_log(log_path)[len(mark):], 10))
        want_hops = [
            "\u0442\u0440\u0430\u0441\u0441\u0430: \u0445\u043e\u043f 1 \u0438\u0437 3 \u2014 c1: SNR \u0440\u0435\u043f\u0438\u0442\u0435\u0440\u0430 -2.00 \u0434\u0411, \u043b\u043e\u043a\u0430\u043b\u044c\u043d\u043e 2.00 \u0434\u0411, RSSI -82 \u0434\u0411\u043c",
            "\u0442\u0440\u0430\u0441\u0441\u0430: \u0445\u043e\u043f 2 \u0438\u0437 3 \u2014 c2: SNR \u0440\u0435\u043f\u0438\u0442\u0435\u0440\u0430 1.00 \u0434\u0411, \u043b\u043e\u043a\u0430\u043b\u044c\u043d\u043e 2.00 \u0434\u0411, RSSI -82 \u0434\u0411\u043c",
            "\u0442\u0440\u0430\u0441\u0441\u0430: \u0445\u043e\u043f 3 \u0438\u0437 3 \u2014 c3: SNR \u0440\u0435\u043f\u0438\u0442\u0435\u0440\u0430 3.00 \u0434\u0411, \u043b\u043e\u043a\u0430\u043b\u044c\u043d\u043e 2.00 \u0434\u0411, RSSI -82 \u0434\u0411\u043c",
            "\u0442\u0440\u0430\u0441\u0441\u0430 \u0434\u043e Mock node: 4 \u0445\u043e\u043f(\u043e\u0432)",
            "SNR -7.00 \u0434\u0411",
        ]

        def hops_shown():
            t = logs_of(pid, chat_only=True)
            return all(x in t for x in want_hops)

        ok &= check("trace 1 hop lines + final summary in chat", wait_for(hops_shown, 10))

        chat_w = 0
        for cw in windows_of("MeshCoreChatW", pid):
            if "\u0442\u0440\u0430\u0441\u0441\u0430: \u0445\u043e\u043f 1 \u0438\u0437 3" in text_of(find_child_id(cw, 940)) + text_of(cw):
                chat_w = cw
                break
        if not chat_w:
            for cw in windows_of("MeshCoreChatW", pid):
                for ch in children(cw):
                    if class_name(ch) == "MeshCoreLog" and "\u0442\u0440\u0430\u0441\u0441\u0430: \u0445\u043e\u043f 1 \u0438\u0437 3" in text_of(ch):
                        chat_w = cw
                        break
                if chat_w:
                    break
        tb = find_child_id(chat_w, 1355) if chat_w else 0
        ok &= check("visible Trace icon button in the contact chat",
                    bool(tb) and text_of(tb) == "",
                    "text=%r" % text_of(tb))

        lg1 = read_log(log_path)
        c1 = lg1.count("trace: hop 1/3 relay=c1")
        c2 = lg1.count("trace: hop 2/3 relay=c2")
        c3 = lg1.count("trace: hop 3/3 relay=c3")
        fin = lg1.count("trace from Mock node: 4 hop(s)")
        mark = lg1
        if chat_w:
            u.PostMessageW(chat_w, WM_COMMAND, 1355, 0)
        else:
            u.PostMessageW(main_hw, WM_COMMAND, TRACE_CMD, ci)
        ok &= check("trace 2 sent", wait_for(
            lambda: read_log(log_path)[len(mark):].count("trace: sent to 'Mock node'") >= 1, 10))
        ok &= check("trace 2 partial hop 1/3 shown", wait_for(
            lambda: read_log(log_path).count("trace: hop 1/3 relay=c1") > c1, 10))
        ok &= check("trace 2 partial hop 2/3 shown", wait_for(
            lambda: read_log(log_path).count("trace: hop 2/3 relay=c2") > c2, 10))
        time.sleep(1.2)
        lg2 = read_log(log_path)
        ok &= check("trace 2 stopped after 2 hops (no final, no stage 3)",
                    lg2.count("trace: hop 3/3 relay=c3") == c3 and
                    lg2.count("trace from Mock node: 4 hop(s)") == fin and
                    "trace: no answer" not in lg2[len(mark):])
        ok &= check("mock confirmed partial trace", "partial, final 0x89 suppressed" in oa[0])
        ok &= check("chat still shows reached hops", hops_shown())
        for ln in oa[0].splitlines():
            if ln.startswith("trace-live"):
                print("  mock: " + ln)
    finally:
        if client:
            close_client(client)
        stop_mock(ma)
    ok &= bool(run_pane())
    ok &= bool(run_unknown())
    n_ok = sum(1 for r in results if r)
    print("passed %d/%d" % (n_ok, len(results)))
    print("ok=%d" % (1 if ok and n_ok == len(results) else 0))
    return 0 if (ok and n_ok == len(results)) else 1


if __name__ == "__main__":
    sys.exit(main())
