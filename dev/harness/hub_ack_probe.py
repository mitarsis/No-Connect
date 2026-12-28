# -*- coding: utf-8 -*-
"""Optional hub early-ACK probe (localhost mocks only; no radio, no air TX).

The hub recovers an early direct echo (hubid=1) and, with huback=1, builds the
6-byte MeshCore ACK and sends [0x41][priority 0][raw ACK packet] through the
primary node. Mock nodes record what they receive in a JSONL log; the probe
checks the ACK bytes against the decrypted plaintext and SHA-256.

  ack+direct0   contact route 0 hops: [0x0E][0x00][ack6], accepted by the node
  ack+direct2   contact route 2 hops, 2-byte hashes: [0x0E][0x42][4 path bytes][ack6]
  ack+flood     contact route unknown (0xFF): [0x0D][0x40][ack6] (2-byte path hashes)
  ack+secondary echo heard by NodeB, recovered via NodeB, ACK sent through NodeA
  ack+unsupported firmware answers ERR 0x01 0x01: early ACK off for the link
  ack+tablefull   firmware answers ERR 0x01 0x03: logged, link stays usable
  ack+silent    no reply: 3 s timeout logged, nothing breaks
  id-only       hubid=1 without huback: echo recovered, no raw packet sent
  ack+nohubid   huback=1 without hubid: ignored, no key, no raw packet
  ack+off       both off: ordinary delivery only

    python dev/harness/hub_ack_probe.py
"""
import ctypes
import ctypes.wintypes as w
import hashlib
import json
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
RUN = os.path.join(HERE, "run-huback")
RAW_A = os.path.join(RUN, "raw_a.log")
RAW_B = os.path.join(RUN, "raw_b.log")
ECHO_LOG = os.path.join(RUN, "echo.json")
ECHO_PRV = ("48e55717df9d36014ab4ebec4e364a7c5cd368afe33ded23c9ee4dab99dd926f"
            "581a1b9131ecde9e18225f5cc81a1f68d5e74185819949dbfdcc2e636c94a726")
ECHO_PUB = "cedc9a439ea6a4f4d23857256ce8ca5f991f4fa7c485e4331181d2039ccc76b3"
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


def read_jsonl(p):
    out = []
    for line in read_text(p).splitlines():
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    return out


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


def expected_ack():
    """First 5 ACK bytes from the plaintext the mock wrote before pushing the echo."""
    lines = read_text(ECHO_LOG).splitlines()
    if not lines:
        return None
    meta = json.loads(lines[0])
    plain = bytes.fromhex(meta["plain"])
    text = bytes.fromhex(meta["text_hex"])
    peer = bytes.fromhex(meta["peer_pub"])
    dig = hashlib.sha256(plain[:5 + len(text)] + peer).digest()
    ext = plain[6 + len(text)] if 6 + len(text) < len(plain) else 0
    return dig[:4] + bytes([ext])


def check_packet(entry, exp5, kind):
    if entry is None or exp5 is None:
        return False, "missing raw entry or echo metadata"
    if entry.get("priority") != 0:
        return False, "priority != 0"
    pkt = bytes.fromhex(entry.get("packet", ""))
    if kind in ("direct0", "secondary", "tablefull", "silent"):
        head, path = bytes([0x0E, 0x00]), b""
    elif kind == "direct2":
        head, path = bytes([0x0E, 0x42]), bytes([0xC1, 0xC2, 0xC3, 0xC4])
    else:
        head, path = bytes([0x0D, 0x40]), b""
    ack_at = len(head) + len(path)
    if len(pkt) != ack_at + 6:
        return False, "length %d != %d (%s)" % (len(pkt), ack_at + 6, pkt.hex())
    if pkt[:len(head)] != head or pkt[len(head):ack_at] != path:
        return False, "header/path %s" % pkt[:ack_at].hex()
    ack = pkt[ack_at:]
    if ack[:5] != exp5:
        return False, "ack %s != %s + random" % (ack[:5].hex(), exp5.hex())
    return True, "packet=%s" % pkt.hex()


