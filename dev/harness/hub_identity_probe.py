# -*- coding: utf-8 -*-
"""Optional hub identity layer probe (localhost mocks only, no radio, no air TX).

Runs noconnect.exe with two scripted companion mocks (NodeA primary, NodeB secondary)
and checks the RAM-key + passive echo recovery layer from the client's ini hubid=1:

  on+echo        key exported, early 0x88 direct echo decrypted, ordinary 0x10 delivery
                 later ignored by the client as a duplicate, invalid echoes ignored
  on+echo-sec    the same echo seen by the secondary node is recovered via NodeB
  on+disabled    firmware answers 0x0F: feature stays off, ordinary DM arrives once
  on+unsupported firmware answers ERR: no key, timeout logged, ordinary DM arrives once
  on+badkey      malformed exported key rejected and never logged, ordinary DM arrives once
  on+failover    primary dies: main key stays in RAM, identity survives on NodeB
  off            hubid absent: no identity activity at all, ordinary DM arrives once

In every case the hub log must not contain the exported key bytes.

    python dev/harness/hub_identity_probe.py
"""
import ctypes
import ctypes.wintypes as w
import os
import shutil
import socket
import subprocess
import sys
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
EXE = os.environ.get("MC_EXE", os.path.join(REPO, "noconnect.exe"))
RUN = os.path.join(HERE, "run-hubid")
ECHO_PRV = ("48e55717df9d36014ab4ebec4e364a7c5cd368afe33ded23c9ee4dab99dd926f"
            "581a1b9131ecde9e18225f5cc81a1f68d5e74185819949dbfdcc2e636c94a726")
ECHO_PUB = "cedc9a439ea6a4f4d23857256ce8ca5f991f4fa7c485e4331181d2039ccc76b3"
BAD_KEY = "deadbeef" * 16
u = ctypes.windll.user32
u.FindWindowW.restype = w.HWND


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def read_text(p):
    try:
        return open(p, "rb").read().decode("utf-8", "replace")
    except OSError:
        return ""


def wait_for(pred, t):
    end = time.time() + t
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.15)
    return False


def find_window(cls, pid):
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
    return found[0] if found else 0


