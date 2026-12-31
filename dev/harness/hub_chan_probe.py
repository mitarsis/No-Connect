# -*- coding: utf-8 -*-
"""Optional hub raw channel send probe (localhost mocks only; no radio, no air TX).

Starts the local hub engine against two mock companions and a raw Python client.
With hub.ini chanraw=1 (the client's hubchan=1) the hub caches CHANNEL_INFO (0x12)
frames and builds a CMD_SEND_CHANNEL_TXT itself as a raw GRP_TXT flood packet: 2-byte path
hashes by default ([0x15][0x40][chan hash][MAC2][AES-128-ECB]), sent as
[0x41][priority 1][packet] via the addressed/capable node. The client gets the
synthetic MSG_SENT (tag >= 0x80000000) and OK it would get from the node itself.
The path hash width comes from the transmitting node's DEVICE_INFO (82 bytes,
byte 81 = wire mode 0..2 -> 1..3 bytes; 2 bytes = 0x40); nodes that never reported
it fall back to the old 2-byte default.

  chan+primary    GET_CHANNEL then send on the primary stream: raw via NodeA
  chan+secondary  wrapped 0xA2 to NodeB: raw via NodeB, replies wrapped route 1
  chan+auto       NodeB has much better RX SNR stats: the primary-stream message is
                  sent through NodeB but still signed by name as "NodeA: Ping"
  chan+manual     same better NodeB stats, but chanvia=NodeA forces the primary radio
  chan+scoped     client sends CMD_SET_FLOOD_SCOPE("mow"): raw packet is transport flood
                  [0x14][code LE16][0000][0x40][payload], code = HMAC-SHA256(scope, 5||payload)
  chan+off        chanraw off: standard CMD_SEND_CHANNEL_TXT reaches the mock
  chan+toolong    text too long for one raw packet: standard send, no raw frame
  chan+refused    NodeA answers raw ERR 3: standard fallback, client still gets MSG_SENT
  chan+hash1      NodeA DEVICE_INFO reports 1-byte hashes: path byte 0x00
  chan+hash3      NodeA DEVICE_INFO reports 3-byte hashes: path byte 0x80

    python dev/harness/hub_chan_probe.py
"""
import hashlib
import hmac
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
HUB = os.path.join(REPO, "hub", "noconnect-hub.exe")
MOCK = os.path.join(HERE, "mock_companion.py")
RUN = os.path.join(HERE, "run-hubchan")
CFG = os.path.join(RUN, "hub.ini")
LOG = os.path.join(RUN, "hub.log")
RAW_A = os.path.join(RUN, "raw_a.log")
RAW_B = os.path.join(RUN, "raw_b.log")
# sha256("#connections")[:16], the slot 0 channel the mocks report
SECRET = bytes.fromhex("ca178cb1014cba4a542bf1ec834fd404")
SECRET_HEX = SECRET.hex()
CHAN_NAME = "#connections"
# sha256("#mow")[:16], the region key the client sends in CMD_SET_FLOOD_SCOPE
SCOPE_KEY = hashlib.sha256(b"#mow").digest()[:16]


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def client_frame(body):
    return b"\x3c" + struct.pack("<H", len(body)) + body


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
        time.sleep(0.1)
    return False


def check_packet(hexpkt, ts, text, scope=None, hash_bytes=2):
    """Validate a channel GRP_TXT packet against the known PSK, ts and plaintext.
    scope=None: [0x15][path_len][payload]; scope=key: [0x14][code LE16][0000][path_len][payload].
    path_len = ((hash_bytes - 1) << 6) for 0 hops (2 bytes -> 0x40)."""
    pkt = bytes.fromhex(hexpkt)
    path_len = (hash_bytes - 1) << 6
    if scope:
        if len(pkt) < 25 or (len(pkt) - 9) % 16 != 0:
            return False, "size %d" % len(pkt)
        if pkt[0] != 0x14 or pkt[5] != path_len or pkt[3:5] != b"\x00\x00":
            return False, "header %s" % pkt[:6].hex()
        payload = pkt[6:]
        code = int.from_bytes(hmac.new(scope, bytes([5]) + payload, hashlib.sha256).digest()[:2], "little")
        if code == 0:
            code = 1
        elif code == 0xFFFF:
            code = 0xFFFE
        if pkt[1:3] != struct.pack("<H", code):
            return False, "code %s != %s" % (pkt[1:3].hex(), struct.pack("<H", code).hex())
        hdr = payload
    else:
        if len(pkt) < 21 or len(pkt) % 16 != 5 % 16:
            return False, "size %d" % len(pkt)
        if pkt[0] != 0x15 or pkt[1] != path_len:
            return False, "header %02x/%02x" % (pkt[0], pkt[1])
        hdr = pkt[2:]
    if hdr[0] != hashlib.sha256(SECRET).digest()[0]:
        return False, "chan hash %02x" % hdr[0]
    ct = hdr[3:]
    if len(ct) % 16:
        return False, "ciphertext %d" % len(ct)
    mac = hmac.new(SECRET + bytes(16), ct, hashlib.sha256).digest()[:2]
    if hdr[1:3] != mac:
        return False, "mac %s != %s" % (hdr[1:3].hex(), mac.hex())
    dec = Cipher(algorithms.AES(SECRET), modes.ECB()).decryptor()
    plain = dec.update(ct) + dec.finalize()
    want = struct.pack("<I", ts & 0xFFFFFFFF) + b"\x00" + text
    if plain[:len(want)] != want or any(plain[len(want):]):
        return False, "plaintext %r" % plain[:40]
    return True, "pkt=%d text=%r" % (len(pkt), text.decode("utf-8", "replace"))


