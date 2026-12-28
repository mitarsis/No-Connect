"""Mock MeshCore companion over TCP: enough of the protocol to exercise the client's
room-login path without a radio and without a real node.

    python dev/harness/mock_companion.py [--port 5099]

Handshake, contacts (including one type-3 "room"), channels and device info are static.
CMD_SEND_LOGIN is checked byte by byte: the pubkey must be the room's, the password must
be "hello" (the documented guest default). On success the mock pushes 0x85 and then three
stored room posts as PKT_CONTACT_MSG_V3, which is what a real room server does after login.

Nothing here touches the air: it listens on localhost and speaks the same frames a
companion node would send over TCP.
"""
import argparse
import hashlib
import json
import socket
import struct
import sys
import threading
import time

PKT_CONTACT_START = 0x02
PKT_CONTACT = 0x03
PKT_CONTACT_END = 0x04
PKT_SELF_INFO = 0x05
PKT_DEVICE_INFO = 0x0D
PKT_CHANNEL_INFO = 0x12
PKT_LOGIN_SUCCESS = 0x85
PKT_LOGIN_FAIL = 0x86
PKT_CONTACT_MSG_V3 = 0x10
DM_TAG = [0]
NO_ACK = False
SENT_NO_ACK = False
DM_SENT_DELAY = []        # per-connection seconds before MSG_SENT for command 1,2,...
DM_ACK_DELAY = []         # per-connection seconds before ACK for command 1,2,...
PUSH_DMS = []             # [(6-byte prefix, text)] pushed after the first contact dump
PUSH_DM_DELAY = 0.0       # seconds to wait after that dump before pushing them
PKT_MESSAGES_WAITING = 0x83
PKT_NO_MORE_MSGS = 0x0A
CMD_SYNC_NEXT_MESSAGE = 0x0A

CMD_APP_START = 0x01
CMD_GET_CONTACTS = 0x04
CMD_DEVICE_QUERY = 0x16
CMD_GET_CHANNEL = 0x1F
CMD_SEND_LOGIN = 0x1A
CMD_SET_FLOOD_SCOPE = 0x36
CMD_SEND_TXT_MSG = 0x02
CMD_RESET_PATH = 0x0D
CMD_REMOVE_CONTACT = 0x0F
CMD_GET_BATT_AND_STORAGE = 0x14
CMD_GET_STATS = 0x38
CMD_GET_DEVICE_TIME = 0x05
CMD_SEND_TELEMETRY_REQ = 0x27
CMD_SET_DEVICE_TIME = 0x06
CMD_SET_OTHER_PARAMS = 0x26
CMD_SEND_SELF_ADVERT = 0x07
CMD_REBOOT = 0x13
CMD_GET_CONTACT_BY_KEY = 0x1E
CMD_GET_TUNING_PARAMS = 0x2B
CMD_SET_PATH_HASH_MODE = 0x3D
CMD_SET_CHANNEL = 0x20
CMD_SET_AUTOADD_CONFIG = 0x3A
CMD_GET_AUTOADD_CONFIG = 0x3B
CMD_LOGOUT = 0x1D
CMD_EXPORT_CONTACT = 0x11
CMD_IMPORT_CONTACT = 0x12
CMD_ADD_UPDATE_CONTACT = 0x09
CMD_GET_ADVERT_PATH = 0x2A
CMD_RUN_CLI_COMMAND = 0x42
PKT_CLI_REPLY = 0x1D
CMD_SEND_PATH_DISCOVERY_REQ = 0x34
CMD_SEND_CONTROL_DATA = 0x37
PKT_CONTROL_DATA = 0x8E
CMD_EXPORT_PRIVATE_KEY = 0x17
CMD_IMPORT_PRIVATE_KEY = 0x18
CMD_SET_DEVICE_PIN = 0x25
CMD_GET_CUSTOM_VARS = 0x28
CMD_SET_CUSTOM_VAR = 0x29
CMD_SEND_BINARY_REQ = 0x32
CMD_FACTORY_RESET = 0x33
CMD_SEND_RAW_PACKET = 0x41
RAW_LOG = ""             # --raw-log: append one JSON line per CMD_SEND_RAW_PACKET frame
RAW_ERR_CODE = -1        # --raw-err-code N: answer raw packets with ERR 0x01 N
RAW_SILENT = False       # --raw-silent: never answer CMD_SEND_RAW_PACKET
RX_EXTRA = 0             # --rx-extra N: push N extra 0x88 rx log frames after handshake
RX_EXTRA_SNR = 0.0       # --rx-extra-snr DB: SNR of those frames
RAW_DM_ACK = False       # --raw-dm-ack: after OK to a raw TXT_MSG, push a matching 0x88 ACK
ECHO_LOG = ""            # --echo-log: write the pushed echo plaintext metadata as JSON
MOCK_PATH_LEN = None     # --mock-node-path-len: path_len byte of the Mock node contact
MOCK_PATH = b""          # --mock-node-path: route bytes for that contact
PKT_CUSTOM_VARS = 0x15   # upstream RESP_CODE_CUSTOM_VARS = 21 (0x15)
PKT_BINARY_RESPONSE = 0x8C
BIN_TAG = 0x1234ABCD
PKT_PRIVATE_KEY = 0x0E
MOCK_PRV = bytes(range(64))
PKT_AUTOADD_CONFIG = 0x19
PKT_EXPORT_CONTACT = 0x0B
PKT_ADVERT_PATH = 0x16
PKT_PATH_DISCOVERY = 0x8D
PKT_MSG_SENT = 0x06
AUTOADD = 0x0E          # chat | repeater | room, no overwrite, no sensors
AUTOADD_HOPS = 2
REMEMBER_ADDS = False   # --remember-adds: CMD_ADD_UPDATE_CONTACT joins the contact dump
EXTRA_CONTACTS = []     # [(pub32, type, name)] added by the client in this mock run
HASH_MODE = 1           # path hash length in bytes (1..3), changed by 0x3D; wire byte is HASH_MODE - 1 (firmware is 0-based)
# firmware profile (--fw / --model / ...): what DEVICE_INFO reports and how the mock behaves
FW_CODE = 3             # protocol code; below 3 sends the short legacy DEVICE_INFO
FW_VERSION = "mock-1.0"
FW_MODEL = "Mock board"
FW_BUILD = "15 Oct 2026"
MAX_CONTACTS = 120      # even: DEVICE_INFO carries MAX_CONTACTS / 2
MAX_CHANNELS = 8
REPEAT_EN = 0
NO_SELF_INFO = False    # --no-self-info: accept the link, answer APP_START with silence
NO_DEVICE_INFO = False  # --no-device-info: never answer CMD_DEVICE_QUERY
UNSUPPORTED = set()     # --unsupported: command codes answered with ERR 0x01, 0x01
DISABLED = set()        # --disabled: command codes answered with one byte 0x0F
GARBAGE_FRAMES = False  # --garbage-frames: push malformed contact/channel records
EXPORT_BLOB = bytes([0x5A]) * 120
PKT_PATH_UPDATED = 0x81


def cli_answer(text):
    """What the node's CLI prints for a command. The power-saving spelling differs between
    builds: this one only knows "wifi.powersave" and answers "??:" to the older name."""
    t = text.strip()
    if t == "get wifi.status":
        return [b"> connected"]            # the real 1.18.0 node answers bare values
    if t == "get wifi.ssid":
        return [b"> MockNet"]
    if t == "get wifi.powersaving":
        return [b"??: wifi.powersaving"]
    if t == "get wifi.powersave":
        return [b"powersave: max"]
    if t.startswith("set wifi.ssid "):
        return [b"wifi.ssid is now " + t[14:].encode("ascii", "replace") +
                b" (set wifi.pwd too, then reboot)"]
    if t.startswith("set wifi.pwd "):
        return [b"wifi.pwd is now set"]
    if t.startswith("set wifi.powersave "):
        return [b"wifi.powersave is now " + t[20:].encode("ascii", "replace")]
    if t.startswith("set wifi.powersaving "):
        return [b"??: wifi.powersaving"]
    return [b"ok"]
PKT_TUNING_PARAMS = 0x17
PKT_CONTACT_DELETED = 0x8F
PKT_CONTACTS_FULL = 0x90
DOOMED_KEY = bytes([0x44]) * 32
LATE_CHAN_SENT = [False]
MOCK_KEY = bytes([0x22]) * 32
ECHO_TEST = False
ECHO_PUSHED = [False]
# a valid MeshCore expanded identity (clamped Ed25519 scalar + nonce prefix) and its
# public key; used by --echo-test so the hub can accept the export and decrypt the echo
ECHO_MAIN_PRV = bytes.fromhex(
    "48e55717df9d36014ab4ebec4e364a7c5cd368afe33ded23c9ee4dab99dd926f"
    "581a1b9131ecde9e18225f5cc81a1f68d5e74185819949dbfdcc2e636c94a726")
ECHO_MAIN_PUB = bytes.fromhex(
    "cedc9a439ea6a4f4d23857256ce8ca5f991f4fa7c485e4331181d2039ccc76b3")
ECHO_PEER_PUB = bytes([0x22]) * 32
PKT_CURR_TIME = 0x09
HUB_ERROR_SCRIPT = False
HUB_ERROR_DONE = [False]


def hub_error_script(conn):
    """Send two hub refusals: a background channel lookup and a real chat message.
    The client must keep the first one out of the chat log and show the second."""
    time.sleep(3.0)                       # let the client finish its startup channel view
    try:
        conn.sendall(frame(bytes([0xA4, 0x00, 0x00, 0x1F])))
        print("hub error: background cmd 0x1f sent", flush=True)
        time.sleep(1.5)
        conn.sendall(frame(bytes([0xA4, 0x00, 0x00, 0x03])))
        print("hub error: message cmd 0x03 sent", flush=True)
    except OSError:
        pass