def run_case(name, hubid, extra_a, extra_b, kind):
    shutil.rmtree(RUN, ignore_errors=True)
    os.makedirs(RUN)
    shutil.copy2(EXE, os.path.join(RUN, "noconnect.exe"))
    hub, pa, pb = free_port(), free_port(), free_port()
    while len({hub, pa, pb}) < 3:
        hub, pa, pb = free_port(), free_port(), free_port()
    mocks = []
    for port, nm, extra in ((pa, "NodeA", extra_a), (pb, "NodeB", extra_b)):
        mocks.append(subprocess.Popen(
            [sys.executable, "-u", os.path.join(HERE, "mock_companion.py"),
             "--port", str(port), "--node-name", nm] + list(extra),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    time.sleep(0.8)
    ini = ("host=127.0.0.1\nport=%d\nhubnodes=NodeA@127.0.0.1:%d,NodeB@127.0.0.1:%d\n"
           "sound=0\nlang=ru\npane=0\n%s" % (hub, pa, pb, ("hubid=1\n" if hubid else "")))
    with open(os.path.join(RUN, "noconnect.ini"), "w", newline="\r\n") as f:
        f.write(ini)
    hlog = os.path.join(RUN, "hub.log")
    clog = os.path.join(RUN, "noconnect.log")
    client = subprocess.Popen([os.path.join(RUN, "noconnect.exe"), "--allow-multi"], cwd=RUN)
    ok = True
    try:
        if kind == "echo":
            ok &= wait_for(lambda: "identity: 'NodeA' exported its key; echo recovery active" in read_text(hlog), 25)
            ok &= wait_for(lambda: "echo: direct message from 'Mock node' recovered via 'NodeA'" in read_text(hlog), 20)
        elif kind == "echo-sec":
            ok &= wait_for(lambda: "identity: 'NodeA' exported its key; echo recovery active" in read_text(hlog), 25)
            ok &= wait_for(lambda: "echo: direct message from 'Mock node' recovered via 'NodeB'" in read_text(hlog), 25)
        elif kind == "disabled":
            ok &= wait_for(lambda: "identity: 'NodeA' refused private key export" in read_text(hlog), 25)
            ok &= wait_for(lambda: "contacts: dump from 'NodeA' ended" in read_text(hlog), 10)
        elif kind == "unsupported":
            ok &= wait_for(lambda: "identity: no private key answer from 'NodeA'" in read_text(hlog), 25)
            ok &= wait_for(lambda: "contacts: dump from 'NodeA' ended" in read_text(hlog), 10)
        elif kind == "badkey":
            ok &= wait_for(lambda: "identity: 'NodeA' exported a malformed key, ignored" in read_text(hlog), 25)
            ok &= wait_for(lambda: "contacts: dump from 'NodeA' ended" in read_text(hlog), 10)
        elif kind == "failover":
            ok &= wait_for(lambda: "identity: 'NodeA' exported its key; echo recovery active" in read_text(hlog), 25)
            ok &= wait_for(lambda: "echo: direct message from 'Mock node' recovered via 'NodeA'" in read_text(hlog), 20)
            mocks[0].terminate()
            ok &= wait_for(lambda: "identity: primary switched to 'NodeB'; main key of 'NodeA' kept in RAM" in read_text(hlog), 35)
        else:
            ok &= wait_for(lambda: "contacts: dump from 'NodeA' ended" in read_text(hlog), 25)
        ok &= wait_for(lambda: "dm from 222222222222 hops=0" in read_text(clog), 25)
        if kind in ("echo", "echo-sec"):
            wait_for(lambda: "dm: duplicate from 222222222222" in read_text(clog), 8)
        time.sleep(0.8)
        ht, ct = read_text(hlog), read_text(clog)
        checks = {
            "asking": "identity: asking 'NodeA' for its private key" in ht,
            "active": "identity: 'NodeA' exported its key; echo recovery active" in ht,
            "activeB": "identity: 'NodeB' exported its key; echo recovery active" in ht,
            "echoA": "echo: direct message from 'Mock node' recovered via 'NodeA'" in ht,
            "echoB": "echo: direct message from 'Mock node' recovered via 'NodeB'" in ht,
            "echoN": ht.count("echo: direct message"),
            "refused": "refused private key export" in ht,
            "noanswer": "no private key answer from 'NodeA'" in ht,
            "malformed": "exported a malformed key, ignored" in ht,
            "wipe": "identity: main key wiped from RAM (node closed)" in ht,
            "kept": "main key of 'NodeA' kept in RAM (identity survives failover)" in ht,
            "leakPrv": ECHO_PRV[:16] in ht.lower() or "48e55717" in ht.lower(),
            "leakBad": BAD_KEY[:16] in ht.lower(),
            "dm1": ct.count("dm from 222222222222 hops=0"),
            "dup": ct.count("dm: duplicate from 222222222222"),
        }
        print("== case", name)
        for k in ("asking", "active", "activeB", "echoA", "echoB", "echoN", "refused", "noanswer",
                  "malformed", "wipe", "kept", "leakPrv", "leakBad", "dm1", "dup"):
            print("  %-9s %s" % (k, checks[k]))
        if kind == "echo":
            ok &= checks["asking"] and checks["active"] and checks["echoA"] and checks["echoN"] == 1
            ok &= not checks["leakPrv"] and checks["dm1"] == 1 and checks["dup"] >= 1
        elif kind == "echo-sec":
            ok &= checks["asking"] and checks["active"] and checks["echoB"] and not checks["echoA"]
            ok &= checks["echoN"] == 1
            ok &= not checks["leakPrv"] and checks["dm1"] == 1 and checks["dup"] >= 1
        elif kind == "disabled":
            ok &= checks["refused"] and not checks["active"] and not checks["echoA"] and not checks["leakPrv"]
            ok &= checks["echoN"] == 0 and checks["dm1"] == 1 and checks["dup"] == 0
        elif kind == "unsupported":
            ok &= checks["noanswer"] and not checks["active"] and not checks["echoA"] and not checks["leakPrv"]
            ok &= checks["echoN"] == 0 and checks["dm1"] == 1 and checks["dup"] == 0
        elif kind == "badkey":
            ok &= checks["malformed"] and not checks["active"] and not checks["echoA"]
            ok &= checks["echoN"] == 0 and not checks["leakPrv"] and not checks["leakBad"]
            ok &= checks["dm1"] == 1 and checks["dup"] == 0
        elif kind == "failover":
            ok &= checks["active"] and checks["kept"] and not checks["wipe"] and not checks["activeB"]
            ok &= not checks["leakPrv"]
            ok &= checks["echoA"] and checks["echoN"] == 1 and checks["dm1"] == 1
        else:
            ok &= not checks["asking"] and not checks["active"] and not checks["echoA"]
            ok &= not checks["refused"] and not checks["noanswer"] and not checks["malformed"]
            ok &= checks["echoN"] == 0 and checks["dm1"] == 1 and checks["dup"] == 0
    finally:
        h = find_window("MeshCoreMainW", client.pid)
        if h:
            u.PostMessageW(h, 0x0111, 934, 0)
        try:
            client.wait(8)
        except Exception:
            client.kill()
        for m in mocks:
            try:
                m.terminate()
            except Exception:
                pass
        for m in mocks:
            try:
                m.wait(3)
            except Exception:
                m.kill()
    print("  case", name, "OK" if ok else "FAIL")
    return ok


ok = True
ok &= run_case("on+echo", True, ["--echo-test"], [], "echo")
ok &= run_case("on+echo-sec", True,
               ["--export-key", ECHO_PRV, "--node-key", ECHO_PUB],
               ["--echo-test"], "echo-sec")
ok &= run_case("on+disabled", True, ["--echo-test", "--disabled", "0x17"], [], "disabled")
ok &= run_case("on+unsupported", True, ["--echo-test", "--unsupported", "0x17"], [], "unsupported")
ok &= run_case("on+badkey", True, ["--echo-test", "--export-key", BAD_KEY], [], "badkey")
ok &= run_case("on+failover", True, ["--echo-test"],
               ["--node-key", ECHO_PUB, "--export-key", ECHO_PRV], "failover")
ok &= run_case("off", False, ["--echo-test"], [], "off")
print("ok=%d" % (1 if ok else 0))
sys.exit(0 if ok else 1)