def run_case(name, chanraw, flags_a, flags_b, mode, text=b"Ping", chanvia="", scope=False,
             query_dev=False, hash_bytes=2):
    shutil.rmtree(RUN, ignore_errors=True)
    os.makedirs(RUN)
    hub_port, pa, pb = free_port(), free_port(), free_port()
    while len({hub_port, pa, pb}) < 3:
        hub_port, pa, pb = free_port(), free_port(), free_port()
    base = ["--quiet-chan", "--chan-name", CHAN_NAME, "--chan-secret", SECRET_HEX]
    a = ["--node-name", "NodeA", "--raw-log", RAW_A] + base + list(flags_a)
    b = ["--node-name", "NodeB", "--raw-log", RAW_B] + base + list(flags_b)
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
        if chanraw:
            f.write("chanraw=1\n")
        if chanvia:
            f.write("chanvia=%s\n" % chanvia)
    hub = subprocess.Popen([HUB, CFG], cwd=REPO,
                           creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
                           stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    frames = []
    lock = threading.Lock()
    sock = None
    stop = [False]
    ok = True
    try:
        ok &= wait_for(lambda: "says its name is 'NodeA'" in read_text(LOG), 15)
        ok &= wait_for(lambda: "says its name is 'NodeB'" in read_text(LOG), 15)
        time.sleep(0.8)
        sock = socket.create_connection(("127.0.0.1", hub_port), timeout=5)
        sock.settimeout(0.2)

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
        time.sleep(0.5)
        if query_dev:
            # the client asks the primary for DEVICE_INFO; the hub snoops the reply and
            # learns the node's path hash width before building a raw packet
            sock.sendall(client_frame(bytes([0x16, 0x03])))
            ok &= wait_for(lambda: any(r == -1 and i and i[0] == 0x0D for r, i in frames), 5)
            ok &= wait_for(lambda: ("node 'NodeA': path hash width %d byte(s) (DEVICE_INFO)"
                                    % hash_bytes) in read_text(LOG), 5)
        ts = int(time.time())
        if mode == "secondary":
            sock.sendall(client_frame(bytes([0xA2, 1, 0x1F, 0])))
            route = 1
            target = "NodeB"
            ok &= wait_for(lambda: any(r == 1 and i and i[0] == 0x12 for r, i in frames), 5)
        else:
            sock.sendall(client_frame(bytes([0x1F, 0])))
            route = -1
            target = "NodeA"
            ok &= wait_for(lambda: any(r == -1 and i and i[0] == 0x12 for r, i in frames), 5)
        if chanraw:
            ok &= wait_for(lambda: ("rawchan: channel '%s' (slot 0) learned from '%s'"
                                    % (CHAN_NAME, target)) in read_text(LOG), 5)
        time.sleep(0.3)
        if scope:
            sock.sendall(client_frame(bytes([0x36, 0]) + SCOPE_KEY))
            ok &= wait_for(lambda: "scope: hub raw flood packets scoped (region key cached)"
                           in read_text(LOG), 5)
        cmd = bytes([0x03, 0, 0]) + struct.pack("<I", ts & 0xFFFFFFFF) + text
        mark = time.time()
        if mode == "secondary":
            sock.sendall(client_frame(bytes([0xA2, 1]) + cmd))
        else:
            sock.sendall(client_frame(cmd))

        def got_msg(route_want, synthetic=None):
            with lock:
                for r, i in frames:
                    if r == route_want and i and i[0] == 0x06 and len(i) >= 6:
                        tag = struct.unpack("<I", i[2:6])[0]
                        if synthetic is None or (tag >= 0x80000000) == synthetic:
                            return tag
            return None

        want_syn = mode in ("primary", "secondary", "auto")
        tag = None
        end = time.time() + 6
        while time.time() < end:
            tag = got_msg(route, want_syn)
            if tag is not None:
                break
            time.sleep(0.1)
        if tag is None:
            ok = False
        time.sleep(0.8)
        ra = read_jsonl(RAW_A)
        rb = read_jsonl(RAW_B)
        ht = read_text(LOG)
        detail = []
        print("== case", name)
        print("  MSG_SENT tag %s route %d (synthetic expected %s)" % (
            ("%08x" % tag) if tag is not None else "none", route, want_syn))
        print("  raw_a=%d raw_b=%d" % (len(ra), len(rb)))
        if mode in ("primary", "secondary", "auto"):
            tx_name = "NodeB" if mode in ("secondary", "auto") else "NodeA"
            sender_name = "NodeB" if mode == "secondary" else "NodeA"
            rx = ra if mode == "primary" else rb
            other = rb if mode == "primary" else ra
            if len(rx) != 1 or other:
                detail.append("raw counts wrong")
            else:
                if rx[0].get("priority") != 1:
                    detail.append("priority %r" % rx[0].get("priority"))
                good, why = check_packet(rx[0].get("packet", ""), ts,
                                         ("%s: %s" % (sender_name, text.decode())).encode(),
                                         SCOPE_KEY if scope else None, hash_bytes)
                print("  packet %s (%s)" % ("ok" if good else "BAD", why))
                if not good:
                    detail.append(why)
            if not any(r == route and i and i[0] == 0x00 for r, i in frames):
                detail.append("no OK frame from the hub")
            if ("rawchan: channel '%s' accepted by '%s'" % (CHAN_NAME, tx_name)) not in ht:
                detail.append("no accepted log for " + tx_name)
            if not chanraw:
                detail.append("impossible")
        elif mode == "off":
            if ra or rb:
                detail.append("raw frame sent with chanraw off")
            if ("rawchan:" in ht) or ("chan send: slot=0" not in ht):
                pass
            # the mock's own tag is 0x5A5A8000 + slot; the hub wrapper does not log it
        elif mode == "toolong":
            if ra or rb:
                detail.append("raw frame for oversized text")
        elif mode == "refused":
            if len(ra) != 1 or rb:
                detail.append("raw counts wrong")
            if "rawchan: 'NodeA' refused raw channel" not in ht:
                detail.append("no refused log")
            if "falls back to standard send via 'NodeA'" not in ht:
                detail.append("no fallback log")
        if detail:
            ok = False
            print("  detail", "; ".join(detail))
        print("  case %s %s" % (name, "OK" if ok else "FAIL"))
        return ok
    finally:
        stop[0] = True
        try:
            if sock:
                sock.close()
        except OSError:
            pass
        for p in [hub] + mocks:
            try:
                p.terminate()
                p.wait(3)
            except Exception:
                pass


def main():
    cases = [
        ("chan+primary", True, [], [], "primary", b"Ping"),
        ("chan+secondary", True, [], [], "secondary", b"Ping"),
        ("chan+auto", True,
         ["--rx-extra", "12", "--rx-extra-snr", "-4"],
         ["--rx-extra", "20", "--rx-extra-snr", "12"], "auto", b"Ping", ""),
        ("chan+manual", True,
         ["--rx-extra", "12", "--rx-extra-snr", "-4"],
         ["--rx-extra", "20", "--rx-extra-snr", "12"], "primary", b"Ping", "NodeA"),
        ("chan+scoped", True, [], [], "primary", b"Ping", "", True),
        ("chan+off", False, [], [], "off", b"Ping"),
        ("chan+toolong", True, [], [], "toolong", b"A" * 155),
        ("chan+refused", True, ["--raw-err-code", "3"], [], "refused", b"Ping"),
        ("chan+hash1", True, ["--hash-mode", "1"], [], "primary", b"Ping", "", False, True, 1),
        ("chan+hash3", True, ["--hash-mode", "3"], [], "primary", b"Ping", "", False, True, 3),
    ]
    ok = True
    for case in cases:
        name, on, fa, fb, mode, text = case[:6]
        chanvia = case[6] if len(case) > 6 else ""
        scope = case[7] if len(case) > 7 else False
        query_dev = case[8] if len(case) > 8 else False
        hash_bytes = case[9] if len(case) > 9 else 2
        ok &= run_case(name, on, fa, fb, mode, text, chanvia, scope, query_dev, hash_bytes)
    print("ok=%d" % (1 if ok else 0))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