CMD_SEND_STATUS_REQ = 0x1B
CMD_SEND_TRACE_PATH = 0x24
PKT_TRACE_DATA = 0x89
PKT_BATT_AND_STORAGE = 0x0C
PKT_STATS = 0x18
PKT_STATUS_RESPONSE = 0x87

ROOM_KEY = bytes.fromhex("a1b2c3d4e5f6") + bytes(26)     # prefix a1b2c3d4e5f6
ROOM_PREFIX = ROOM_KEY[:6]
REPEATER_KEY = bytes([0x11]) * 32                        # the Mock repeater contact
REPEATER_PREFIX = REPEATER_KEY[:6]

# the repeater's CLI as measured on v1.18.0: get/set answer these six by name, anything
# else is echoed as "> mock: <command>"
SETTINGS = {
    "radio": b"869.6179809,62.5,8,5",
    "tx": b"22",
    "af": b"1.0",
    "radio.rxgain": b"on",
    "rxdelay": b"0.0",
    "txdelay": b"0.5",
    "direct.txdelay": b"0.1999999",
    "dutycycle": b"50.0%",
    "int.thresh": b"0",
    "cad": b"off",
    "agc.reset.interval": b"0",
    "loop.detect": b"off",
    "multi.acks": b"0",
    "advert.interval": b"0",
    "flood.advert.interval": b"47",
    "flood.max": b"64",
    "flood.max.advert": b"8",
    "flood.max.unscoped": b"64",
    "allow.read.only": b"on",
    "path.hash.mode": b"0",
    "lat": b"0.0",
    "lon": b"0.0",
    "owner.info": b"mock-owner",
    "repeat": b"off",
}


def air_cli_answer(cmd):
    text = cmd.strip()
    if text.startswith(b"get "):
        name = text[4:].decode("utf-8", "replace")
        if name in SETTINGS:
            return b"> " + SETTINGS[name]
    if text.startswith(b"set "):
        parts = text[4:].split(b" ", 1)
        name = parts[0].decode("utf-8", "replace")
        if name in SETTINGS and len(parts) > 1:
            SETTINGS[name] = parts[1]
            if name == "radio":
                return b"OK - reboot to apply"
            if name == "repeat":
                return b"OK - repeat is now " + (b"ON" if SETTINGS[name] == b"on" else b"OFF")
            return b"OK"
    return b"> mock: " + cmd
NO_END = False
HOPS = 0
DUP = False
REPLAY_CHAN = False            # --replay-chan: the same channel line on every connect
CHAN_SPAM = "--chan-spam" in sys.argv   # the same record many times: a restore/race repro
CHAN_TEXT = ""                 # --chan-text: one exact channel line
CHAN_TS = 0                    # --chan-ts: its record timestamp
CHAN_DELAY = 0.0               # --chan-delay: seconds before that frame
CHAN_TEXT_AFTER = 0            # --chan-text-after: send it after N channel queries answered
CHAN_QUERIED = [0]
QUIET_CHAN = False             # --quiet-chan: skip the default channel traffic block
TRACE_LIVE = 0                 # --trace-live: 0x88 echoes before the final 0x89
TRACE_PARTIAL_N = 0            # --trace-partial N: 2nd+ trace echoes only N stages, no final
TRACE_COUNT = [0]
PIC_CHAN = False               # --pic-chan: one channel line with a meshpic URL
PIC_CHAN_LATE = False          # --pic-chan-late: the same line six seconds later
QUEUE = []                                               # messages "queued while offline"
QUEUE_PREFIX = bytes([0x22]) * 6                         # the Mock node contact
GUEST_PASSWORD = b"hello"
HISTORY = [
    b"Mock room: first stored post",
    b"Mock room: second stored post",
    b"Mock room: third stored post",
]


def frame(payload):
    return b"\x3e" + struct.pack("<H", len(payload)) + payload


SELF_NAME = b"Mock node"
NODE_KEY = b""          # 32-byte public key in SELF_INFO[4:36]; empty = zeros (unknown)


def self_info(name=None):
    if name is None:
        name = SELF_NAME
    p = bytearray(58 + len(name))
    p[0] = PKT_SELF_INFO
    if NODE_KEY:
        p[4:36] = NODE_KEY
    p[2] = 20                                          # tx power, dBm
    p[3] = 22                                          # max board TX power, dBm
    p[36:40] = struct.pack("<i", 557558000)            # adv lat *1e-7
    p[40:44] = struct.pack("<i", 376170000)            # adv lon *1e-7
    p[44] = 1                                          # multi-acks
    p[45] = 0                                          # share location in adverts
    p[46] = 1 | (1 << 2) | (1 << 4)                    # telemetry base/loc/env: all flags
    p[47] = 1                                          # manual add contacts (push adverts)
    p[48:52] = struct.pack("<I", 868731)               # frequency, kHz
    p[52:56] = struct.pack("<I", 62500)                # bandwidth, Hz
    p[56] = 7                                          # SF
    p[57] = 7                                          # CR
    p[58:58 + len(name)] = name
    return bytes(p)


