# -*- coding: utf-8 -*-
"""Firmware checklist for a MeshCore companion on a serial port.

    python dev/harness/fw_checklist.py --port COM6 [--reset] [--burst]

Runs the transport-agnostic compatibility scenario against a real node with read-only /
local commands only (no radio TX):
  APP_START -> SELF_INFO; DEVICE_QUERY; GET_CONTACTS dump; 40 GET_CHANNEL; TIME;
  GET_AUTOADD; GET_TUNING; GET_CUSTOM_VARS (0x15); EXPORT_PRIVATE_KEY + pubkey check;
  close/reopen without reset; optional --burst: 40 GET_CHANNEL frames in one write
  (stress test; a wedged node is revived with a reset pulse before the script exits).
Use --reset when the node may be wedged or before a reproducible run; close the client
(and hub) first: the port is exclusive. pyserial is required (dev machine only).
"""
import argparse
import io
import struct
import sys
import time

import serial


def frame(body):
    return bytes([0x3C]) + struct.pack("<H", len(body)) + bytes(body)


def u32(b, o):
    return struct.unpack_from("<I", b, o)[0]


# --- Ed25519 public key from the MeshCore expanded private key (clamped scalar) ---
_P = 2 ** 255 - 19
_D = -121665 * pow(121666, _P - 2, _P) % _P
_I = pow(2, (_P - 1) // 4, _P)


def _xrecover(y):
    xx = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P) % _P
    x = pow(xx, (_P + 3) // 8, _P)
    if (x * x - xx) % _P != 0:
        x = (x * _I) % _P
    return _P - x if x % 2 else x


_BY = 4 * pow(5, _P - 2, _P) % _P
_BX = _xrecover(_BY)
_B = (_BX, _BY, 1, (_BX * _BY) % _P)


def _add(p, q):
    x1, y1, z1, t1 = p
    x2, y2, z2, t2 = q
    a = (y1 - x1) * (y2 - x2) % _P
    b = (y1 + x1) * (y2 + x2) % _P
    c = 2 * t1 * t2 * _D % _P
    d = 2 * z1 * z2 % _P
    e = (b - a) % _P
    f = (d - c) % _P
    g = (d + c) % _P
    h = (b + a) % _P
    return (e * f % _P, g * h % _P, f * g % _P, e * h % _P)


def _mul(p, n):
    q = (0, 1, 1, 0)
    while n > 0:
        if n & 1:
            q = _add(q, p)
        p = _add(p, p)
        n >>= 1
    return q


def _encode(p):
    x, y, z, _ = p
    zi = pow(z, _P - 2, _P)
    x = x * zi % _P
    y = y * zi % _P
    bits = [(y >> i) & 1 for i in range(255)] + [x & 1]
    return bytes(sum(bits[i * 8 + j] << j for j in range(8)) for i in range(32))


def pub_from_expanded(k64):
    return _encode(_mul(_B, int.from_bytes(k64[:32], "little")))


class Link:
    def __init__(self, port):
        self.ser = serial.Serial()
        self.ser.port = port
        self.ser.baudrate = 115200
        self.ser.bytesize = 8
        self.ser.parity = "N"
        self.ser.stopbits = 1
        self.ser.timeout = 0.02
        self.ser.dtr = False
        self.ser.rts = False
        self.buf = bytearray()

    def open(self):
        self.ser.open()
        self.ser.dtr = False
        self.ser.rts = False
        time.sleep(0.5)
        self.buf.clear()
        self.ser.reset_input_buffer()

    def close(self):
        try:
            self.ser.close()
        except Exception:
            pass

    def reset(self):
        self.buf.clear()
        self.ser.dtr = False
        self.ser.rts = True
        time.sleep(0.15)
        self.ser.rts = False
        time.sleep(1.4)
        self.ser.reset_input_buffer()

    def send(self, body):
        self.ser.write(frame(body))
        self.ser.flush()

    def pump(self, sec, stop=None):
        t0 = time.time()
        out = []
        while time.time() - t0 < sec:
            c = self.ser.read(4096)
            if not c:
                time.sleep(0.002)
                if stop and stop(out):
                    return out
                continue
            self.buf.extend(c)
            while True:
                i = self.buf.find(0x3E)
                if i < 0:
                    self.buf.clear()
                    break
                if len(self.buf) - i < 3:
                    if i:
                        del self.buf[:i]
                    break
                ln = self.buf[i + 1] | (self.buf[i + 2] << 8)
                if len(self.buf) - i - 3 < ln:
                    if i:
                        del self.buf[:i]
                    break
                f = bytes(self.buf[i + 3:i + 3 + ln])
                del self.buf[:i + 3 + ln]
                out.append(f)
                if stop and stop(out):
                    return out
        return out

    def ask(self, body, want, sec=2.0):
        self.send(body)
        return self.pump(sec, lambda fs: any(f and f[0] in want for f in fs))


def handshake(lk, tries=8):
    start = bytes([0x01, 0x03, 0, 0, 0, 0, 0, 0]) + b"mchub"
    for _ in range(tries):
        fs = lk.ask(start, {0x05}, 1.5)
        si = next((f for f in fs if f and f[0] == 0x05), None)
        if si:
            return si
    return None


def decode_vars(payload):
    out = bytearray()
    for i, b in enumerate(payload):
        if b == 0:
            if i + 1 < len(payload) and payload[i + 1] == ord(":"):
                continue
            out.append(ord(" "))
        else:
            out.append(b)
    return out.decode("utf-8", "replace").strip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", required=True)
    ap.add_argument("--reset", action="store_true")
    ap.add_argument("--burst", action="store_true")
    args = ap.parse_args()
    res = []

    def check(name, ok, note=""):
        res.append(bool(ok))
        print("%-46s %s  %s" % (name, "ok" if ok else "FAIL", note), flush=True)

    lk = Link(args.port)
    try:
        lk.open()
        if args.reset:
            lk.reset()
        si = handshake(lk)
        if not si:
            check("APP_START -> SELF_INFO", False, "no answer")
            print("ok=0")
            return 1
        name = si[58:].split(b"\0")[0].decode("utf-8", "replace")
        pub = si[4:36]
        check("APP_START -> SELF_INFO", True, "name=%r len=%d" % (name, len(si)))
        print("   SELF_INFO: type=%d tx=%d/%d freq=%.3f MHz bw=%.1f kHz SF%d CR%d "
              "props=%s" % (si[1], si[2], si[3], u32(si, 48) / 1000.0, u32(si, 52) / 1000.0,
                            si[56], si[57], si[44:48].hex()))

        # DEVICE_QUERY: 2-byte form (client); old firmware answers ERR 01
        fs = lk.ask(bytes([0x16, 0x03]), {0x0D, 0x01}, 2.0)
        di = next((f for f in fs if f and f[0] == 0x0D), None)
        max_ch = 40
        if di and len(di) >= 80:
            max_ch = di[3] or 40
            print("   DEVICE_INFO: fw=%d max_contacts=%d max_channels=%d model=%r ver=%r "
                  "repeat=%d hash=%d" % (di[1], di[2] * 2, di[3],
                                         di[20:60].split(b"\0")[0].decode("utf-8", "replace"),
                                         di[60:80].split(b"\0")[0].decode("utf-8", "replace"),
                                         di[80] if len(di) > 80 else -1,
                                         di[81] if len(di) > 81 else -1))
            check("DEVICE_QUERY -> DEVICE_INFO", True, "len=%d" % len(di))
        else:
            err = next((f for f in fs if f and f[0] == 0x01), None)
            check("DEVICE_QUERY -> DEVICE_INFO", bool(err), "unsupported (ERR %s)" % (
                err.hex() if err else "no reply"))

        # contacts dump (a freshly flashed node has 0 contacts: compare with CONTACT_START count)
        t0 = time.time()
        lk.send(bytes([0x04]))
        fs = lk.pump(12.0, lambda x: any(f and f[0] == 0x04 for f in x))
        recs = [f for f in fs if f and f[0] == 0x03]
        done = any(f and f[0] == 0x04 for f in fs)
        startf = next((f for f in fs if f and f[0] == 0x02), None)
        declared = u32(startf, 1) if startf and len(startf) >= 5 else -1
        lens = sorted(set(len(r) for r in recs))
        check("GET_CONTACTS dump", done and startf is not None and declared == len(recs),
              "records=%d declared=%d lens=%s end=%s %.1fs" % (
                  len(recs), declared, lens, done, time.time() - t0))

        # channels, one by one (paced)
        got = 0
        named = []
        for idx in range(max_ch):
            fs = lk.ask(bytes([0x1F, idx]), {0x12, 0x01}, 0.6)
            f = next((x for x in fs if x and x[0] == 0x12), None)
            if f and len(f) >= 50:
                got += 1
                nm = f[2:34].split(b"\0")[0].decode("utf-8", "replace")
                if nm:
                    named.append((idx, nm))
        check("GET_CHANNEL x%d (paced)" % max_ch, got == max_ch, "replies=%d named=%d" % (
            got, len(named)))

        fs = lk.ask(bytes([0x05]), {0x09}, 1.5)
        f = next((x for x in fs if x and x[0] == 0x09 and len(x) >= 5), None)
        if f:
            check("GET_DEVICE_TIME", True, "node=%d pc=%d diff=%ds" % (
                u32(f, 1), int(time.time()), u32(f, 1) - int(time.time())))
        else:
            check("GET_DEVICE_TIME", False, "no CURR_TIME")

        fs = lk.ask(bytes([0x3B]), {0x19, 0x01, 0x0F}, 1.5)
        f = next((x for x in fs if x and x[0] == 0x19), None)
        check("GET_AUTOADD_CONFIG", f is not None, f.hex() if f else fs[:1].__repr__())

        fs = lk.ask(bytes([0x2B]), {0x17, 0x01, 0x0F}, 1.5)
        f = next((x for x in fs if x and x[0] == 0x17), None)
        check("GET_TUNING_PARAMS", f is not None, f.hex() if f else "")

        fs = lk.ask(bytes([0x28]), {0x15, 0x21, 0x01, 0x0F}, 1.5)
        f = next((x for x in fs if x and x[0] in (0x15, 0x21)), None)
        note = ""
        if f is not None:
            code = "0x%02x" % f[0]
            note = "code=%s %r" % (code, decode_vars(f[1:])[:80]) if len(f) > 1 else "code=%s empty" % code
        check("GET_CUSTOM_VARS", f is not None and f[0] == 0x15, note)

        fs = lk.ask(bytes([0x17]), {0x0E, 0x0F, 0x01}, 2.0)
        f = next((x for x in fs if x and x[0] == 0x0E and len(x) >= 65), None)
        if f:
            k64 = f[1:65]
            derived = pub_from_expanded(k64)
            check("EXPORT_PRIVATE_KEY -> pubkey", derived == pub,
                  "derived=%s... self=%s..." % (derived.hex()[:12], pub.hex()[:12]))
        else:
            check("EXPORT_PRIVATE_KEY -> pubkey", False, "no PRIVATE_KEY frame")

        # reopen the port without a reset
        lk.close()
        time.sleep(0.6)
        lk = Link(args.port)
        lk.open()
        si2 = handshake(lk)
        check("reopen port without reset -> SELF_INFO", bool(si2),
              "name=%r" % (si2[58:].split(b"\0")[0].decode("utf-8", "replace") if si2 else "?"))

        if args.burst:
            def time_alive():
                ok = 0
                for _ in range(3):
                    fs = lk.ask(bytes([0x05]), {0x09}, 1.0)
                    if any(x and x[0] == 0x09 for x in fs):
                        ok += 1
                    time.sleep(0.1)
                return ok
            if not handshake(lk):
                handshake(lk)
            blob = b"".join(frame(bytes([0x1F, i])) for i in range(40))
            lk.ser.write(blob)
            lk.ser.flush()
            t0 = time.time()
            n = 0
            while time.time() - t0 < 2.5:
                for x in lk.pump(0.05):
                    if x and x[0] == 0x12:
                        n += 1
            alive = time_alive()
            check("burst 40x GET_CHANNEL (200 B one write)", n == 40 and alive == 3,
                  "replies=%d/40, heartbeat after=%d/3" % (n, alive))
            if alive < 3 or n < 40:
                print("   node wedged by the burst: reset pulse + recovery check", flush=True)
                lk.reset()
                si3 = handshake(lk)
                check("reset pulse revives the node", bool(si3))
    finally:
        lk.close()
    passed = sum(1 for r in res if r)
    print("checks=%d passed=%d" % (len(res), passed))
    print("ok=%d" % (1 if res and passed == len(res) else 0))
    return 0 if res and passed == len(res) else 1


if __name__ == "__main__":
    sys.exit(main())
