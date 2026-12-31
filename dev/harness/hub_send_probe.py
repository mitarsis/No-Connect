# -*- coding: utf-8 -*-
"""Optional hub raw DM send probe (localhost mocks only; no radio, no air TX).

Starts the local hub engine against two mock companions and a raw Python client.
With hub.ini identity=1 send=1 (the client's hubid=1 hubs=1), a plain
CMD_SEND_TXT_MSG from the client is built by the hub as the main identity:
[ts][flags][text] sealed for the peer, raw TXT_MSG packet routed by the contact
record (direct when known, else flood), sent as [0x41][priority][packet]. The
mock pushes the peer's ACK in a 0x88 RX log; the hub matches it and synthesizes
MSG_SENT / ACK frames with the client's route.

  send+direct0      raw TXT_MSG direct 0 hops, decrypt + plaintext + ACK
  send+direct2      raw TXT_MSG direct 2 hops with 2-byte hashes
  send+flood        contact route unknown -> flood, priority 1
  send+secondary    primary refuses raw (ERR 1) -> retry via NodeB
  send+auto         NodeB hears the mesh much better (RX SNR): the same unified
                    radio rule as raw channels sends the raw DM through NodeB
  send+tablefull    primary answers ERR 3 -> standard fallback via primary
  send+silent       primary ignores raw -> 3 s timeout, standard fallback
  send+toobig       150-byte text does not fit the 15-byte route -> standard fallback
  send+off          identity only (send off): standard DM, no raw frame
  send+noident      send=1 without identity: ignored log, standard DM
  send+wrapped      client sends 0xA2 to secondary: raw via NodeA, replies wrapped

    python dev/harness/hub_send_probe.py
"""
import ctypes
import ctypes.wintypes as w
import hashlib
import hmac
import json
import os
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
HUB = os.path.join(REPO, "hub", "noconnect-hub.exe")
MOCK = os.path.join(HERE, "mock_companion.py")
RUN = os.path.join(HERE, "run-hubsend")
CFG = os.path.join(RUN, "hub.ini")
LOG = os.path.join(RUN, "hub.log")
RAW_A = os.path.join(RUN, "raw_a.log")
RAW_B = os.path.join(RUN, "raw_b.log")
ECHO_PRV = ("48e55717df9d36014ab4ebec4e364a7c5cd368afe33ded23c9ee4dab99dd926f"
            "581a1b9131ecde9e18225f5cc81a1f68d5e74185819949dbfdcc2e636c94a726")
ECHO_PUB = "cedc9a439ea6a4f4d23857256ce8ca5f991f4fa7c485e4331181d2039ccc76b3"
PEER_PUB = bytes([0x22]) * 32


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
        time.sleep(0.12)
    return False


def client_frame(body):
    return b"\x3c" + struct.pack("<H", len(body)) + body


def dm_cmd(ts, text, attempt=0):
    return (bytes([0x02, 0x00, attempt]) + struct.pack("<I", ts & 0xFFFFFFFF) +
            PEER_PUB[:6] + text)


def decode_txt_packet(hexpkt):
    """Decrypt a raw TXT_MSG from ECHO main identity to the mock contact."""
    from cryptography.hazmat.primitives.asymmetric import x25519
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    pkt = bytes.fromhex(hexpkt)
    if len(pkt) < 8:
        return None
    rt = pkt[0] & 0x03
    pt = (pkt[0] >> 2) & 0x0F
    if pt != 2:
        return None
    off = 1
    if rt in (0, 3):
        off += 4
    if len(pkt) <= off + 1:
        return None
    pbyte = pkt[off]
    width = ((pbyte >> 6) & 0x03) + 1
    hops = pbyte & 0x3F
    off += 1
    path = pkt[off:off + hops * width]
    off += hops * width
    if len(pkt) < off + 2 + 2 + 16:
        return None
    dest, src, sealed = pkt[off], pkt[off + 1], pkt[off + 2:]
    p = (1 << 255) - 19
    y = int.from_bytes(PEER_PUB, "little") & ((1 << 255) - 1)
    u = ((1 + y) * pow((1 - y) % p, p - 2, p) % p).to_bytes(32, "little")
    prv = bytes.fromhex(ECHO_PRV)
    sec = x25519.X25519PrivateKey.from_private_bytes(prv[:32]).exchange(
        x25519.X25519PublicKey.from_public_bytes(u))
    if hmac.new(sec, sealed[2:], hashlib.sha256).digest()[:2] != sealed[:2]:
        return None
    dec = Cipher(algorithms.AES(sec[:16]), modes.ECB()).decryptor()
    plain = dec.update(sealed[2:]) + dec.finalize()
    return {"rt": rt, "pt": pt, "width": width, "hops": hops, "path": path.hex(),
            "dest": dest, "src": src, "plain": plain}