def device_info():
    if FW_CODE < 3:
        # firmware before the v3 layout answered with the code byte only; the client
        # treats it as "old firmware" and keeps going with defaults
        return bytes([PKT_DEVICE_INFO, FW_CODE])
    p = bytearray(82)
    p[0] = PKT_DEVICE_INFO
    p[1] = FW_CODE                                     # firmware protocol code
    p[2] = max(0, MAX_CONTACTS // 2)
    p[3] = max(0, MAX_CHANNELS)                        # channel slots
    b = FW_BUILD.encode("ascii", "replace")[:12]
    p[8:8 + len(b)] = b                                # build date, 12 bytes with NUL
    m = FW_MODEL.encode("ascii", "replace")[:39]
    p[20:20 + len(m)] = m
    v = FW_VERSION.encode("ascii", "replace")[:19]
    p[60:60 + len(v)] = v
    p[80] = 1 if REPEAT_EN else 0                      # client repeat flag (fw v9+)
    p[81] = HASH_MODE - 1                              # path hash mode wire byte: 0..2 = 1..3 bytes
    return bytes(p)


def contact(pub, ntype, name, ts):
    rec = bytearray(147)
    rec[0] = PKT_CONTACT
    rec[1:33] = pub
    rec[33] = ntype
    rec[100:100 + len(name)] = name
    rec[132:136] = struct.pack("<I", ts)               # last advert
    # adv position, deg * 1e6 (the map reads offsets 136 and 140): spread the mock nodes
    # around Moscow so the map has something to draw and the harness can check it
    rec[136:140] = struct.pack("<i", 55755800 + pub[0] * 20000)
    rec[140:144] = struct.pack("<i", 37617300 + pub[1] * 20000)
    return bytes(rec)


def contact_with_path(pub, ntype, name, ts, path_len, path=b""):
    rec = bytearray(contact(pub, ntype, name, ts))
    rec[35] = path_len
    rec[36:36 + len(path)] = path
    return bytes(rec)


def mock_node_record(ts, pkt=PKT_CONTACT):
    if MOCK_PATH_LEN is None:
        rec = bytearray(contact(MOCK_KEY, 1, b"Mock node", ts))
    else:
        rec = bytearray(contact_with_path(MOCK_KEY, 1, b"Mock node", ts,
                                          MOCK_PATH_LEN, MOCK_PATH))
    rec[0] = pkt
    return bytes(rec)


CHANNELS = {0: b"mock"}                     # slot -> name
SECRETS = {0: bytes(16)}                    # slot -> 16-byte key


def channel_info(index):
    name = CHANNELS.get(index, b"")
    p = bytearray(1 + 1 + 32 + 16)
    p[0] = PKT_CHANNEL_INFO
    p[1] = index
    p[2:2 + len(name)] = name
    p[34:50] = SECRETS.get(index, bytes(16))
    return bytes(p)


def chan_v3(chan, text, ts=None, path_len=0xFF):
    """[0x11][snr][2 reserved][chan][path_len][txt_type][ts 4][text]"""
    return (bytes([0x11, 0x08, 0, 0, chan, path_len, 0]) +
            struct.pack("<I", int(time.time()) if ts is None else ts) + text)


def reaction_hash(text, ts):
    """SHA-256(text + LE u32 ts), first five bytes as eight Crockford base32 chars -
    exactly reaction_hash() in noconnect.c."""
    d = hashlib.sha256(text + struct.pack("<I", ts)).digest()
    v = int.from_bytes(d[:5], "big")
    a = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
    return "".join(a[(v >> (5 * i)) & 31] for i in range(7, -1, -1)).encode()


def room_post(text):
    # PKT_CONTACT_MSG_V3: [0x10][3 reserved][prefix 6][1 reserved][txt_type][timestamp 4][text]
    return (bytes([PKT_CONTACT_MSG_V3]) + b"\x00\x00\x00" + ROOM_PREFIX +
            b"\x00" + bytes([0]) + struct.pack("<I", int(time.time())) + text)


def msg_v3(prefix, text, txt_type=0, sig=None):
    path_len = 0xFF if HOPS <= 0 else HOPS        # 0xFF = delivered directly
    body = (bytes([PKT_CONTACT_MSG_V3]) + b"\x00\x00\x00" + prefix +
            bytes([path_len]) + bytes([txt_type]) + struct.pack("<I", int(time.time())))
    if txt_type == 2:                              # sender's 4-byte key prefix, then text
        body += sig if sig is not None else prefix[:4]
    return body + text


def raw_dm_ack_packet(pkt):
    """If pkt is a raw TXT_MSG addressed by the main mock identity to Mock node
    (0x22*32), decrypt it and return the raw 0x88 ACK packet the peer would send."""
    import hashlib, hmac
    from cryptography.hazmat.primitives.asymmetric import x25519
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    if len(pkt) < 1:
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
    width = ((pkt[off] >> 6) & 0x03) + 1
    hops = pkt[off] & 0x3F
    off += 1 + hops * width
    if len(pkt) < off + 2 + 2 + 16:
        return None
    dest_h, src_h = pkt[off], pkt[off + 1]
    sealed = pkt[off + 2:]
    if dest_h != ECHO_PEER_PUB[0] or src_h != ECHO_MAIN_PUB[0]:
        return None
    p = (1 << 255) - 19
    y = int.from_bytes(ECHO_PEER_PUB, "little") & ((1 << 255) - 1)
    u = ((1 + y) * pow((1 - y) % p, p - 2, p) % p).to_bytes(32, "little")
    sec = x25519.X25519PrivateKey.from_private_bytes(ECHO_MAIN_PRV[:32]).exchange(
        x25519.X25519PublicKey.from_public_bytes(u))
    if hmac.new(sec, sealed[2:], hashlib.sha256).digest()[:2] != sealed[:2]:
        return None
    dec = Cipher(algorithms.AES(sec[:16]), modes.ECB()).decryptor()
    plain = dec.update(sealed[2:]) + dec.finalize()
    if len(plain) < 6:
        return None
    textlen = 0
    while 5 + textlen < len(plain) and plain[5 + textlen] != 0:
        textlen += 1
    if textlen <= 0:
        return None
    ack = hashlib.sha256(plain[:5 + textlen] + ECHO_MAIN_PUB).digest()[:4]
    ext_idx = 6 + textlen
    ext = plain[ext_idx] if ext_idx < len(plain) else 0
    ack6 = ack + bytes([ext, 0x42])
    return bytes([(3 << 2) | 0x02, 0x00]) + ack6


def echo_push(conn, text=b"echo hello"):
    """Push an early raw 0x88 direct echo addressed to ECHO_MAIN_PUB, then the ordinary
    0x10 delivery of the same message (same timestamp): the hub should decrypt the echo
    and the client should ignore the later duplicate."""
    import hashlib, hmac
    from cryptography.hazmat.primitives.asymmetric import x25519
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    time.sleep(2.0)
    ts = int(time.time())
    p = (1 << 255) - 19
    y = int.from_bytes(ECHO_PEER_PUB, "little") & ((1 << 255) - 1)
    u = ((1 + y) * pow((1 - y) % p, p - 2, p) % p).to_bytes(32, "little")
    sec = x25519.X25519PrivateKey.from_private_bytes(ECHO_MAIN_PRV[:32]).exchange(
        x25519.X25519PublicKey.from_public_bytes(u))
    plain = struct.pack("<I", ts) + bytes([0]) + text + b"\x00"
    plain += bytes((-len(plain)) % 16)
    enc = Cipher(algorithms.AES(sec[:16]), modes.ECB()).encryptor()
    ct = enc.update(plain) + enc.finalize()
    mac = hmac.new(sec, ct, hashlib.sha256).digest()[:2]
    sealed = mac + ct
    if ECHO_LOG:
        try:
            with open(ECHO_LOG, "w", encoding="utf-8") as ef:
                ef.write(json.dumps({"ts": ts, "text_hex": text.hex(),
                                     "plain": plain.hex(), "peer_pub": ECHO_PEER_PUB.hex()}) + "\n")
        except OSError:
            pass
    payload = bytes([ECHO_MAIN_PUB[0], ECHO_PEER_PUB[0]]) + sealed
    rawhdr = bytes([(2 << 2) | 0x02, 0x01, 0x77])      # TXT_MSG, direct, 1 hop ahead, width 1
    # negative echoes first: the hub must ignore all three and recover only the valid one
    hdr0 = bytes([(2 << 2) | 0x02, 0x00])              # zero hops: already delivered by radio
    wrongdest = bytes([ECHO_MAIN_PUB[0] ^ 0x01]) + payload[1:]
    badmac = bytes([sealed[0] ^ 0x01]) + sealed[1:]
    badpayload = bytes([ECHO_MAIN_PUB[0], ECHO_PEER_PUB[0]]) + badmac
    try:
        conn.sendall(frame(bytes([0x88, 20, 0xA8]) + hdr0 + payload))
        conn.sendall(frame(bytes([0x88, 22, 0xA2]) + rawhdr + wrongdest))
        conn.sendall(frame(bytes([0x88, 24, 0xA3]) + rawhdr + badpayload))
        conn.sendall(frame(bytes([0x88, 28, 0xA1]) + rawhdr + payload))
        print("echo: pushed 3 invalid raw 0x88 echoes + 1 valid (%d bytes)"
              % (len(rawhdr) + len(payload)), flush=True)
        time.sleep(2.0)
        body = (bytes([PKT_CONTACT_MSG_V3]) + bytes([28, 0, 0]) + ECHO_PEER_PUB[:6] +
                bytes([0xFF, 0x00]) + struct.pack("<I", ts) + text)
        conn.sendall(frame(body))
        print("echo: pushed ordinary 0x10 delivery of the same message", flush=True)
    except OSError:
        pass


def serve(conn, addr):
    print("client connected from %s:%d" % addr, flush=True)
    CHAN_QUERIED[0] = 0
    dm_count = 0
    pushed_dms = False
    ECHO_PUSHED[0] = False
    buf = b""
    while True:
        try:
            chunk = conn.recv(4096)
        except OSError:
            break
        if not chunk:
            break
        buf += chunk
        while len(buf) >= 3:
            if buf[0] != 0x3C:
                buf = buf[1:]
                continue
            ln = buf[1] | (buf[2] << 8)
            if len(buf) < 3 + ln:
                break
            payload = buf[3:3 + ln]
            buf = buf[3 + ln:]
            if not payload:
                continue
            cmd = payload[0]
            if NO_SELF_INFO:
                # a port that accepts TCP but does not speak the companion protocol at all
                if cmd == CMD_APP_START:
                    print("app start: %s (self info suppressed: silent link)" % payload.hex(),
                          flush=True)
                continue
            if cmd in UNSUPPORTED:
                print("unsupported: cmd 0x%02x (%d bytes) -> ERR 0x01 0x01"
                      % (cmd, len(payload)), flush=True)
                conn.sendall(frame(bytes([0x01, 0x01])))
                continue
            if cmd in DISABLED:
                print("disabled: cmd 0x%02x (%d bytes) -> 0x0F"
                      % (cmd, len(payload)), flush=True)
                conn.sendall(frame(bytes([0x0F])))
                continue
            if cmd == CMD_APP_START:
                print("app start: %s" % payload.hex(), flush=True)
                if not NO_SELF_INFO:
                    conn.sendall(frame(self_info()))
                else:
                    print("self info suppressed (--no-self-info)", flush=True)
                if HUB_ERROR_SCRIPT and not HUB_ERROR_DONE[0]:
                    HUB_ERROR_DONE[0] = True
                    threading.Thread(target=hub_error_script, args=(conn,), daemon=True).start()
            elif cmd == CMD_GET_CONTACTS:
                now = int(time.time())
                # a 5-byte request carries "since": answer with only what changed
                incremental = len(payload) >= 5
                conn.sendall(frame(bytes([PKT_CONTACT_START]) +
                                   struct.pack("<I", 1 if incremental else 3)))
                if not incremental:
                    conn.sendall(frame(contact(bytes([0x11]) * 32, 2, b"Mock repeater", now)))
                    conn.sendall(frame(mock_node_record(now)))
                conn.sendall(frame(contact(ROOM_KEY, 3, b"Mock room", now)))
                if REMEMBER_ADDS:
                    for ep, et, en in EXTRA_CONTACTS:
                        conn.sendall(frame(contact(ep, et, en, now)))
                if NO_END:
                    print("contacts: sent WITHOUT end (--no-end)", flush=True)
                else:
                    conn.sendall(frame(bytes([PKT_CONTACT_END]) + struct.pack("<I", now)))
                    print("contacts: %s sent (end lastmod=%d)"
                          % ("1 changed" if incremental else "3", now), flush=True)
                if ECHO_TEST and not incremental and not ECHO_PUSHED[0]:
                    ECHO_PUSHED[0] = True
                    threading.Thread(target=echo_push, args=(conn,), daemon=True).start()
                if GARBAGE_FRAMES and not incremental:
                    # malformed records a fork with another layout could send: one contact
                    # with a bad type, one channel with control bytes in its name, one
                    # channel with an index past the client's slot limit
                    bad = bytearray(132)
                    bad[0] = PKT_CONTACT
                    bad[1:33] = bytes([0x55]) * 32
                    bad[33] = 0xEE
                    bad[100:107] = b"BadType"
                    conn.sendall(frame(bytes(bad)))
                    for idx in (60, 61):
                        badidx = bytearray(50)
                        badidx[0] = 0x12
                        badidx[1] = idx
                        badidx[2:9] = b"TooFar!"
                        conn.sendall(frame(bytes(badidx)))
                    print("garbage: 1 malformed contact + 2 out-of-range channel frames sent",
                          flush=True)
                if PUSH_DMS and not pushed_dms and not incremental:
                    pushed_dms = True

                    def push_them(c=conn, items=list(PUSH_DMS), delay=PUSH_DM_DELAY):
                        if delay > 0:
                            time.sleep(delay)
                        for pfx, txt in items:
                            try:
                                c.sendall(frame(msg_v3(pfx, txt.encode("utf-8"))))
                                print("dm push from %s: %r" % (pfx.hex(), txt), flush=True)
                            except OSError:
                                return

                    if PUSH_DM_DELAY > 0:
                        threading.Thread(target=push_them, daemon=True).start()
                    else:
                        push_them()
                # a repeated advert for a known key: the client must update it, not add a copy
                if not NO_END and not incremental:
                    conn.sendall(frame(mock_node_record(now, 0x8A)))
                    print("advert: repeated for Mock node (must update, not duplicate)", flush=True)
                    # txt_type 2: the payload starts with the sender's 4-byte key prefix
                    # txt_type 2 from a ROOM is a post: the inner 4-byte prefix is the AUTHOR.
                    # One carries the room's own key, one an unknown key (must show as hex).
                    conn.sendall(frame(msg_v3(ROOM_PREFIX, b"signed ok", 2, ROOM_PREFIX[:4])))
                    conn.sendall(frame(msg_v3(ROOM_PREFIX, b"signed bad", 2, b"\xde\xad\xbe\xef")))
                    print("signed: one good and one broken sender prefix sent", flush=True)
                    if not QUIET_CHAN:
                        # channel traffic: one line names our node, one does not (highlight test)
                        # firmware format: the sender is part of the text ("name: text")
                        conn.sendall(frame(chan_v3(0, b"Peter: Mock node, are you there?")))
                        # a quote of our line: the header names us, the comment follows the ellipsis
                        conn.sendall(frame(chan_v3(0, b"Peter: @[Mock node] >Mock node, are you there?... yes, loud and clear", None, 2)))
                        quiet = b"Peter: just a quiet line"
                        qts = int(time.time())
                        conn.sendall(frame(chan_v3(0, quiet, qts)))
                        conn.sendall(frame(chan_v3(0, b"Peter: regex is not a mention")))
                        # the packed path length: the header must say how far it travelled
                        conn.sendall(frame(chan_v3(0, b"Peter: from three hops", None, 3)))
                        conn.sendall(frame(chan_v3(0, b"Peter: one hop away", None, 1)))
                        # a newline inside a text must not split our log/history lines
                        conn.sendall(frame(chan_v3(0, b"Peter: two\nlines")))
                        print("chan: sent a mention, a quiet line and a word-boundary trap", flush=True)
                        if PIC_CHAN:
                            conn.sendall(frame(chan_v3(0, b"Peter: look https://meshpic.org/testpic")))
                            print("chan: picture line sent", flush=True)
                        if PIC_CHAN_LATE:
                            time.sleep(6)
                            conn.sendall(frame(chan_v3(0, b"Peter: late https://meshpic.org/testpic")))
                            print("chan: late picture line sent", flush=True)
                        if REPLAY_CHAN:
                            # the node's stored queue replayed after a connect: same text, same
                            # record timestamp, so the client must recognise it and not store it twice
                            conn.sendall(frame(chan_v3(0, b"Peter: replay probe", 1797000000)))
                            print("chan: replay probe sent (fixed ts 1797000000)", flush=True)
                        if CHAN_TEXT and CHAN_TEXT_AFTER == 0:
                            if CHAN_DELAY > 0:
                                time.sleep(CHAN_DELAY)
                            conn.sendall(frame(chan_v3(0, CHAN_TEXT.encode("utf-8"),
                                                       CHAN_TS or None)))
                            print("chan: exact line sent (ts %d)" % CHAN_TS, flush=True)
                        if CHAN_SPAM:
                            for _sp in range(15):
                                conn.sendall(frame(chan_v3(0, b"Peter: replay probe", 1797000000)))
                                time.sleep(0.06)
                            print("chan: replay probe spam sent (15)", flush=True)
                        # a reaction to the quiet line: "@[Peter]<emoji>\n<hash>", the hash over
                        # the raw text and the sender timestamp (reaction_hash in the client)
                        rxn = b"@[Peter]\xf0\x9f\x91\x8d\n" + reaction_hash(quiet, qts)
                        conn.sendall(frame(chan_v3(0, rxn, qts + 5)))
                        print("chan: a reaction to the quiet line", flush=True)
                        # a long line (>199 bytes) twice with one timestamp: dedup has to match
                        # on the truncated copy instead of the whole string
                        lng = b"Peter: " + b"long line " * 25
                        lts = int(time.time()) + 20
                        conn.sendall(frame(chan_v3(0, lng, lts)))
                        conn.sendall(frame(chan_v3(0, lng, lts)))
                        print("chan: a 235-byte line sent twice (dedup by prefix)", flush=True)
                        # a channel byte outside the client's 40 slots must be dropped, not
                        # used as an index into g_chans[]
                        conn.sendall(frame(chan_v3(200, b"Peter: channel byte out of range")))
                        print("chan: an out-of-range channel byte sent", flush=True)
                    # 0x8A for an unknown key, then a route update, a full table and a
                    # radio-side delete of that new contact
                    doomed = bytearray(contact(DOOMED_KEY, 1, b"Doomed node", now))
                    doomed[0] = 0x8A
                    conn.sendall(frame(bytes(doomed)))
                    time.sleep(0.2)
                    conn.sendall(frame(bytes([PKT_PATH_UPDATED]) + MOCK_KEY))
                    print("push: 0x81 route to Mock node updated", flush=True)
                    time.sleep(0.3)
                    conn.sendall(frame(bytes([PKT_CONTACTS_FULL])))
                    print("push: 0x90 contacts full", flush=True)
                    time.sleep(0.2)
                    conn.sendall(frame(bytes([PKT_CONTACT_DELETED]) + DOOMED_KEY))
                    print("push: 0x8F Doomed node deleted on the radio", flush=True)
                    # 0x88 PUSH_CODE_LOG_RX_DATA: snr 7.50 dB, rssi -95, then a raw OTA
                    # packet - flood route (1), payload type GRPTXT (5), two 1-byte hops
                    raw = bytes([0x15, 0x02, 0xA1, 0xB2]) + b"grp"
                    conn.sendall(frame(bytes([0x88, 30, 0xA1]) + raw))
                    print("push: 0x88 rx log (grptxt, flood, 2 hops, snr 7.50)", flush=True)
                    # an advert heard with ZERO hops: a direct neighbour. The payload starts
                    # with the sender's 32-byte key, which is how the client names it.
                    adv = bytes([0x11, 0x00]) + MOCK_KEY + struct.pack("<I", now) + bytes(8)
                    conn.sendall(frame(bytes([0x88, 24, 0xB0]) + adv))
                    print("push: 0x88 advert, 0 hops (direct neighbour)", flush=True)
                    # a relayed advert: author = the room, path = Mock node > Mock repeater
                    # (1-byte hashes, so the client can resolve both hops to names)
                    adv2 = (bytes([0x11, 0x02, 0x22, 0x11]) + ROOM_KEY +
                            struct.pack("<I", now) + bytes(8))
                    conn.sendall(frame(bytes([0x88, 20, 0xA8]) + adv2))
                    print("push: 0x88 advert, 2 hops (route resolves to names)", flush=True)
                    if RX_EXTRA > 0:
                        snr4 = int(round(RX_EXTRA_SNR * 4.0)) & 0xFF
                        extra = bytes([0x88, snr4, 0x9C, 0xA1, 0x15, 0x02, 0xA1, 0xB2]) + b"grp"
                        for _rx in range(RX_EXTRA):
                            conn.sendall(frame(extra))
                        print("push: %d extra 0x88 rx log frames (snr %.2f dB)"
                              % (RX_EXTRA, RX_EXTRA_SNR), flush=True)
                    # a push type the client does not handle: it must say so, not vanish
                    conn.sendall(frame(bytes([0x84, 0x01, 0x02, 0x03])))
                    print("push: 0x84 unknown type (4 bytes)", flush=True)
                    # a truncated contact record: the client must reject it, not read the
                    # remainder of its frame buffer
                    conn.sendall(frame(bytes([PKT_CONTACT]) + bytes([0x55]) * 10))
                    # a truncated channel record: 22 bytes instead of 50
                    conn.sendall(frame(bytes([PKT_CHANNEL_INFO, 3]) + bytes([0x21]) * 20))
                    print("push: short channel record (22 bytes)", flush=True)
                    print("push: short contact record (11 bytes)", flush=True)
                if QUEUE and not incremental:
                    conn.sendall(frame(bytes([PKT_MESSAGES_WAITING])))
                    print("queue: %d message(s) waiting, sent PUSH_CODE_MSG_WAITING" % len(QUEUE),
                          flush=True)
            elif cmd == CMD_DEVICE_QUERY:
                if NO_DEVICE_INFO:
                    print("device info suppressed (--no-device-info)", flush=True)
                else:
                    conn.sendall(frame(device_info()))
                    print("device info sent", flush=True)
            elif cmd == 0x03:
                # CMD_SEND_CHANNEL_TXT: [0x03][0][slot][ts4][text]
                slot = payload[2] if len(payload) > 2 else -1
                print("chan send: slot=%d text=%r" % (slot, payload[7:]), flush=True)
                tag = 0x5A5A8000 + (slot & 0xFF)
                conn.sendall(frame(bytes([PKT_MSG_SENT, 0]) +
                                   struct.pack("<I", tag) + struct.pack("<I", 0)))
            elif cmd == CMD_GET_CHANNEL:
                conn.sendall(frame(channel_info(payload[1] if len(payload) > 1 else 0)))
                CHAN_QUERIED[0] += 1
                if CHAN_TEXT and CHAN_TEXT_AFTER > 0 and CHAN_QUERIED[0] == CHAN_TEXT_AFTER:
                    conn.sendall(frame(chan_v3(0, CHAN_TEXT.encode("utf-8"), CHAN_TS or None)))
                    print("chan: exact line sent after %d channel queries (ts %d)"
                          % (CHAN_TEXT_AFTER, CHAN_TS), flush=True)
            elif cmd == CMD_SEND_TXT_MSG:
                # a real node answers with MSG_SENT (the tag it will use) and then ACK;
                # --no-ack keeps it silent so the client's give-up path can be tested
                dm_count += 1
                sd = (DM_SENT_DELAY[dm_count - 1]
                      if dm_count <= len(DM_SENT_DELAY) else 0.0)
                ad = (DM_ACK_DELAY[dm_count - 1]
                      if dm_count <= len(DM_ACK_DELAY) else 0.0)
                if sd > 0:
                    time.sleep(sd)
                if NO_ACK:
                    print("dm: received, ack suppressed (--no-ack)", flush=True)
                    continue
                DM_TAG[0] += 1
                tag = 0x5A5A0000 + DM_TAG[0]
                conn.sendall(frame(bytes([PKT_MSG_SENT, 0]) +
                                   struct.pack("<I", tag) + struct.pack("<I", 15000)))
                if SENT_NO_ACK:
                    print("dm: sent tag=%08x, ack suppressed (--sent-no-ack)" % tag, flush=True)
                    continue

                def ack_now(c=conn, t=tag):
                    c.sendall(frame(bytes([0x82]) + struct.pack("<I", t) +
                                    struct.pack("<I", 35)))
                    print("dm: acked tag=%08x" % t, flush=True)

                if ad > 0:
                    def ack_later(c=conn, t=tag, d=ad):
                        time.sleep(d)
                        try:
                            ack_now(c, t)
                        except OSError:
                            pass
                    threading.Thread(target=ack_later, daemon=True).start()
                    print("dm: sent tag=%08x, ack in %.2fs" % (tag, ad), flush=True)
                else:
                    time.sleep(0.15)
                    ack_now(conn, tag)
                target = payload[7:13]
                if payload[1] == 3 and target in (ROOM_PREFIX, REPEATER_PREFIX):
                    # txt_type 3 = a CLI command for a room or a repeater: answer like the
                    # firmware does, with a normal text message (the client routes it to the
                    # air-CLI window)
                    reply = air_cli_answer(payload[13:])
                    conn.sendall(frame(msg_v3(target, reply, txt_type=1)))
                    print("cli over air: answered %r for %s" % (payload[13:], target.hex()),
                          flush=True)
            elif cmd == CMD_SEND_RAW_PACKET:
                prio = payload[1] if len(payload) > 1 else -1
                pkt = bytes(payload[2:])
                print("raw: priority=%d packet=%s (%d bytes)"
                      % (prio, pkt.hex(), len(pkt)), flush=True)
                if RAW_LOG:
                    try:
                        with open(RAW_LOG, "a", encoding="utf-8") as rf:
                            rf.write(json.dumps({"priority": prio, "packet": pkt.hex()}) + "\n")
                    except OSError:
                        pass
                ackpkt = raw_dm_ack_packet(pkt) if RAW_DM_ACK else None
                reply_ok = False
                if RAW_SILENT:
                    print("raw: reply suppressed (--raw-silent)", flush=True)
                elif RAW_ERR_CODE >= 0:
                    conn.sendall(frame(bytes([0x01, RAW_ERR_CODE])))
                    print("raw: ERR 0x01 0x%02x" % (RAW_ERR_CODE & 0xFF), flush=True)
                else:
                    conn.sendall(frame(bytes([0x00])))
                    reply_ok = True
                if reply_ok and ackpkt:
                    conn.sendall(frame(bytes([0x88, 40, 0xA6]) + ackpkt))
                    print("raw: pushed 0x88 ACK for raw TXT_MSG (%d bytes)" % len(ackpkt),
                          flush=True)
            elif cmd == CMD_SEND_TELEMETRY_REQ:
                # [0x27][0][0][0][pubkey 32] -> [0x8B][0][prefix 6][CayenneLPP]
                prefix = payload[4:10] if len(payload) >= 10 else MOCK_KEY[:6]
                lpp = (bytes([1, 0x67, 0x00, 0xD7]) +      # temperature 21.5 C
                       bytes([2, 0x68, 90]) +               # humidity 45.0 %
                       bytes([3, 0x74, 0x01, 0x92]))        # voltage 4.02 V
                conn.sendall(frame(bytes([0x8B, 0]) + prefix + lpp))
                print("telemetry: answered prefix=%s (21.5 C, 45.0 %%, 4.02 V)"
                      % prefix.hex(), flush=True)
            elif cmd == CMD_GET_DEVICE_TIME:
                conn.sendall(frame(bytes([PKT_CURR_TIME]) +
                                   struct.pack("<I", (int(time.time()) + 300) & 0xFFFFFFFF)))
                print("clock: sent node time = pc+300 s (client should correct it)", flush=True)
            elif cmd == CMD_SET_OTHER_PARAMS:
                t = payload[2] if len(payload) > 2 else 0
                print("policies: client set manual=%d telem=%d/%d/%d (packed 0x%02x) loc=%d acks=%d"
                      % (payload[1], t & 3, (t >> 2) & 3, (t >> 4) & 3, t,
                         payload[3], payload[4]), flush=True)
            elif cmd == CMD_SEND_SELF_ADVERT:
                print("advert: client asked for an advert (flood=%d)" % (payload[1] if len(payload) > 1 else 0),
                      flush=True)
            elif cmd == CMD_SET_DEVICE_TIME:
                node_ts = struct.unpack("<I", payload[1:5])[0] if len(payload) >= 5 else 0
                print("clock: client set node time to %d" % node_ts, flush=True)
            elif cmd == CMD_SET_FLOOD_SCOPE:
                print("scope set (%d bytes)" % len(payload), flush=True)
            elif cmd == CMD_SYNC_NEXT_MESSAGE:
                if QUEUE:
                    text = QUEUE.pop(0)
                    conn.sendall(frame(msg_v3(QUEUE_PREFIX, text)))
                    print("sync: sent %r (%d left)" % (text, len(QUEUE)), flush=True)
                    if DUP and len(QUEUE) == 2:
                        conn.sendall(frame(msg_v3(QUEUE_PREFIX, text)))
                        print("sync: re-sent the same message (duplicate)", flush=True)
                else:
                    conn.sendall(frame(bytes([PKT_NO_MORE_MSGS])))
                    print("sync: empty -> NO_MORE_MSGS", flush=True)
            elif cmd == CMD_RUN_CLI_COMMAND:
                text = payload[1:].decode("ascii", "replace")
                print("cli: client asked %r" % text, flush=True)
                for line in cli_answer(text):
                    conn.sendall(frame(bytes([PKT_CLI_REPLY]) + line))
            elif cmd == CMD_REBOOT:
                if payload[1:7] == b"reboot":
                    print("reboot: accepted (payload 'reboot')", flush=True)
                else:
                    print("reboot: IGNORED (payload %r)" % payload[1:], flush=True)
            elif cmd == CMD_SET_PATH_HASH_MODE:
                global HASH_MODE
                if len(payload) > 2 and payload[1] == 0 and payload[2] < 3:
                    HASH_MODE = payload[2] + 1              # wire 0..2 -> bytes 1..3
                print("path: hash mode -> %d (wire %d)" % (
                    HASH_MODE if len(payload) > 2 else -1,
                    payload[2] if len(payload) > 2 else -1), flush=True)
            elif cmd == CMD_GET_TUNING_PARAMS:
                conn.sendall(frame(bytes([PKT_TUNING_PARAMS]) + struct.pack("<II", 1000, 9000)))
                print("tuning: rxdelay=1000 ms airtime=9.0x sent", flush=True)
            elif cmd == CMD_GET_CONTACT_BY_KEY:
                key = payload[1:33]
                if MOCK_PATH_LEN is not None:
                    rec = contact_with_path(key, 1, b"Mock node", int(time.time()),
                                            MOCK_PATH_LEN, MOCK_PATH)
                else:
                    # 2 hops with 2-byte hashes: 0x42 -> 2 hops, 4 bytes of path
                    rec = contact_with_path(key, 1, b"Mock node", int(time.time()),
                                            0x42, bytes([0xC1, 0xC2, 0xC3, 0xC4]))
                conn.sendall(frame(rec))
                print("contact: record for %s sent (path_len=0x%02x)"
                      % (key[:6].hex(), rec[35]), flush=True)
            elif cmd == CMD_SET_CHANNEL:
                idx = payload[1]
                if not LATE_CHAN_SENT[0]:
                    # once a channel is created, say something on channel 0: the client is
                    # looking at the new channel now, so this must count as unread there
                    LATE_CHAN_SENT[0] = True
                    time.sleep(0.3)
                    conn.sendall(frame(chan_v3(0, b"Peter: late line for channel zero")))
                    print("chan: late line sent to #0 (the client views another channel)",
                          flush=True)
                name = bytes(payload[2:34]).rstrip(b"\x00")
                secret = bytes(payload[34:50]) if len(payload) >= 50 else bytes(16)
                CHANNELS[idx] = name
                SECRETS[idx] = secret
                print("chan: set slot %d name=%r secret=%s"
                      % (idx, name, secret.hex()), flush=True)
                conn.sendall(frame(bytes([0x00])))
            elif cmd == CMD_SET_AUTOADD_CONFIG:
                global AUTOADD, AUTOADD_HOPS
                AUTOADD = payload[1]          # a real node keeps what it was told
                if len(payload) > 2:
                    AUTOADD_HOPS = payload[2]
                print("autoadd: client set mask=0x%02x hops=%d"
                      % (payload[1], payload[2] if len(payload) > 2 else -1), flush=True)
            elif cmd == CMD_GET_AUTOADD_CONFIG:
                conn.sendall(frame(bytes([PKT_AUTOADD_CONFIG, AUTOADD, AUTOADD_HOPS])))
                print("autoadd: mask=0x%02x hops=%d sent" % (AUTOADD, AUTOADD_HOPS), flush=True)
            elif cmd == CMD_LOGOUT:
                print("logout: client left key=%s" % payload[1:33][:6].hex(), flush=True)
            elif cmd == CMD_GET_ADVERT_PATH:
                # 2 hops with 2-byte hashes, heard 120 s ago
                body = (bytes([PKT_ADVERT_PATH]) + struct.pack("<I", int(time.time()) - 120) +
                        bytes([0x42]) + bytes([0xC1, 0xC2, 0xC3, 0xC4]))
                conn.sendall(frame(body))
                print("advpath: 2 hops / 4 hash bytes sent for %s" % payload[2:8].hex(), flush=True)
            elif cmd == CMD_SEND_PATH_DISCOVERY_REQ:
                conn.sendall(frame(bytes([PKT_MSG_SENT, 1]) + struct.pack("<I", 0x0D15C0DE) +
                                   struct.pack("<I", 12000)))
                time.sleep(0.4)
                body = (bytes([PKT_PATH_DISCOVERY, 0]) + payload[2:8] +
                        bytes([0x42]) + bytes([0xC1, 0xC2, 0xC3, 0xC4]) +
                        bytes([0x02]) + bytes([0xE1, 0xE2]))
                conn.sendall(frame(body))
                print("discovery: answered out 2 hops / 4 B, in 2 hops / 2 B", flush=True)
            elif cmd == CMD_EXPORT_CONTACT:
                conn.sendall(frame(bytes([PKT_EXPORT_CONTACT]) + EXPORT_BLOB))
                print("export: %d-byte blob sent (%s)"
                      % (len(EXPORT_BLOB), "self" if len(payload) < 33 else "contact"), flush=True)
            elif cmd == CMD_SET_DEVICE_PIN:
                pin = int.from_bytes(bytes(payload[1:5]), "little") if len(payload) >= 5 else -1
                print("pin: set to %d (%d bytes)" % (pin, len(payload)), flush=True)
                conn.sendall(frame(bytes([0x00])))
            elif cmd == CMD_GET_CUSTOM_VARS:
                body = bytes([PKT_CUSTOM_VARS]) + b"gps\x00:1\x00,qos\x00:2\x00"
                conn.sendall(frame(body))
                print("vars: %d bytes sent" % (len(body) - 1), flush=True)
            elif cmd == CMD_SET_CUSTOM_VAR:
                text = bytes(payload[1:]).rstrip(b"\x00")
                print("vars: set %r" % text, flush=True)
                conn.sendall(frame(bytes([0x00])))
            elif cmd == CMD_FACTORY_RESET:
                ok = bytes(payload[1:6]) == b"reset"
                print("reset: request %s" % ("accepted" if ok else "IGNORED %r" % payload[1:]), flush=True)
                conn.sendall(frame(bytes([0x00]) if ok else bytes([0x01, 0x06])))
            elif cmd == CMD_SEND_BINARY_REQ:
                req = payload[33] if len(payload) > 33 else -1
                print("bin: req %d for %s" % (req, payload[1:7].hex()), flush=True)
                conn.sendall(frame(bytes([0x06, 0, 0xCD, 0xAB, 0x34, 0x12]) +
                                   (12000).to_bytes(4, "little")))
                time.sleep(0.3)
                if req == 6:
                    total, results = 2, 2
                    body = bytes([PKT_BINARY_RESPONSE, 0]) + BIN_TAG.to_bytes(4, "little")
                    body += total.to_bytes(2, "little") + results.to_bytes(2, "little")
                    for pfx, heard, snr in ((b"\xaa\xbb\xcc\xdd\xee\x11", 120, -7),
                                            (b"\x11\x22\x33\x44\x55\x66", 900, 5)):
                        body += pfx + heard.to_bytes(4, "little") + bytes([snr & 0xFF])
                    conn.sendall(frame(body))
                    print("bin: %d neighbours sent" % results, flush=True)
                elif req == 5:
                    body = bytes([PKT_BINARY_RESPONSE, 0]) + BIN_TAG.to_bytes(4, "little")
                    body += b"\x01\x02\x03\x04\x05\x06" + bytes([3])
                    body += b"\x0a\x0b\x0c\x0d\x0e\x0f" + bytes([0])
                    conn.sendall(frame(body))
                    print("bin: 2 acl entries sent", flush=True)
            elif cmd == CMD_EXPORT_PRIVATE_KEY:
                conn.sendall(frame(bytes([PKT_PRIVATE_KEY]) + MOCK_PRV))
                print("key: exported %d bytes" % len(MOCK_PRV), flush=True)
            elif cmd == CMD_IMPORT_PRIVATE_KEY:
                key = bytes(payload[1:65])
                if len(key) == 64:
                    conn.sendall(frame(bytes([0x00])))
                    print("key: imported %d bytes, identity replaced" % len(key), flush=True)
                else:
                    conn.sendall(frame(bytes([0x01, 0x06])))
                    print("key: import refused, %d bytes (want 64)" % len(key), flush=True)
            elif cmd == CMD_ADD_UPDATE_CONTACT:
                # [0x09][pub 32][type][flags][path_len][path 64][name 32][last_advert 4]
                if len(payload) >= 136:
                    pub = bytes(payload[1:33])
                    ntype = payload[33]
                    flags = payload[34]
                    plen = payload[35]
                    name = bytes(payload[100:132]).split(b"\x00")[0]
                    print("contact add: name=%r type=%d flags=%d path_len=%d key=%s"
                          % (name, ntype, flags, plen, pub[:8].hex()), flush=True)
                    if REMEMBER_ADDS:
                        EXTRA_CONTACTS[:] = [x for x in EXTRA_CONTACTS if x[0] != pub]
                        EXTRA_CONTACTS.append((pub, ntype, name))
                    conn.sendall(frame(bytes([0x00])))
                else:
                    print("contact add: short frame %d bytes" % len(payload), flush=True)
                    conn.sendall(frame(bytes([0x01, 0x06])))
            elif cmd == CMD_IMPORT_CONTACT:
                print("import: blob of %d bytes received" % (len(payload) - 1), flush=True)
                conn.sendall(frame(bytes([0x00])))
            elif cmd == CMD_RESET_PATH:
                print("reset path: key=%s" % payload[1:33].hex(), flush=True)
            elif cmd == CMD_REMOVE_CONTACT:
                print("remove contact: key=%s" % payload[1:33].hex(), flush=True)
            elif cmd == CMD_SEND_TXT_MSG:
                print("send txt: attempt=%d prefix=%s text=%r"
                      % (payload[2], payload[7:13].hex(), payload[13:]), flush=True)
                target = payload[7:13]
                if payload[1] == 3 and target in (ROOM_PREFIX, REPEATER_PREFIX):
                    # txt_type 3 = a CLI command for a room or a repeater: answer like the
                    # firmware does, with a normal text message (the client routes it to the
                    # air-CLI window)
                    reply = air_cli_answer(payload[13:])
                    conn.sendall(frame(msg_v3(target, reply, txt_type=1)))
                    print("cli over air: answered %r for %s" % (payload[13:], target.hex()),
                          flush=True)
            elif cmd == CMD_SEND_TRACE_PATH:
                tag = payload[1:5]
                req_flags = payload[9] if len(payload) > 9 else 0
                req_path = payload[10:]
                if TRACE_LIVE:
                    TRACE_COUNT[0] += 1
                    partial = TRACE_PARTIAL_N > 0 and TRACE_COUNT[0] >= 2
                    width = 1 << (req_flags & 3)
                    total = (len(req_path) // width) if width else 0
                    echo_snrs = [-8, 4, 12, 16, -4, 0]     # quarter-dB per completed stage
                    n_echo = min(total, TRACE_PARTIAL_N) if partial else total
                    print("trace-live: #%d tag=%s flags=%d route=%s width=%d stages=%d echoes=%d%s"
                          % (TRACE_COUNT[0], tag.hex(), req_flags, req_path.hex(), width,
                             total, n_echo, " (partial)" if partial else ""),
                          flush=True)
                    for k in range(1, n_echo + 1):
                        time.sleep(0.25)
                        snrb = bytes([echo_snrs[(i - 1) % len(echo_snrs)] & 0xFF
                                      for i in range(1, k + 1)])
                        raw = (bytes([0x26, k & 0x3F]) + snrb + tag + bytes(4) +
                               bytes([req_flags]) + req_path)
                        conn.sendall(frame(bytes([0x88, 8, 0xAE]) + raw))
                        print("trace-live: echo stage %d/%d (relay %.2f dB, local 2.00, rssi -82)"
                              % (k, total, echo_snrs[(k - 1) % len(echo_snrs)] / 4.0),
                              flush=True)
                    if partial:
                        print("trace-live: partial, final 0x89 suppressed", flush=True)
                        continue
                plen = 8                                   # 4 hops x 2-byte hashes
                hashes = bytes([0xA1, 0xB2, 0xC3, 0xD4, 0xE5, 0xF6, 0x07, 0x18])
                snrs = bytes([0xE4, 0x10, 0x22, 0x00, 0x08])   # -7, 4, 8.5, 0, 2 dB
                body = (bytes([PKT_TRACE_DATA, 0, plen, 1]) + tag + bytes([0, 0, 0, 0]) +
                        hashes + snrs)
                conn.sendall(frame(body))
                print("trace: tag=%s request_path=%s -> 4 hops answered"
                      % (tag.hex(), req_path.hex() or "-"), flush=True)
            elif cmd == CMD_SEND_CONTROL_DATA:
                # [0x37][ctl][filter][tag4][since4]: zero-hop discover request. Answer OK and
                # push five 0x8E frames: known repeater, unknown full key, duplicate of the
                # known one with other SNR, a foreign tag (must be ignored) and an 8-byte prefix.
                ctl = payload[1] if len(payload) > 1 else 0
                flt = payload[2] if len(payload) > 2 else 0
                tag = bytes(payload[3:7]).ljust(4, b"\x00")
                print("oklik: ask ctl=0x%02x filter=0x%02x tag=%s len=%d"
                      % (ctl, flt, tag.hex(), len(payload)), flush=True)
                conn.sendall(frame(bytes([0x00])))
                head = bytes([PKT_CONTROL_DATA])
                hdr = lambda snru, rssi, snrt: (head + struct.pack("<bbB", snru, rssi, 0) +
                                                bytes([0x92]) + struct.pack("<b", snrt))
                foreign = bytes([tag[0] ^ 0xFF]) + tag[1:]
                ans = [
                    hdr(-49, -101, -24) + tag + bytes([0x11]) * 32,
                    hdr(-24, -95, -4) + tag + bytes([0x33]) * 32,
                    hdr(-40, -99, -20) + tag + bytes([0x11]) * 32,
                    hdr(-40, -99, -20) + foreign + bytes([0x44]) * 32,
                    hdr(-60, -110, -32) + tag + bytes([0x44]) * 8,
                ]

                def push_oklik(c=conn, items=ans):
                    time.sleep(0.3)
                    for a in items:
                        try:
                            c.sendall(frame(a))
                        except OSError:
                            return

                threading.Thread(target=push_oklik, daemon=True).start()
                print("oklik: 5 answer pushes scheduled (1 foreign tag)", flush=True)
            elif cmd == CMD_SEND_STATUS_REQ:
                key = payload[1:33]
                if key[:6] == ROOM_KEY[:6]:
                    # the measured room reply (v1.18.0, 19.11.2026): 48 bytes shared with a
                    # repeater, n_posted and n_post_push at 48/50, then 8 zero bytes
                    room = (struct.pack("<H", 3860) + struct.pack("<H", 0) +
                            struct.pack("<h", -110) + struct.pack("<h", -27) +
                            struct.pack("<I", 27) + struct.pack("<I", 26) +
                            struct.pack("<I", 9) + struct.pack("<I", 28281) +
                            struct.pack("<I", 0) + struct.pack("<I", 26) +
                            struct.pack("<I", 1) + struct.pack("<I", 26) +
                            struct.pack("<H", 0) + struct.pack("<h", 49) +
                            struct.pack("<H", 0) + struct.pack("<H", 0) +
                            struct.pack("<H", len(HISTORY)) + struct.pack("<H", 0) +
                            bytes(8))
                    conn.sendall(frame(bytes([PKT_STATUS_RESPONSE, 0]) + key[:6] + room))
                    print("status: room binary answered for key=%s (posts=%d)"
                          % (key[:6].hex(), len(HISTORY)), flush=True)
                elif key[:6] == bytes([0x11]) * 6:
                    # a repeater: the same 48 bytes, then rx_air_time and recv_errors (u32 each)
                    rep = (struct.pack("<H", 4050) + struct.pack("<H", 2) +
                           struct.pack("<h", -110) + struct.pack("<h", -80) +
                           struct.pack("<I", 100) + struct.pack("<I", 90) +
                           struct.pack("<I", 60) + struct.pack("<I", 7200) +
                           struct.pack("<I", 5) + struct.pack("<I", 85) +
                           struct.pack("<I", 10) + struct.pack("<I", 90) +
                           struct.pack("<H", 1) + struct.pack("<h", 40) +
                           struct.pack("<H", 2) + struct.pack("<H", 3) +
                           struct.pack("<I", 7) + struct.pack("<I", 3))
                    conn.sendall(frame(bytes([PKT_STATUS_RESPONSE, 0]) + key[:6] + rep))
                    print("status: repeater binary answered for key=%s (rx 7 s, cerr 3)"
                          % key[:6].hex(), flush=True)
                else:
                    text = b"uptime: 2h 8m\nbatt: 3.86V\nnoise: -114dBm\npackets: 1454"
                    conn.sendall(frame(bytes([PKT_STATUS_RESPONSE, 0]) + key[:6] + text))
                    print("status: answered for key=%s" % key[:6].hex(), flush=True)
            elif cmd == CMD_GET_BATT_AND_STORAGE:
                body = (bytes([PKT_BATT_AND_STORAGE]) + struct.pack("<H", 4050) +
                        struct.pack("<I", 312) + struct.pack("<I", 1024))
                conn.sendall(frame(body))
                print("battery/storage sent", flush=True)
            elif cmd == CMD_GET_STATS:
                sub = payload[1] if len(payload) > 1 else 0
                if sub == 0:
                    body = (bytes([PKT_STATS, 0]) + struct.pack("<h", 4050) +
                            struct.pack("<I", 8065) + struct.pack("<H", 0) + bytes([0]))
                elif sub == 1:
                    body = (bytes([PKT_STATS, 1]) + struct.pack("<h", -112) +
                            struct.pack("<b", -87) + struct.pack("<b", 26) +
                            struct.pack("<I", 12) + struct.pack("<I", 3))
                else:
                    body = bytes([PKT_STATS, 2]) + struct.pack("<6I", 1234, 456, 100, 356, 900, 334)
                conn.sendall(frame(body))
                print("stats sub=%d sent" % sub, flush=True)
            elif cmd == CMD_SEND_LOGIN:
                pub = payload[1:33]
                pwd = payload[33:]
                prefix = ROOM_PREFIX if pub == ROOM_KEY else (
                         REPEATER_PREFIX if pub == REPEATER_KEY else None)
                ok = (prefix is not None and pwd == GUEST_PASSWORD)
                print("login: len=%d key=%s pwd=%r -> %s" % (len(payload), pub.hex(), pwd,
                                                             "OK" if ok else "FAIL"), flush=True)
                if ok:
                    # the real push is 14 bytes: code, legacy is_admin, prefix 6, server tag 4,
                    # ACL permissions (the role: 3 = admin) and the firmware level
                    conn.sendall(frame(bytes([PKT_LOGIN_SUCCESS, 1]) + prefix +
                                       bytes([0x11, 0x22, 0x33, 0x44, 3, 1])))
                    if prefix != ROOM_PREFIX:
                        print("login: 0x85 sent to the repeater (no stored posts)", flush=True)
                        continue
                    print("login: 0x85 sent, pushing %d stored posts" % len(HISTORY), flush=True)
                    for text in HISTORY:
                        conn.sendall(frame(room_post(text)))
                        time.sleep(0.2)
                    # a post written by another client: txt_type 2 carries the AUTHOR's 4-byte
                    # key prefix, while the frame still points at the room. 0x22 is the Mock
                    # node's key, so the client must resolve the author by that prefix.
                    conn.sendall(frame(msg_v3(ROOM_PREFIX, b"post by another client",
                                              txt_type=2, sig=bytes([0x22]) * 4)))
                else:
                    conn.sendall(frame(bytes([PKT_LOGIN_FAIL, 1]) + ROOM_PREFIX))
                    print("login: 0x86 sent", flush=True)
            else:
                print("command 0x%02x (%d bytes) ignored" % (cmd, len(payload)), flush=True)
    conn.close()
    print("client disconnected", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=5099)
    ap.add_argument("--host", default="127.0.0.1", help="bind address (default 127.0.0.1)")
    ap.add_argument("--remember-adds", action="store_true",
                    help="CMD_ADD_UPDATE_CONTACT adds the record to the contact dump")
    ap.add_argument("--chan-name", default="", help="name of slot 0 (default: mock)")
    ap.add_argument("--node-name", default="", help="the SELF_INFO name this mock reports")
    ap.add_argument("--node-key", default="",
                    help="32-byte public key this mock reports in SELF_INFO as 64 hex chars "
                         "(default: zeros); two mocks with one key imitate one node on two interfaces")
    ap.add_argument("--hub-error-script", action="store_true",
                    help="after APP_START send hub refusals for a background lookup and a chat message")
    ap.add_argument("--chans", type=int, default=0, help="fill slots 0..N-1 with names ch00..")
    ap.add_argument("--chan-secret", default="", help="16-byte key of slot 0 as 32 hex chars")
    ap.add_argument("--chan-dup", type=int, default=-1,
                    help="make slot N a copy of slot 0 (to test the duplicate marker)")
    ap.add_argument("--chan-text-after", type=int, default=0,
                    help="send --chan-text after this many GET_CHANNEL commands")
    ap.add_argument("--quiet-chan", action="store_true",
                    help="skip the default channel traffic (mention, quiet line, reaction)")
    ap.add_argument("--no-end", action="store_true",
                    help="never send PKT_CONTACT_END (reproduces a dump cut off by a dropped link)")
    ap.add_argument("--no-ack", action="store_true",
                help="do not answer DMs, to test the give-up mark")
    ap.add_argument("--sent-no-ack", action="store_true",
                help="send MSG_SENT (the tag) but not the ACK")
    ap.add_argument("--push-dm", action="append", default=[],
                metavar="PREFIX_HEX=TEXT",
                help="after the contacts dump push a V3 DM from that 6-byte prefix")
    ap.add_argument("--push-dm-delay", type=float, default=0.0,
                help="seconds to wait after the first contact dump before --push-dm")
    ap.add_argument("--dm-sent-delay", default="",
                help="comma-separated seconds before MSG_SENT, per DM command")
    ap.add_argument("--dm-ack-delay", default="",
                help="comma-separated seconds before ACK, per DM command")
    ap.add_argument("--queue", type=int, default=0,
                    help="queue N messages as if they arrived while the app was closed")
    ap.add_argument("--hops", type=int, default=0,
                    help="path length reported for those messages (0 = direct)")
    ap.add_argument("--dup", action="store_true",
                    help="send the first queued message twice")
    ap.add_argument("--chan-spam", action="store_true",
                    help="send the replay-probe record 15 times (restore/race repro)")
    ap.add_argument("--chan-text", default="",
                    help="send this exact channel text once (with --chan-ts)")
    ap.add_argument("--chan-ts", type=int, default=0,
                    help="the record timestamp for --chan-text")
    ap.add_argument("--chan-delay", type=float, default=0.0,
                    help="wait this many seconds before the --chan-text frame")
    ap.add_argument("--replay-chan", action="store_true",
                    help="send the same channel line with a fixed timestamp on every connect "
                         "(the node's stored-queue replay)")
    ap.add_argument("--pic-chan", action="store_true",
                    help="send one channel line carrying a meshpic URL (a picture preview)")
    ap.add_argument("--pic-chan-late", action="store_true",
                    help="send that line six seconds later, while the client looks elsewhere")
    ap.add_argument("--fw", type=int, default=3,
                    help="firmware protocol code for DEVICE_INFO (default 3; below 3 sends "
                         "the short legacy frame)")
    ap.add_argument("--fw-version", default="mock-1.0", help="firmware version string reported")
    ap.add_argument("--model", default="Mock board", help="board/model name reported")
    ap.add_argument("--build", default="15 Oct 2026", help="firmware build date reported")
    ap.add_argument("--max-contacts", type=int, default=120,
                    help="contact table size reported by DEVICE_INFO (default 120)")
    ap.add_argument("--max-channels", type=int, default=8,
                    help="channel slot count reported by DEVICE_INFO (default 8)")
    ap.add_argument("--repeat", type=int, default=0, choices=(0, 1),
                    help="off-grid repeat flag in DEVICE_INFO byte 80")
    ap.add_argument("--hash-mode", type=int, default=None, choices=(1, 2, 3),
                    help="initial path hash mode byte (default 1)")
    ap.add_argument("--unsupported", default="",
                    help="comma-separated command codes answered with ERR 0x01 0x01 (e.g. 0x28,0x3D)")
    ap.add_argument("--disabled", default="",
                    help="comma-separated command codes answered with 0x0F (e.g. 0x17)")
    ap.add_argument("--no-device-info", action="store_true",
                    help="never answer CMD_DEVICE_QUERY (silent firmware)")
    ap.add_argument("--no-self-info", action="store_true",
                    help="accept the link but do not answer APP_START with SELF_INFO")
    ap.add_argument("--garbage-frames", action="store_true",
                    help="after the contact dump push malformed contact and channel records")
    ap.add_argument("--export-key", default="",
                    help="override the 64-byte key answered to CMD_EXPORT_PRIVATE_KEY (128 hex)")
    ap.add_argument("--echo-test", action="store_true",
                    help="use a valid main identity key and, after the contact dump, push an "
                         "early 0x88 direct echo followed by the ordinary 0x10 delivery")
    ap.add_argument("--raw-log", default="",
                    help="append one JSON line per CMD_SEND_RAW_PACKET received")
    ap.add_argument("--raw-err-code", type=int, default=-1,
                    help="answer CMD_SEND_RAW_PACKET with ERR 0x01 <code> (-1 = OK)")
    ap.add_argument("--rx-extra", type=int, default=0,
                    help="push N extra 0x88 rx log frames after the handshake (hub stats tests)")
    ap.add_argument("--rx-extra-snr", type=float, default=0.0,
                    help="SNR in dB carried by the --rx-extra frames")
    ap.add_argument("--raw-silent", action="store_true",
                    help="never answer CMD_SEND_RAW_PACKET")
    ap.add_argument("--raw-dm-ack", action="store_true",
                    help="after OK to a raw TXT_MSG, push a matching 0x88 raw ACK frame")
    ap.add_argument("--echo-log", default="",
                    help="write JSON with the pushed echo timestamp/plaintext to this file")
    ap.add_argument("--mock-node-path-len", type=int, default=None,
                    help="override the path_len byte of the Mock node contact (255 = unknown route)")
    ap.add_argument("--mock-node-path", default="",
                    help="route bytes for the Mock node contact (hex)")
    ap.add_argument("--trace-live", action="store_true",
                    help="answer CMD_SEND_TRACE_PATH with 0x88 trace echoes before the final 0x89")
    ap.add_argument("--trace-partial", type=int, default=0,
                    help="with --trace-live: the 1st trace is complete, the 2nd+ echo only N stages and no final 0x89")
    args = ap.parse_args()
    globals()["RAW_LOG"] = args.raw_log
    globals()["RAW_ERR_CODE"] = args.raw_err_code
    globals()["RAW_SILENT"] = args.raw_silent
    globals()["RX_EXTRA"] = args.rx_extra
    globals()["RX_EXTRA_SNR"] = args.rx_extra_snr
    globals()["RAW_DM_ACK"] = args.raw_dm_ack
    globals()["ECHO_LOG"] = args.echo_log
    if args.mock_node_path_len is not None:
        globals()["MOCK_PATH_LEN"] = args.mock_node_path_len
    if args.mock_node_path:
        try:
            globals()["MOCK_PATH"] = bytes.fromhex(args.mock_node_path)
        except ValueError:
            pass
    globals()["TRACE_LIVE"] = 1 if args.trace_live else 0
    globals()["TRACE_PARTIAL_N"] = max(0, args.trace_partial)
    if args.echo_test:
        globals()["ECHO_TEST"] = True
        if not args.node_key:
            globals()["NODE_KEY"] = ECHO_MAIN_PUB
        if not args.export_key:
            globals()["MOCK_PRV"] = ECHO_MAIN_PRV
    if args.export_key:
        try:
            ek = bytes.fromhex(args.export_key)
            if len(ek) == 64:
                globals()["MOCK_PRV"] = ek
        except ValueError:
            pass
    globals()["GARBAGE_FRAMES"] = args.garbage_frames
    globals()["FW_CODE"] = args.fw
    globals()["FW_VERSION"] = args.fw_version
    globals()["FW_MODEL"] = args.model
    globals()["FW_BUILD"] = args.build
    globals()["MAX_CONTACTS"] = args.max_contacts
    globals()["MAX_CHANNELS"] = args.max_channels
    globals()["REPEAT_EN"] = args.repeat
    if args.hash_mode is not None:
        globals()["HASH_MODE"] = args.hash_mode
    globals()["NO_DEVICE_INFO"] = args.no_device_info
    globals()["NO_SELF_INFO"] = args.no_self_info
    def _codes(s):
        out = set()
        for part in s.split(","):
            part = part.strip()
            if part:
                out.add(int(part, 0))
        return out
    globals()["UNSUPPORTED"] = _codes(args.unsupported)
    globals()["DISABLED"] = _codes(args.disabled)
    if args.remember_adds:
        globals()["REMEMBER_ADDS"] = True
    if args.chans > 0:
        for ci in range(min(args.chans, 40)):
            CHANNELS[ci] = ("ch%02d" % ci).encode()
    if args.node_name:
        globals()["SELF_NAME"] = args.node_name.encode("utf-8")
    if args.node_key:
        try:
            kb = bytes.fromhex(args.node_key)
        except ValueError:
            kb = b""
        if len(kb) == 32:
            globals()["NODE_KEY"] = kb
    if args.chan_name:
        CHANNELS[0] = args.chan_name.encode()
    if args.chan_secret:
        SECRETS[0] = bytes.fromhex(args.chan_secret)
    if args.chan_dup >= 0 and args.chan_dup < 40:
        CHANNELS[args.chan_dup] = CHANNELS.get(0, b"mock")
        SECRETS[args.chan_dup] = SECRETS.get(0, bytes(16))
    globals()["HUB_ERROR_SCRIPT"] = args.hub_error_script
    globals()["NO_END"] = args.no_end
    globals()["NO_ACK"] = args.no_ack
    globals()["SENT_NO_ACK"] = args.sent_no_ack
    globals()["PUSH_DM_DELAY"] = max(0.0, args.push_dm_delay)
    globals()["DM_SENT_DELAY"] = ([float(x) for x in args.dm_sent_delay.split(",") if x.strip()]
                                  if args.dm_sent_delay else [])
    globals()["DM_ACK_DELAY"] = ([float(x) for x in args.dm_ack_delay.split(",") if x.strip()]
                                 if args.dm_ack_delay else [])
    for spec in args.push_dm:
        if "=" not in spec:
            ap.error("--push-dm expects PREFIX_HEX=TEXT")
        hx, txt = spec.split("=", 1)
        pfx = bytes.fromhex(hx)
        if len(pfx) != 6:
            ap.error("--push-dm prefix must be 6 bytes of hex")
        PUSH_DMS.append((pfx, txt))
    globals()["HOPS"] = max(0, min(255, args.hops))
    globals()["DUP"] = args.dup
    globals()["REPLAY_CHAN"] = args.replay_chan
    globals()["CHAN_TEXT"] = args.chan_text
    globals()["CHAN_TS"] = args.chan_ts
    globals()["CHAN_DELAY"] = args.chan_delay
    globals()["CHAN_TEXT_AFTER"] = args.chan_text_after
    globals()["QUIET_CHAN"] = args.quiet_chan
    globals()["PIC_CHAN"] = args.pic_chan
    globals()["PIC_CHAN_LATE"] = args.pic_chan_late
    globals()["QUEUE"] = [b"Queued post %d" % (i + 1) for i in range(max(0, args.queue))]
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((args.host, args.port))
    srv.listen(2)
    print("mock companion listening on %s:%d" % (args.host, args.port), flush=True)
    while True:
        conn, addr = srv.accept()
        conn.settimeout(None)
        serve(conn, addr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