def run_case(name, ini_extra, flags_a, flags_b, kind):
    shutil.rmtree(RUN, ignore_errors=True)
    os.makedirs(RUN)
    shutil.copy2(EXE, os.path.join(RUN, "noconnect.exe"))
    hub, pa, pb = free_port(), free_port(), free_port()
    while len({hub, pa, pb}) < 3:
        hub, pa, pb = free_port(), free_port(), free_port()
    a = list(flags_a) + ["--raw-log", RAW_A]
    b = list(flags_b) + ["--raw-log", RAW_B]
    if "--echo-test" in a:
        a += ["--echo-log", ECHO_LOG]
    if "--echo-test" in b:
        b += ["--echo-log", ECHO_LOG]
    mocks = []
    for port, nm, extra in ((pa, "NodeA", a), (pb, "NodeB", b)):
        mocks.append(subprocess.Popen(
            [sys.executable, "-u", os.path.join(HERE, "mock_companion.py"),
             "--port", str(port), "--node-name", nm] + extra,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    time.sleep(0.8)
    ini = ("host=127.0.0.1\nport=%d\nhubnodes=NodeA@127.0.0.1:%d,NodeB@127.0.0.1:%d\n"
           "sound=0\nlang=ru\npane=0\n%s" % (hub, pa, pb, ini_extra))
    with open(os.path.join(RUN, "noconnect.ini"), "w", newline="\r\n") as f:
        f.write(ini)
    hlog = os.path.join(RUN, "hub.log")
    clog = os.path.join(RUN, "noconnect.log")
    client = subprocess.Popen([os.path.join(RUN, "noconnect.exe"), "--allow-multi"], cwd=RUN)
    ok = True
    try:
        if kind in ("direct0", "direct2", "flood"):
            ok &= wait_for(lambda: "identity: 'NodeA' exported its key; echo recovery active" in read_text(hlog), 25)
            ok &= wait_for(lambda: "echo: direct message from 'Mock node' recovered via 'NodeA'" in read_text(hlog), 20)
            ok &= wait_for(lambda: "ack: 'NodeA' accepted early ACK packet" in read_text(hlog), 8)
        elif kind == "secondary":
            ok &= wait_for(lambda: "identity: 'NodeA' exported its key; echo recovery active" in read_text(hlog), 25)
            ok &= wait_for(lambda: "echo: direct message from 'Mock node' recovered via 'NodeB'" in read_text(hlog), 25)
            ok &= wait_for(lambda: "ack: 'NodeA' accepted early ACK packet" in read_text(hlog), 8)
        elif kind == "unsupported":
            ok &= wait_for(lambda: "ack: early ACK for 'Mock node' sent via 'NodeA'" in read_text(hlog), 25)
            ok &= wait_for(lambda: "does not support CMD_SEND_RAW_PACKET" in read_text(hlog), 8)
        elif kind == "tablefull":
            ok &= wait_for(lambda: "ack: early ACK via 'NodeA' refused: packet table full" in read_text(hlog), 25)
        elif kind == "silent":
            ok &= wait_for(lambda: "ack: early ACK for 'Mock node' sent via 'NodeA'" in read_text(hlog), 25)
            ok &= wait_for(lambda: "no answer to CMD_SEND_RAW_PACKET from 'NodeA'" in read_text(hlog), 12)
        elif kind == "id-only":
            ok &= wait_for(lambda: "echo: direct message from 'Mock node' recovered via 'NodeA'" in read_text(hlog), 25)
        elif kind == "nohubid":
            ok &= wait_for(lambda: "ack: huback=1 ignored because the identity layer is off" in read_text(hlog), 25)
        else:
            ok &= wait_for(lambda: "contacts: dump from 'NodeA' ended" in read_text(hlog), 25)
        ok &= wait_for(lambda: "dm from 222222222222 hops=0" in read_text(clog), 25)
        if kind != "nohubid" and kind != "off":
            wait_for(lambda: "dm: duplicate from 222222222222" in read_text(clog), 8)
        if kind == "id-only":
            time.sleep(4.5)            # give a stray ACK all the time it would need
        time.sleep(0.6)
        ht, ct = read_text(hlog), read_text(clog)
        raw_a, raw_b = read_jsonl(RAW_A), read_jsonl(RAW_B)
        exp5 = expected_ack()
        pkt_ok, pkt_detail = check_packet(raw_a[0] if len(raw_a) == 1 else None, exp5, kind)
        checks = {
            "echo": ("echo: direct message from 'Mock node' recovered via '%s'" %
                     ("NodeB" if kind == "secondary" else "NodeA")) in ht,
            "ackSent": "ack: early ACK for 'Mock node' sent via 'NodeA'" in ht,
            "ackOK": "ack: 'NodeA' accepted early ACK packet" in ht,
            "unsupported": "does not support CMD_SEND_RAW_PACKET" in ht,
            "tablefull": "refused: packet table full" in ht,
            "silent": "no answer to CMD_SEND_RAW_PACKET from 'NodeA'" in ht,
            "ignored": "ack: huback=1 ignored because the identity layer is off" in ht,
            "rawA": len(raw_a), "rawB": len(raw_b), "pkt": pkt_ok, "pktDetail": pkt_detail,
            "dm1": ct.count("dm from 222222222222 hops=0"),
            "dup": ct.count("dm: duplicate from 222222222222"),
        }
        print("== case", name)
        for k, v in checks.items():
            print("  %-11s %s" % (k, v))
        if kind in ("direct0", "direct2", "flood"):
            ok &= checks["echo"] and checks["ackSent"] and checks["ackOK"]
            ok &= checks["rawA"] == 1 and checks["rawB"] == 0 and checks["pkt"]
            ok &= checks["dm1"] == 1 and checks["dup"] >= 1
        elif kind == "secondary":
            ok &= checks["echo"] and checks["ackSent"] and checks["ackOK"]
            ok &= checks["rawA"] == 1 and checks["rawB"] == 0 and checks["pkt"]
            ok &= checks["dm1"] == 1 and checks["dup"] >= 1
        elif kind == "unsupported":
            ok &= checks["echo"] and checks["ackSent"] and checks["unsupported"] and not checks["ackOK"]
            ok &= checks["rawA"] == 0 and checks["dm1"] == 1 and checks["dup"] >= 1
        elif kind == "tablefull":
            ok &= checks["echo"] and checks["tablefull"] and not checks["ackOK"]
            ok &= checks["rawA"] == 1 and checks["pkt"] and checks["dm1"] == 1
        elif kind == "silent":
            ok &= checks["echo"] and checks["silent"] and not checks["ackOK"]
            ok &= checks["rawA"] == 1 and checks["pkt"] and checks["dm1"] == 1
        elif kind == "id-only":
            ok &= checks["echo"] and not checks["ackSent"] and not checks["ackOK"]
            ok &= checks["rawA"] == 0 and checks["rawB"] == 0
            ok &= checks["dm1"] == 1 and checks["dup"] >= 1
        elif kind == "nohubid":
            ok &= checks["ignored"] and not checks["echo"] and not checks["ackSent"]
            ok &= checks["rawA"] == 0 and checks["rawB"] == 0
            ok &= checks["dm1"] == 1 and checks["dup"] == 0
        else:
            ok &= not checks["echo"] and not checks["ackSent"] and checks["rawA"] == 0
            ok &= checks["dm1"] == 1 and checks["dup"] == 0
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
ok &= run_case("ack+direct0", "hubid=1\nhuback=1\n", ["--echo-test"], [], "direct0")
ok &= run_case("ack+direct2", "hubid=1\nhuback=1\n",
               ["--echo-test", "--mock-node-path-len", "66", "--mock-node-path", "c1c2c3c4"],
               ["--mock-node-path-len", "66", "--mock-node-path", "c1c2c3c4"], "direct2")
ok &= run_case("ack+flood", "hubid=1\nhuback=1\n",
               ["--echo-test", "--mock-node-path-len", "255"],
               ["--mock-node-path-len", "255"], "flood")
ok &= run_case("ack+secondary", "hubid=1\nhuback=1\n",
               ["--export-key", ECHO_PRV, "--node-key", ECHO_PUB],
               ["--echo-test"], "secondary")
ok &= run_case("ack+unsupported", "hubid=1\nhuback=1\n",
               ["--echo-test", "--unsupported", "0x41"], [], "unsupported")
ok &= run_case("ack+tablefull", "hubid=1\nhuback=1\n",
               ["--echo-test", "--raw-err-code", "3"], [], "tablefull")
ok &= run_case("ack+silent", "hubid=1\nhuback=1\n",
               ["--echo-test", "--raw-silent"], [], "silent")
ok &= run_case("id-only", "hubid=1\n", ["--echo-test"], [], "id-only")
ok &= run_case("ack+nohubid", "huback=1\n", ["--echo-test"], [], "nohubid")
ok &= run_case("ack+off", "", ["--echo-test"], [], "off")
print("ok=%d" % (1 if ok else 0))
sys.exit(0 if ok else 1)