def txt_raw_entries(path):
    out = []
    for e in read_jsonl(path):
        pkt = bytes.fromhex(e.get("packet", ""))
        if pkt and ((pkt[0] >> 2) & 0x0F) == 2:
            out.append(e)
    return out


def run_case(name, send_on, flags_a, flags_b, kind, text=b"hello raw", scope_key=None):
    shutil.rmtree(RUN, ignore_errors=True)
    os.makedirs(RUN)
    hub_port, pa, pb = free_port(), free_port(), free_port()
    while len({hub_port, pa, pb}) < 3:
        hub_port, pa, pb = free_port(), free_port(), free_port()
    a = ["--node-name", "NodeA", "--node-key", ECHO_PUB, "--export-key", ECHO_PRV,
         "--raw-log", RAW_A, "--quiet-chan"] + list(flags_a)
    b = ["--node-name", "NodeB", "--raw-log", RAW_B, "--quiet-chan"] + list(flags_b)
    mocks = []
    for port, extra in ((pa, a), (pb, b)):
        mocks.append(subprocess.Popen(
            [sys.executable, "-u", MOCK, "--port", str(port)] + extra,
            stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT))
    time.sleep(0.7)
    with open(CFG, "w", encoding="ascii", newline="\n") as f:
        f.write("listen=127.0.0.1:%d\nprimary=NodeA\n"
                "node=NodeA@127.0.0.1:%d\nnode=NodeB@127.0.0.1:%d\n"
                "log=%s\n" % (hub_port, pa, pb, LOG))
        if kind != "noident":
            f.write("identity=1\n")
        if send_on:
            f.write("send=1\n")
    hub = subprocess.Popen([HUB, CFG], cwd=REPO,
                           creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
                           stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    frames = []
    lock = threading.Lock()
    sock = None
    ok = True
    try:
        ok &= wait_for(lambda: "says its name is 'NodeA'" in read_text(LOG), 15)
        ok &= wait_for(lambda: "says its name is 'NodeB'" in read_text(LOG), 15)
        if kind != "noident":
            ok &= wait_for(lambda: "identity: 'NodeA' exported its key; echo recovery active" in read_text(LOG), 15)
        ok &= wait_for(lambda: "contacts: dump from 'NodeA' ended" in read_text(LOG), 15)
        time.sleep(1.0)
        sock = socket.create_connection(("127.0.0.1", hub_port), timeout=5)
        sock.settimeout(0.2)
        stop = [False]

        def reader(s=sock):
            buf = b""
            while not stop[0]:
                try:
                    chunk = s.recv(65536)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not chunk:
                    break
                buf += chunk
                while len(buf) >= 3:
                    if buf[0] != 0x3E:
                        buf = buf[1:]
                        continue
                    ln = buf[1] | (buf[2] << 8)
                    if len(buf) < 3 + ln:
                        break
                    body = bytes(buf[3:3 + ln])
                    buf = buf[3 + ln:]
                    if len(body) >= 2 and body[0] == 0xA0:
                        route, inner = body[1], body[2:]
                    else:
                        route, inner = -1, body
                    with lock:
                        frames.append((route, inner))

        threading.Thread(target=reader, daemon=True).start()
        time.sleep(0.6)
        ts = int(time.time())
        cmd = dm_cmd(ts, text)
        if scope_key:
            sock.sendall(client_frame(bytes([0x36, 0]) + scope_key))
            time.sleep(0.25)
        if kind == "wrapped":
            sock.sendall(client_frame(bytes([0xA2, 1]) + cmd))
            want_route = 1
        else:
            sock.sendall(client_frame(cmd))
            want_route = -1

        def find_msg(route, typ, t):
            end = time.time() + t
            while time.time() < end:
                with lock:
                    for r, inner in frames:
                        if r == route and inner and inner[0] == typ and len(inner) >= 9:
                            return inner
                time.sleep(0.1)
            return None

        def find_sent(route, t):
            end = time.time() + t
            while time.time() < end:
                with lock:
                    for r, inner in frames:
                        if r == route and len(inner) >= 10 and inner[0] == 0x06:
                            return inner
                time.sleep(0.1)
            return None

        want_raw = kind in ("direct0", "direct2", "flood", "secondary", "auto", "wrapped", "scoped", "tablefull", "silent")
        sent = find_sent(want_route, 8 if want_raw else 6)
        ack = find_msg(want_route, 0x82, 8)
        time.sleep(0.4)
        ht = read_text(LOG)
        ra = txt_raw_entries(RAW_A)
        rb = txt_raw_entries(RAW_B)
        info = {"sent": None, "ack": None, "raw_a": len(ra), "raw_b": len(rb), "pkt": False}
        tag = tmo = None
        if sent:
            tag = struct.unpack("<I", sent[2:6])[0]
            tmo = struct.unpack("<I", sent[6:10])[0]
            info["sent"] = "%08x tmo=%d" % (tag, tmo)
        if ack:
            info["ack"] = struct.unpack("<I", ack[1:5])[0] == tag
        raw_use = rb if kind in ("secondary", "auto") else ra
        if raw_use:
            d = decode_txt_packet(raw_use[0]["packet"])
            if d:
                pl = d["plain"]
                textlen = len(text)
                pad_ok = all(b == 0 for b in pl[5 + textlen:])
                info["pkt"] = (pl[:4] == struct.pack("<I", ts & 0xFFFFFFFF) and
                               pl[4] == 0 and pl[5:5 + textlen] == text and pad_ok and
                               d["dest"] == PEER_PUB[0] and d["src"] == 0xCE and
                               d["pt"] == 2)
                info["hdr"] = "%02x/%02x/%s hops=%d path=%s" % (
                    0 if False else (0x09 if d["rt"] == 1 else 0x0A),
                    ((d["width"] - 1) << 6) | d["hops"],
                    "flood" if d["rt"] == 1 else "direct", d["hops"], d["path"])
                info["prio"] = raw_use[0].get("priority")
                if scope_key:
                    rp = bytes.fromhex(raw_use[0]["packet"])
                    payload = rp[6:]
                    code = int.from_bytes(hmac.new(scope_key, bytes([2]) + payload,
                                                   hashlib.sha256).digest()[:2], "little")
                    if code == 0:
                        code = 1
                    elif code == 0xFFFF:
                        code = 0xFFFE
                    info["scoped"] = (len(rp) > 8 and rp[0] == 0x08 and rp[5] == 0x40 and
                                      rp[3:5] == b"\x00\x00" and
                                      rp[1:3] == struct.pack("<H", code))
        print("== case", name)
        for k, v in info.items():
            print("  %-7s %s" % (k, v))
        if not (ok and sent and ack and info["ack"]):
            ok = False
        if kind in ("direct0", "direct2", "flood", "secondary", "auto", "wrapped", "scoped"):
            if not (info["pkt"] and tag is not None and tag >= 0x80000000 and tmo == 15000):
                ok = False
            if kind in ("direct0", "secondary", "auto", "wrapped"):
                ok &= info.get("hdr", "").startswith("0a/00/direct hops=0")
                ok &= info.get("prio") == 0
            elif kind == "direct2":
                ok &= info.get("hdr", "").startswith("0a/42/direct hops=2 path=c1c2c3c4")
                ok &= info.get("prio") == 0
            elif kind == "scoped":
                ok &= info.get("scoped") is True and info.get("prio") == 1
                ok &= info["raw_a"] == 1 and info["raw_b"] == 0
                ok &= "accepted by 'NodeA'" in ht and "ACK for 'Mock node' matched" in ht
            else:
                ok &= info.get("hdr", "").startswith("09/40/flood hops=0")
                ok &= info.get("prio") == 1
            if kind == "secondary":
                ok &= info["raw_a"] == 0 and info["raw_b"] == 1
                ok &= "retrying via 'NodeB'" in ht and "accepted by 'NodeB'" in ht
                ok &= "ACK for 'Mock node' matched" in ht and "via 'NodeB'" in ht
            elif kind == "auto":
                ok &= info["raw_a"] == 0 and info["raw_b"] == 1
                ok &= "accepted by 'NodeB'" in ht
                ok &= "ACK for 'Mock node' matched" in ht and "via 'NodeB'" in ht
            elif kind == "wrapped":
                ok &= info["raw_a"] == 1 and info["raw_b"] == 0
                ok &= "accepted by 'NodeA'" in ht
            else:
                ok &= info["raw_a"] == 1 and info["raw_b"] == 0
                ok &= "accepted by 'NodeA'" in ht and "ACK for 'Mock node' matched" in ht
        elif kind in ("tablefull", "silent"):
            # attempt packet was built correctly, then the hub fell back to the standard command
            ok &= info["raw_a"] == 1 and info["pkt"]
            ok &= tag is not None and tag < 0x80000000 and tmo == 15000
            if kind == "tablefull":
                ok &= "refused raw DM" in ht and "falls back to standard send via 'NodeA'" in ht
            else:
                ok &= "no answer to CMD_SEND_RAW_PACKET from 'NodeA'" in ht
                ok &= "falls back to standard send via 'NodeA'" in ht
        elif kind == "toobig":
            ok &= info["raw_a"] == 0 and info["raw_b"] == 0
            ok &= tag is not None and tag < 0x80000000
            ok &= "rawsend:" not in ht
        elif kind == "off":
            ok &= info["raw_a"] == 0 and info["raw_b"] == 0
            ok &= tag is not None and tag < 0x80000000
            ok &= "rawsend:" not in ht
        elif kind == "noident":
            ok &= info["raw_a"] == 0 and info["raw_b"] == 0
            ok &= tag is not None and tag < 0x80000000
            ok &= "rawsend: send=1 ignored because the identity layer is off" in ht
    finally:
        try:
            if sock:
                sock.close()
        except Exception:
            pass
        try:
            hub.send_signal(signal.CTRL_BREAK_EVENT)
            hub.wait(6)
        except Exception:
            try:
                hub.terminate()
            except Exception:
                pass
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
ok &= run_case("send+direct0", True, ["--raw-dm-ack"], [], "direct0")
ok &= run_case("send+direct2", True,
               ["--raw-dm-ack", "--mock-node-path-len", "66", "--mock-node-path", "c1c2c3c4"],
               ["--mock-node-path-len", "66", "--mock-node-path", "c1c2c3c4"], "direct2")
ok &= run_case("send+flood", True,
               ["--raw-dm-ack", "--mock-node-path-len", "255"],
               ["--mock-node-path-len", "255"], "flood")
ok &= run_case("send+scoped", True,
               ["--raw-dm-ack", "--mock-node-path-len", "255"],
               ["--mock-node-path-len", "255"], "scoped",
               scope_key=hashlib.sha256(b"#mow").digest()[:16])
ok &= run_case("send+secondary", True, ["--unsupported", "0x41"], ["--raw-dm-ack"], "secondary")
ok &= run_case("send+tablefull", True, ["--raw-err-code", "3"], [], "tablefull")
ok &= run_case("send+silent", True, ["--raw-silent"], [], "silent")
ok &= run_case("send+toobig", True,
               ["--mock-node-path-len", "15", "--mock-node-path", "aa" * 15],
               ["--mock-node-path-len", "15", "--mock-node-path", "aa" * 15],
               "toobig", text=b"A" * 150)
ok &= run_case("send+off", False, [], [], "off")
ok &= run_case("send+noident", True, [], [], "noident")
ok &= run_case("send+wrapped", True, ["--raw-dm-ack"], [], "wrapped")
ok &= run_case("send+auto", True,
               ["--raw-dm-ack", "--rx-extra", "12", "--rx-extra-snr", "-4"],
               ["--raw-dm-ack", "--rx-extra", "20", "--rx-extra-snr", "12"], "auto")
print("ok=%d" % (1 if ok else 0))
sys.exit(0 if ok else 1)
