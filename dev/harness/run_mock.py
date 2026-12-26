"""End-to-end room-login check against the mock companion: no radio, no real node.

    python dev/harness/run_mock.py

Starts dev/harness/mock_companion.py on 127.0.0.1:5099, copies the client into
dev/harness/run-mock/ with an ini pointing at the mock, opens the room's chat window via
--open=<prefix>, triggers "login with hello" through WM_COMMAND (the same id the menu
sends), and then verifies by result:

    * the client saw the login answer      (log: "room: login OK")
    * the stored posts arrived as DMs      (log: "dm from a1b2c3d4e5f6: Mock room: ...")
    * the chat window shows them           (WM_GETTEXT of the MeshCoreLog control)
    * they were written to the history     (noconnect-history.log lines for the prefix)

Prints ok=1/ok=0 per check and a final ok=1 when everything holds.
"""
import ctypes
import ctypes.wintypes as w
import os
import re
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
EXE = os.environ.get("MC_EXE", os.path.join(REPO, "noconnect.exe"))
RUN = os.path.join(HERE, "run-mock")
PORT = 5099
ROOM_PREFIX = "a1b2c3d4e5f6"
QUEUE_PREFIX = "222222222222"
HISTORY_TEXTS = ["Mock room: first stored post", "Mock room: second stored post", "Mock room: third stored post"]

u = ctypes.windll.user32
WM_COMMAND = 0x0111
ID_TRAY_EXIT = 934
ID_LOGIN_HELLO = 972
WM_GETTEXT, WM_GETTEXTLENGTH = 0x000D, 0x000E
WM_SETTEXT = 0x000C
WM_CLOSE = 0x0010
BM_CLICK = 0x00F5
ID_CHAT_INPUT = 941
ID_EDIT_INPUT = 911
ID_BTN_SEND = 912
ID_CHAN_COMBO = 960
ID_CHAN_MENU_REF = 964
ID_CHAN_MENU_SET = 965
ID_CHAT_SEND = 942
ID_LOGIN_PROMPT = 973
ID_CHAT_LOGOUT = 974
ID_MENU_IMPORT = 927
WM_KEYDOWN = 0x0100
VK_UP, VK_DOWN, VK_RETURN, VK_ESCAPE = 0x26, 0x28, 0x0D, 0x1B

results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    # the console here is cp1251: an item name from the channel selector may carry a
    # non-ASCII mark (the unread dot), and printing it raw killed the whole run
    safe = str(detail).encode("ascii", "replace").decode("ascii")
    print("  %-28s %-14s %s" % (str(name).encode("ascii", "replace").decode("ascii"),
                                 "ok" if ok else "FAIL", safe))


def read_log(path):
    try:
        with open(path, "rb") as f:
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def contact_index(prefix):
    """The client's contact index of a key prefix, read from its own cache file: the file has
    two header lines and then one 'contact ...' line per entry, in the list's order."""
    path = os.path.join(RUN, "noconnect-contacts.txt")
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


k32 = ctypes.windll.kernel32
k32.GlobalAlloc.restype = ctypes.c_void_p
k32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
k32.GlobalLock.restype = ctypes.c_void_p
k32.GlobalLock.argtypes = [ctypes.c_void_p]
k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
u.GetClipboardData.restype = ctypes.c_void_p
u.GetClipboardData.argtypes = [ctypes.c_uint]
u.SetClipboardData.restype = ctypes.c_void_p
u.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
u.OpenClipboard.argtypes = [ctypes.c_void_p]
u.OpenClipboard.restype = ctypes.c_int


def read_clipboard():
    if not u.OpenClipboard(0):
        return ""
    try:
        h = u.GetClipboardData(13)          # CF_UNICODETEXT
        if not h:
            return ""
        p = k32.GlobalLock(h)
        if not p:
            return ""
        txt = ctypes.wstring_at(p)
        k32.GlobalUnlock(h)
        return txt
    finally:
        u.CloseClipboard()


def write_clipboard(text):
    for _ in range(20):
        if u.OpenClipboard(0):
            u.EmptyClipboard()
            data = ctypes.create_unicode_buffer(text)
            size = ctypes.sizeof(data)
            h = k32.GlobalAlloc(0x0002, size)       # GMEM_MOVEABLE
            p = k32.GlobalLock(h)
            ctypes.memmove(p, data, size)
            k32.GlobalUnlock(h)
            ok = u.SetClipboardData(13, h)          # CF_UNICODETEXT
            u.CloseClipboard()
            if ok and read_clipboard() == text:
                return True
        time.sleep(0.15)
    return False


def wait_for(pred, timeout):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(0.25)
    return False


def children(root):
    out = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
    def cb(h, l):
        out.append((h, u.GetDlgCtrlID(h)))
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


def find_window(cls, pid):
    """A window of THIS client only: a live instance running alongside must not interfere."""
    for h in top_windows():
        if class_name(h) != cls:
            continue
        owner = w.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(owner))
        if owner.value == pid:
            return h
    return 0


def windows_of(cls, pid):
    out = []
    for h in top_windows():
        if class_name(h) != cls:
            continue
        owner = w.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(owner))
        if owner.value == pid:
            out.append(h)
    return out


def find_child(pid, cls):
    main = find_window("MeshCoreMainW", pid)
    if not main:
        return 0
    out = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
    def cb(h, l):
        out.append(h)
        return True

    u.EnumChildWindows(main, cb, 0)
    for h in out:
        if class_name(h) == cls:
            return h
    return 0


def find_child_in(root, cid):
    if not root:
        return 0
    out = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
    def cb(h, l):
        out.append(h)
        return True

    u.EnumChildWindows(root, cb, 0)
    for h in out:
        if u.GetDlgCtrlID(h) == cid:
            return h
    return 0


def find_child_id(pid, cid):
    return find_child_in(find_window("MeshCoreMainW", pid), cid)


def text_of(h):
    if not h:
        return ""
    n = u.SendMessageW(h, WM_GETTEXTLENGTH, 0, 0)
    buf = ctypes.create_unicode_buffer(n + 2)
    u.SendMessageW(h, WM_GETTEXT, n + 1, buf)
    return buf.value


def close_client(p):
    h = find_window("MeshCoreMainW", p.pid)
    if h:
        u.PostMessageW(h, WM_COMMAND, ID_TRAY_EXIT, 0)
    try:
        p.wait(timeout=6)
    except subprocess.TimeoutExpired:
        p.terminate()


def stop_server(p):
    p.terminate()
    try:
        out, _ = p.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        p.kill()
        out = ""
    return out or ""


def chat_text(chat):
    for h, _ in children(chat):
        if class_name(h) == "MeshCoreLog":
            n = u.SendMessageW(h, WM_GETTEXTLENGTH, 0, 0)
            buf = ctypes.create_unicode_buffer(n + 2)
            u.SendMessageW(h, WM_GETTEXT, n + 1, buf)
            return buf.value
    return ""


def main():
    if not os.path.exists(EXE):
        print("no client exe at %s - build it first" % EXE)
        return 1
    os.makedirs(RUN, exist_ok=True)
    shutil.copy2(EXE, os.path.join(RUN, "noconnect.exe"))
    with open(os.path.join(RUN, "noconnect.ini"), "w", newline="\r\n") as f:
        # the checks below drive MeshCoreChatW, i.e. the separate-window path; pane mode is the
        # shipped default since 1.8.8 and would open a pane tab instead
        f.write("host=127.0.0.1\nport=%d\nsound=0\npane=0\n" % PORT)
    log_path = os.path.join(RUN, "noconnect.log")
    hist_path = os.path.join(RUN, "noconnect-history.log")
    # the offline cache from the PREVIOUS run decides the contact order of this one (the client
    # merges by key and keeps the cached order), so the index-based checks below pointed at
    # whatever the last run happened to leave: drop it, and the order is the mock's own
    cache_path = os.path.join(RUN, "noconnect-contacts.txt")
    # the daily backups in the harness dir carry whatever channel table some earlier run
    # happened to see; the client now uses that table to tell a legacy slot's old channel
    # from the new one, so a stale copy would misattribute the mock's own history
    stale = []
    for n in os.listdir(RUN):
        if n.startswith("noconnect-backup") and n.endswith(".txt"):
            stale.append(os.path.join(RUN, n))
    for p in [log_path, hist_path, cache_path] + stale:
        try:
            os.remove(p)
        except OSError:
            pass

    server = subprocess.Popen([sys.executable, "-u", os.path.join(HERE, "mock_companion.py"),
                               "--port", str(PORT)],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    time.sleep(0.8)
    if server.poll() is not None:
        print("mock companion died:\n%s" % server.stdout.read())
        return 1

    client = subprocess.Popen([os.path.join(RUN, "noconnect.exe"), "--allow-multi",
                               "--open=" + ROOM_PREFIX], cwd=RUN)
    ok = True
    mock_out = []
    try:
        ok1 = wait_for(lambda: "contacts sync done: 3" in read_log(log_path), 20)
        check("contacts from the mock", ok1, "3 contacts")
        ok &= ok1
        ok_ref = wait_for(lambda: "contact: refreshed 'Mock node' (no duplicate)"
                          in read_log(log_path), 10)
        check("repeated advert updates in place", ok_ref)
        ok &= ok_ref

        # incremental sync: the client sends the radio's lastmod and merges the reply
        mark = len(read_log(log_path))
        u.PostMessageW(find_window("MeshCoreMainW", client.pid), WM_COMMAND, 921, 0)
        ok_inc = wait_for(lambda: "sync requested (since=" in read_log(log_path)[mark:], 10)
        check("incremental sync requested", ok_inc)
        ok &= ok_inc
        # the mock also pushes an advert and a deletion for "Doomed node" in the same burst;
        # whether the deletion has been applied when the merge lands decides 3 or 4 - the
        # merge itself is what this check is about
        ok_inc2 = wait_for(lambda: re.search(r"contacts sync done: \d+ \(since=",
                                             read_log(log_path)[mark:]) is not None, 10)
        check("incremental sync merges", ok_inc2)
        ok &= ok_inc2

        # the node's clock was 300 s off in the mock; the client must correct it
        ok_clock = wait_for(lambda: "clock: node time corrected" in read_log(log_path), 10)
        check("node clock corrected", ok_clock)
        ok &= ok_clock
        # the startup burst is sequenced: channels/device/queue/scope after the contact dump
        ok_seq = wait_for(lambda: "startup: follow-up requests sent" in read_log(log_path), 10)
        logtxt = read_log(log_path)
        ordered = logtxt.find("contacts sync done: 3") < logtxt.rfind("startup: follow-up requests sent")
        check("startup sequenced", ok_seq and ordered, "follow-ups after the dump")
        ok &= ok_seq and ordered
        # txt_type 2 from a room is a post whose inner 4-byte prefix is the AUTHOR
        ok_sig = wait_for(lambda: "room post by 'Mock room'" in read_log(log_path), 10)
        check("room post by the room itself", ok_sig)
        ok &= ok_sig
        ok_sig2 = wait_for(lambda: "room post by an unknown key deadbeef" in read_log(log_path), 10)
        check("unknown post author shown as hex", ok_sig2)
        ok &= ok_sig2
        # node policies parsed from SELF_INFO and settable via SET_OTHER_PARAMS
        ok_pol = wait_for(lambda: "policies: acks=1 loc=0 telem=1/1/1 (preset 1) manual=1"
                          in read_log(log_path), 10)
        check("policies parsed (packed telemetry)", ok_pol)
        ok &= ok_pol
        # DEVICE_INFO carries the path hash mode (byte 81) and the tuning params (0x2B)
        ok_hm = wait_for(lambda: "hash_mode=1" in read_log(log_path), 10)
        check("device: path hash mode read", ok_hm)
        ok &= ok_hm
        ok_tune = wait_for(lambda: "tuning: rxdelay=1.00 s, airtime factor=9.00"
                           in read_log(log_path), 10)
        check("tuning params read (0x2B)", ok_tune)
        ok &= ok_tune
        # push codes a real client must handle: 0x81 route update, 0x90 full table, 0x8F delete
        ok_pu = wait_for(lambda: "contact: 'Mock node' route is now 2 hop(s), 4 hash byte(s)"
                         in read_log(log_path), 10)
        check("route update adopted (0x81)", ok_pu)
        ok &= ok_pu
        # the technical log carries no message text; the stored channel line proves the
        # embedded newline became a space instead of forging a second record
        ok_nl = wait_for(lambda: "|Peter|two lines" in read_log(hist_path), 10)
        forged = any(l.strip() == "lines" for l in read_log(hist_path).splitlines())
        check("newline in a text neutralised", ok_nl and not forged,
              "sanitised=%d forged_line=%d" % (ok_nl, forged))
        ok &= ok_nl and not forged
        ok_short = wait_for(lambda: "contact: short frame (11 bytes), ignored" in read_log(log_path), 10)
        check("short contact frame rejected", ok_short)
        ok &= ok_short
        ok_chan = wait_for(lambda: "chan: short channel frame (22 bytes), ignored" in read_log(log_path), 10)
        check("short channel frame rejected", ok_chan)
        ok &= ok_chan
        ok_badchan = wait_for(lambda: "no such channel slot" in read_log(log_path), 10)
        check("channel byte out of range rejected", ok_badchan)
        ok &= ok_badchan
        ok_rxlog = wait_for(lambda: "rx heard: grptxt route=flood hops=2 snr=7.50 rssi=-95" in read_log(log_path), 10)
        check("rx log push decoded (0x88)", ok_rxlog)
        ok &= ok_rxlog
        ok_unk = wait_for(lambda: "rx: unknown packet 0x84" in read_log(log_path), 10)
        check("unknown push type named, not dropped", ok_unk)
        ok &= ok_unk
        ok_neigh = wait_for(lambda: "neigh: 'Mock node' heard directly" in read_log(log_path), 10)
        check("direct neighbour from a 0x88 advert", ok_neigh)
        ok &= ok_neigh
        ok_route = wait_for(
            lambda: "neigh: 'Mock repeater' via a repeater, route "
                    "Mock node < Mock room (snr" in read_log(log_path), 10)
        # the chain names the nearest relay first and leaves the row's own node out
        # (it is the first column already); both changed in 1.8.7
        hat = ("route Mock repeater <" in read_log(log_path))
        check("advert path resolved to names", ok_route and not hat,
              "self repeated in the chain" if hat else "")
        ok &= ok_route
        # telemetry: the same id the contact menu posts, with the first contact
        main_t = find_window("MeshCoreMainW", client.pid)
        u.PostMessageW(main_t, WM_COMMAND, 9011, 0)
        ok_tel = wait_for(
            lambda: "telemetry from Mock" in read_log(log_path)
            and "21.5" in read_log(log_path) and "4.02 V" in read_log(log_path), 10)
        check("telemetry request answered and decoded (0x8B)", ok_tel,
              "log: %r" % (read_log(log_path)[-200:] if not ok_tel else ""))
        ok &= ok_tel
        # room status: the binary 0x87 a room sends (layout measured on v1.18.0, 19.11.2026)
        mark_s = len(read_log(log_path))
        ridx = contact_index(ROOM_PREFIX)
        u.PostMessageW(main_t, WM_COMMAND, 9005, ridx)
        ok_rs = wait_for(lambda: "status: 'Mock room'" in read_log(log_path)[mark_s:], 20)
        rs_line = [l for l in read_log(log_path).splitlines() if "status: 'Mock room'" in l]
        check("room status parsed (0x87 binary)", ok_rs,
              (rs_line[-1].split("room status: ")[-1][:70] if rs_line else "index=%d" % ridx))
        ok &= ok_rs

        # the room CLI over the air: 9036 opens the window, Enter in its input sends, the
        # room's text answer must land in the window's log
        u.PostMessageW(main_t, WM_COMMAND, 9036, ridx)
        cli = 0
        for _ in range(20):
            cli = find_window("MeshCoreRoomCliW", client.pid)
            if cli:
                break
            time.sleep(0.25)
        ok_cli = bool(cli)
        detail = "window=%s" % ("yes" if cli else "no")
        if ok_cli:
            inp = find_child_in(cli, 3)
            log = find_child_in(cli, 2)
            detail = "inp=%s log=%s" % (bool(inp), bool(log))
            buf = ctypes.create_unicode_buffer("ver")
            u.SendMessageW(inp, 0x000C, 0, ctypes.byref(buf))   # WM_SETTEXT with a real buffer
            u.PostMessageW(cli, WM_COMMAND, 4, 0)
            ok_cli = wait_for(lambda: "> mock: ver" in text_of(log), 15)
            detail = "%r" % text_of(log)[-80:]
        check("room CLI over the air answers into its window", ok_cli, detail)
        ok &= ok_cli

        # a repeater: the same card, its own caption ("Node"), its own login, the same CLI.
        # the room card is opened first, so this also checks the caption of a reused window.
        mark_rep = len(read_log(log_path))
        repi = contact_index("111111111111")
        u.PostMessageW(main_t, WM_COMMAND, 9015, ridx)
        time.sleep(1.0)
        room_card = find_window("MeshCoreRoomW", client.pid)
        room_cap = ""
        if room_card:
            rcbuf = ctypes.create_unicode_buffer(64)
            u.GetWindowTextW(room_card, rcbuf, 64)
            room_cap = rcbuf.value
        check("room card captions itself", room_cap == "\u041a\u043e\u043c\u043d\u0430\u0442\u0430",
              "caption=%r" % room_cap)
        ok &= (room_cap == "\u041a\u043e\u043c\u043d\u0430\u0442\u0430")
        u.PostMessageW(main_t, WM_COMMAND, 9015, repi)
        # the very same window, retargeted: its caption must follow the role
        card, cap = 0, ""
        deadline = time.time() + 10
        while time.time() < deadline:
            card = find_window("MeshCoreRoomW", client.pid)
            if card:
                capbuf = ctypes.create_unicode_buffer(64)
                u.GetWindowTextW(card, capbuf, 64)
                cap = capbuf.value
                if cap in ("\u0423\u0437\u0435\u043b", "Node"):
                    break
            time.sleep(0.25)
        ok_card = bool(card) and cap in ("\u0423\u0437\u0435\u043b", "Node")
        check("repeater card opens with its own caption", ok_card, "caption=%r card=%s" % (cap, bool(card)))
        ok &= ok_card

        ok_lg = False
        if card:
            ed = find_child_in(card, 100)
            pbuf = ctypes.create_unicode_buffer("hello")
            u.SendMessageW(ed, 0x000C, 0, ctypes.byref(pbuf))
            u.PostMessageW(card, WM_COMMAND, 1, 0)
            ok_lg = wait_for(lambda: "room: login OK" in read_log(log_path)[mark_rep:], 25)
            ok_lg = ok_lg and "login sent to 'Mock repeater'" in read_log(log_path)[mark_rep:]
        check("repeater login accepted (0x85, its own key)", ok_lg)
        ok &= ok_lg

        # the window is retargeted to the repeater; its answer must land there
        u.PostMessageW(main_t, WM_COMMAND, 9036, repi)
        ok_rcli = wait_for(lambda: "room cli window: 'Mock repeater'" in read_log(log_path)[mark_rep:], 10) or bool(cli)
        detail = "window=%s" % ("yes" if cli else "no")
        if cli:
            inp = find_child_in(cli, 3)
            rlog = find_child_in(cli, 2)
            cbuf = ctypes.create_unicode_buffer("get acl")
            u.SendMessageW(inp, 0x000C, 0, ctypes.byref(cbuf))
            u.PostMessageW(cli, WM_COMMAND, 4, 0)
            ok_rcli = wait_for(lambda: "> mock: get acl" in text_of(rlog), 20)
            detail = "%r" % text_of(rlog)[-80:]
        check("repeater CLI over the air answers into the window", ok_rcli, detail)
        ok &= ok_rcli

        # the node card's Actions menu: its ids lead to the same handlers (clock, advert, reads)
        mark_act = len(read_log(log_path))
        ok_act = False
        if card:
            u.PostMessageW(card, WM_COMMAND, 245, 0)          # clock sync
            ok_act = wait_for(
                lambda: any("cmd -> Mock repeater (type 3" in l and ": 10 bytes" in l
                            for l in read_log(log_path)[mark_act:].splitlines()), 15)
            u.PostMessageW(card, WM_COMMAND, 246, 0)          # advert
            ok_act = ok_act and wait_for(
                lambda: any("cmd -> Mock repeater (type 3" in l and ": 6 bytes" in l
                            for l in read_log(log_path)[mark_act:].splitlines()), 15)
            u.PostMessageW(card, WM_COMMAND, 241, 0)          # status, the role-aware answer
            ok_act = ok_act and wait_for(
                lambda: "status: 'Mock repeater'" in read_log(log_path)[mark_act:], 15)
        check("node card menu: clock sync, advert, status", ok_act)
        ok &= ok_act
        # the status answer opened the repeater's chat; the room tests below look for their own
        # window by class, so this one goes away
        for h in windows_of("MeshCoreChatW", client.pid):
            cap = ctypes.create_unicode_buffer(128)
            u.GetWindowTextW(h, cap, 128)
            if "Mock repeater" in cap.value:
                u.PostMessageW(h, 0x0010, 0, 0)
        time.sleep(0.5)

        ok_cf = wait_for(lambda: "contacts: radio table is full" in read_log(log_path), 10)
        check("contacts full noticed (0x90)", ok_cf)
        ok &= ok_cf
        ok_cd = wait_for(lambda: "contact: 'Doomed node' was deleted on the radio"
                         in read_log(log_path), 10)
        check("radio-side delete handled (0x8F)", ok_cd)
        ok &= ok_cd

        # auto-add policy (0x3B) and the per-contact requests from the menus
        ok_aa = wait_for(lambda: "autoadd: mask=0x0e hops=2 (overwrite=0 chat=1 rep=1 room=1 sensor=0)"
                         in read_log(log_path), 10)
        check("auto-add config read (0x3B)", ok_aa)
        ok &= ok_aa

        main0 = find_window("MeshCoreMainW", client.pid)
        mark = len(read_log(log_path))
        u.PostMessageW(main0, WM_COMMAND, 9007, 1)          # advert path of Mock node
        ok_ap = wait_for(lambda: "advpath: 2 hop(s), 4 hash byte(s)" in read_log(log_path)[mark:], 10)
        check("advert path read (0x2A)", ok_ap)
        ok &= ok_ap

        mark = len(read_log(log_path))
        u.PostMessageW(main0, WM_COMMAND, 9008, 1)          # path discovery
        ok_d1 = wait_for(lambda: "discovery: request accepted by the radio"
                         in read_log(log_path)[mark:], 10)
        ok_d2 = wait_for(lambda: "discovery: Mock node out=2 hop(s)/4 B, in=2 hop(s)/2 B"
                         in read_log(log_path)[mark:], 10)
        check("path discovery (0x34/0x8D)", ok_d1 and ok_d2,
              "accepted=%d answer=%d" % (ok_d1, ok_d2))
        ok &= ok_d1 and ok_d2

        mark = len(read_log(log_path))
        u.PostMessageW(main0, WM_COMMAND, 9009, 1)          # export contact
        ok_ex = wait_for(lambda: "contact: exported 120 bytes as hex to the clipboard"
                         in read_log(log_path)[mark:], 10)
        check("contact export (0x11)", ok_ex)
        ok &= ok_ex
        clip = read_clipboard()
        ok_clip = clip == "5a" * 120
        check("export blob in the clipboard", ok_clip, "%d chars" % len(clip))
        ok &= ok_clip
        if ok_clip:
            write_clipboard("meshcore:" + clip)
            mark = len(read_log(log_path))
            u.PostMessageW(main0, WM_COMMAND, ID_MENU_IMPORT, 0)
            ok_im = wait_for(lambda: "import: contact blob of 120 bytes sent"
                             in read_log(log_path)[mark:], 10)
            check("contact import (0x12)", ok_im)
            ok &= ok_im
        mark = len(read_log(log_path))
        u.PostMessageW(find_window("MeshCoreMainW", client.pid), WM_COMMAND, 1060, 0)  # multi-acks
        ok_pol2 = wait_for(lambda: "policies: acks=" in read_log(log_path)[mark:], 5)
        check("policy toggle sent", ok_pol2)
        ok &= ok_pol2
        # auto advert: enabling 6 h announces immediately
        mark = len(read_log(log_path))
        u.PostMessageW(find_window("MeshCoreMainW", client.pid), WM_COMMAND, 1071, 0)
        ok_adv = wait_for(lambda: "advert: auto sent (every 6 h)" in read_log(log_path)[mark:], 5)
        check("auto advert fires", ok_adv)
        ok &= ok_adv

        hwnd = 0
        deadline = time.time() + 10
        while time.time() < deadline and not hwnd:
            hwnd = find_window("MeshCoreChatW", client.pid)
            if not hwnd:
                time.sleep(0.25)
        ok2 = hwnd != 0
        check("room chat opened", ok2, "hwnd=%s" % hwnd)
        ok &= ok2

        u.SendMessageW(hwnd, WM_COMMAND, ID_LOGIN_HELLO, 0)   # same id the menu posts
        ok3 = wait_for(lambda: "room: login OK" in read_log(log_path), 15)
        check("login accepted (0x85)", ok3)
        ok &= ok3

        ok_role = wait_for(lambda: "room: role 3 (admin)" in read_log(log_path), 5)
        check("role read from 0x85 (byte 12)", ok_role)
        ok &= ok_role

        ok4 = wait_for(lambda: read_log(log_path).count("dm from " + ROOM_PREFIX) >= 3, 15)
        got = read_log(log_path).count("dm from " + ROOM_PREFIX)
        check("stored posts arrived", ok4, "%d/3" % got)
        ok &= ok4

        ok_auth = wait_for(lambda: "room post by 'Mock node'" in read_log(log_path), 10)
        text0 = chat_text(hwnd) if hwnd else ""
        check("room post author resolved", ok_auth and "\u043d\u0435 \u0441\u043e\u0448\u0451\u043b\u0441\u044f" not in text0)
        ok &= ok_auth

        text = chat_text(hwnd) if hwnd else ""
        ok_vis = wait_for(lambda: all(t in chat_text(hwnd) for t in HISTORY_TEXTS), 10)
        shown = [t for t in HISTORY_TEXTS if t in chat_text(hwnd)]
        check("posts visible in the chat", ok_vis, "%d/3" % len(shown))
        ok &= ok_vis

        mark = len(read_log(log_path))
        u.PostMessageW(hwnd, WM_COMMAND, ID_CHAT_LOGOUT, 0)
        ok_lo = wait_for(lambda: "room: logout sent to 'Mock room'" in read_log(log_path)[mark:], 10)
        check("room logout (0x1D)", ok_lo)
        ok &= ok_lo

        # the unread dot goes into a chat window that is not in front; the real path is
        # gated on focus, so the notification is delivered to the UI thread directly here
        main_fg = find_window("MeshCoreMainW", client.pid)
        u.SetForegroundWindow(main_fg)
        time.sleep(0.4)
        mark = len(read_log(log_path))
        u.PostMessageW(main_fg, 0x8000 + 16, 2, 0)                 # WM_APP+16 with the room
        ok_dot = wait_for(lambda: "chat: unread dot on 'Mock room'" in read_log(log_path)[mark:], 10)
        check("unread dot in the chat title", ok_dot)
        ok &= ok_dot

        # input history: two sends, then Up / Up / Down / Esc (эталон behaviour)
        entry = send_btn = None
        for h, cid in children(hwnd):
            if cid == ID_CHAT_INPUT:
                entry = h
            elif cid == ID_CHAT_SEND:
                send_btn = h
        ok_hist_input = False
        if entry and send_btn:
            for txt in ("history one", "history two"):
                u.SendMessageW(entry, WM_SETTEXT, 0, ctypes.c_wchar_p(txt))
                u.SendMessageW(send_btn, BM_CLICK, 0, 0)
                time.sleep(0.4)
            u.SendMessageW(entry, WM_KEYDOWN, VK_UP, 0)
            time.sleep(0.2)
            got1 = text_of(entry)
            u.SendMessageW(entry, WM_KEYDOWN, VK_UP, 0)
            time.sleep(0.2)
            got2 = text_of(entry)
            u.SendMessageW(entry, WM_KEYDOWN, VK_DOWN, 0)
            time.sleep(0.2)
            got3 = text_of(entry)
            u.SendMessageW(entry, WM_KEYDOWN, VK_ESCAPE, 0)
            time.sleep(0.2)
            got4 = text_of(entry)
            ok_hist_input = (got1 == "history two" and got2 == "history one" and
                             got3 == "history two" and got4 == "")
            check("input history up/down/esc", ok_hist_input,
                  "%r %r %r %r" % (got1, got2, got3, got4))
        ok &= ok_hist_input
        u.SendMessageW(entry, WM_SETTEXT, 0, ctypes.c_wchar_p(""))

        # the node answered both DMs (MSG_SENT + ACK): the delivery mark and the pending
        # table must both follow, otherwise the chat shows a "waiting" mark for ever
        ok_ack = wait_for(lambda: "ack tag=5a5a" in read_log(log_path), 6)
        ok_retired = wait_for(lambda: "ack tag=5a5a" in read_log(log_path) and
                              read_log(log_path).count("ack tag=5a5a") >= 2, 6)
        check("dm acked twice by the node", ok_ack and ok_retired)

        # IRC-style highlight: exactly one channel line names our node
        main_hw = find_window("MeshCoreMainW", client.pid)
        ok_men = wait_for(lambda: "chan #0: mention of 'Mock node'" in read_log(log_path), 10)
        ok_once = read_log(log_path).count("mention of 'Mock node'") == 1
        check("channel mention highlights once", ok_men and ok_once,
              "found=%d (the 'regex' line must not count)" % read_log(log_path).count("mention of"))
        ok &= ok_men and ok_once
        # the same line also keeps a rose band in the view (the atom carries the flag)
        ok_band = wait_for(lambda: "log: message names us, marked" in read_log(log_path), 5)
        check("the message that names us is marked", ok_band,
              "log: message names us, marked")
        ok &= ok_band
        # a mention gets the same toast a DM does: the speaker and the line, bottom right
        # the technical log records the notification size, never its text: the mention
        # body is 25 chars, the quote answer "yes, loud and clear" is 19 (the raw markup
        # line is 69 bytes, so 19 proves the markup was stripped before the toast)
        ok_toast = wait_for(lambda: "notify: toast from 'Peter' (25 chars)" in read_log(log_path), 6)
        check("a channel mention shows the same toast a DM does", ok_toast, "")
        ok &= ok_toast
        ok_quote = wait_for(lambda: "chan #0: quote of 'Mock node' (2 hops)"
                            in read_log(log_path), 6)
        check("a quote of our line notifies as a quote", ok_quote, "")
        ok &= ok_quote
        ok_qtoast = wait_for(lambda: "notify: toast from 'Peter' (19 chars)" in read_log(log_path), 6)
        check("the quote toast shows the answer, not the markup", ok_qtoast, "")
        ok &= ok_qtoast
        ok_who = wait_for(lambda: "|Peter|Mock node, are you there?" in read_log(hist_path), 10)
        check("channel sender parsed and stored", ok_who)
        ok &= ok_who

        # the frame's packed path length becomes "N hops" in the message header
        def channel_text():
            for h, _ in children(main_hw):
                if class_name(h) == "MeshCoreLog":
                    n = u.SendMessageW(h, WM_GETTEXTLENGTH, 0, 0)
                    buf = ctypes.create_unicode_buffer(n + 2)
                    u.SendMessageW(h, WM_GETTEXT, n + 1, buf)
                    if "from three hops" in buf.value:
                        return buf.value
            return ""
        ok_h3 = wait_for(lambda: "3 хопа" in channel_text(), 10)
        check("the header shows the hop count", ok_h3,
              "found '3 hops' = %d" % ("3 хопа" in channel_text()))
        ok &= ok_h3
        ok_h1 = "1 хоп" in channel_text() and "1 хопа" not in channel_text()
        check("one hop uses the singular", ok_h1)
        ok &= ok_h1
        # a frame without a path says so, so the header is never silent
        ok_h0 = "напрямую" in channel_text()
        check("a direct frame says 'direct'", ok_h0)
        ok &= ok_h0

        # a reaction to a channel line: counted on the live line (the mock computes the
        # same SHA-256/base32 hash the client does)
        ok_rxn = wait_for(lambda: "chan #0: reaction" in read_log(log_path), 10)
        check("channel reaction counted", ok_rxn,
              "line=%s" % ("chan #0: reaction" in read_log(log_path)))
        ok &= ok_rxn

        # the 235-byte line sent twice: shown once, the copy deduplicated by prefix
        ok_dd = wait_for(lambda: "chan #0: duplicate ts=" in read_log(log_path), 10)
        shown = sum(1 for l in read_log(hist_path).splitlines() if "|Peter|long line" in l)
        check("long line deduplicated by prefix", ok_dd and shown == 1,
              "dup=%d shown=%d" % (ok_dd, shown))
        ok &= ok_dd and shown == 1

        # slash commands never reach the air
        ok_cmd = False
        if entry and send_btn:
            mark = len(read_log(log_path))
            for cmdline, want in (("/help", "cmd: help"),
                                  ("/whois", "cmd: whois 'Mock room'"),
                                  ("/nonsense", "cmd: unknown '/nonsense'")):
                u.SendMessageW(entry, WM_SETTEXT, 0, ctypes.c_wchar_p(cmdline))
                u.SendMessageW(send_btn, BM_CLICK, 0, 0)
                time.sleep(0.3)
            tail = read_log(log_path)[mark:]
            ok_cmd = ("cmd: help" in tail and "cmd: whois 'Mock room'" in tail and
                      "cmd: unknown '/nonsense'" in tail and "dm -> " not in tail)
            check("slash commands stay local", ok_cmd,
                  "help=%d whois=%d unknown=%d sent=%d" %
                  ("cmd: help" in tail, "cmd: whois 'Mock room'" in tail,
                   "cmd: unknown" in tail, "dm -> " in tail))
        ok &= ok_cmd

        # The channel input holds two frames. Its frame size depends on the node name:
        # the mock calls itself "Mock node" (9 bytes), so 160-9-2 = 149 per frame, 298 total.
        fin = find_child_id(client.pid, 911)              # ID_EDIT_INPUT
        if fin:
            # the counter of THIS input's row: the process has three (chat, pane, channel)
            cnt = u.GetDlgItem(u.GetParent(fin), 998)     # ID_IN_COUNT
            if cnt:
                u.GetPropW.restype = ctypes.c_void_p
                u.GetPropW.argtypes = (ctypes.c_void_p, ctypes.c_wchar_p)
            mark = len(read_log(log_path))
            u.SendMessageW(fin, WM_SETTEXT, 0, ctypes.c_wchar_p("x" * 200))
            time.sleep(0.3)
            cnt_text = (text_of(cnt) or "").strip() if cnt else ""
            red = bool(u.GetPropW(cnt, "mcRed")) if cnt else False
            kept = len(text_of(fin) or "")
            ok_two = (kept == 200 and cnt_text.startswith("200/298 ") and red and
                      "trimmed" not in read_log(log_path)[mark:])
            check("200 bytes stay, counter 200/298 and red", ok_two,
                  "kept=%d counter=%r red=%d" % (kept, cnt_text, red))
            ok &= ok_two
            u.SendMessageW(fin, WM_SETTEXT, 0, ctypes.c_wchar_p("x" * 140))
            time.sleep(0.3)
            cnt_text = (text_of(cnt) or "").strip() if cnt else ""
            red = bool(u.GetPropW(cnt, "mcRed")) if cnt else False
            ok_red = cnt_text == "140/149" and not red
            check("140 bytes keep the counter black", ok_red,
                  "counter=%r red=%d" % (cnt_text, red))
            ok &= ok_red
            mark = len(read_log(log_path))
            u.SendMessageW(fin, WM_SETTEXT, 0, ctypes.c_wchar_p("y" * 400))
            time.sleep(0.3)
            kept = len(text_of(fin) or "")
            ok_trim = "input: trimmed to 298 bytes" in read_log(log_path)[mark:]
            check("over-limit input is cut to the two-frame limit",
                  ok_trim and kept == 298,
                  "kept=%d trimmed=%d" % (kept, ok_trim))
            ok &= ok_trim and kept == 298
            u.SendMessageW(fin, WM_SETTEXT, 0, ctypes.c_wchar_p(""))

        # the CLI panel: a ">" prompt and its own Up/Down history
        cli_in = find_child_id(client.pid, 916)           # ID_EDIT_CLI
        cli_prompt = find_child_id(client.pid, 999)       # ID_CLI_PROMPT
        if cli_in and cli_prompt:
            main_ch = find_window("MeshCoreMainW", client.pid)
            u.SendMessageW(cli_in, WM_SETTEXT, 0, ctypes.c_wchar_p("ver"))
            u.PostMessageW(main_ch, WM_COMMAND, 917, 0)   # ID_BTN_CLI
            time.sleep(0.5)
            u.SendMessageW(cli_in, WM_KEYDOWN, 0x26, 0)   # VK_UP
            time.sleep(0.3)
            got = (text_of(cli_in) or "").strip()
            ok_cli = (text_of(cli_prompt) or "").strip() == ">" and got == "ver"
            check("cli: prompt and Up history", ok_cli,
                  "prompt=%r field=%r" % ((text_of(cli_prompt) or "").strip(), got))
            ok &= ok_cli
            # a command longer than one frame is clamped, not sent as a frame the node drops
            u.SendMessageW(cli_in, WM_SETTEXT, 0, ctypes.c_wchar_p("ver" + " " * 200))
            u.PostMessageW(main_ch, WM_COMMAND, 917, 0)
            ok_cut = wait_for(lambda: "cli: text cut from 203 to 171 bytes" in read_log(log_path), 6)
            check("cli: long command clamped to one frame", ok_cut)
            ok &= ok_cut
        else:
            check("cli: prompt and Up history", False, "no CLI input/prompt")
            ok = False

        # the channel menu: /join, /leave and the selector following the node
        cb = find_child_id(client.pid, ID_CHAN_COMBO)
        before = u.SendMessageW(cb, 0x0146, 0, 0) if cb else 0     # CB_GETCOUNT
        fin = find_child_id(client.pid, ID_EDIT_INPUT)
        ok_join = False
        if fin and cb:
            u.SendMessageW(fin, WM_SETTEXT, 0, ctypes.c_wchar_p("/join #testchan"))
            mark = len(read_log(log_path))
            u.PostMessageW(find_window("MeshCoreMainW", client.pid), WM_COMMAND, ID_BTN_SEND, 0)
            ok_join = wait_for(lambda: "cmd: join '#testchan' slot=" in read_log(log_path)[mark:], 10)
            wait_for(lambda: "chan[1] '#testchan'" in read_log(log_path)[mark:], 10)
            after = u.SendMessageW(cb, 0x0146, 0, 0)
            buf = ctypes.create_unicode_buffer(128)
            u.SendMessageW(cb, 0x0149, 0, ctypes.cast(buf, ctypes.c_void_p))   # CB_GETLBTEXT 0
            names = []
            for i in range(after):
                b2 = ctypes.create_unicode_buffer(128)
                u.SendMessageW(cb, 0x0148, i, ctypes.cast(b2, ctypes.c_void_p))  # CB_GETLBTEXT
                names.append(b2.value)
            joined_in_combo = any("#testchan" in n for n in names)
            check("channel menu: /join adds and selects", ok_join and after == before + 1 and joined_in_combo,
                  "count %d -> %d, %r" % (before, after, names))
            ok &= ok_join and after == before + 1 and joined_in_combo
            u.PostMessageW(find_window("MeshCoreMainW", client.pid), WM_COMMAND, ID_BTN_SEND, 0)
            ok_view = wait_for(lambda: "chan: view #1" in read_log(log_path)[mark:], 10)
            check("channel menu: /join switches the view", ok_view)
            ok &= ok_view
            ok_unread = wait_for(lambda: "chan #0: 1 message(s) not shown" in read_log(log_path)[mark:], 10)
            check("channel menu: other channels count as unread", ok_unread)
            ok &= ok_unread
        else:
            check("channel menu: /join adds and selects", False, "no combo/input")
            ok = False

        if fin:
            mark = len(read_log(log_path))
            u.SendMessageW(fin, WM_SETTEXT, 0, ctypes.c_wchar_p("/leave"))
            u.PostMessageW(find_window("MeshCoreMainW", client.pid), WM_COMMAND, ID_BTN_SEND, 0)
            dlg = 0
            deadline = time.time() + 6
            while time.time() < deadline and not dlg:
                dlg = find_window("MeshCoreMsgBoxW", client.pid)
                if not dlg:
                    time.sleep(0.2)
            if dlg:
                u.PostMessageW(dlg, WM_COMMAND, 1400, 0)     # ID_MB_OK
            ok_leave = wait_for(lambda: "cmd: leave #" in read_log(log_path)[mark:], 10)
            check("channel menu: /leave asks and deletes", ok_leave, "dialog=%s" % bool(dlg))
            ok &= ok_leave
            ok_back = wait_for(lambda: "chan: view #0" in read_log(log_path)[mark:], 10)
            check("channel menu: /leave returns to #0", ok_back)
            ok &= ok_back
            # the reload of #0 must re-attach the reaction from the history file
            ok_rxn2 = wait_for(lambda: "history: reaction" in read_log(log_path)[mark:], 6)
            check("channel reaction survives the view switch", ok_rxn2,
                  "reload=%d" % ("history: reaction" in read_log(log_path)[mark:]))
            ok &= ok_rxn2

        main_ch = find_window("MeshCoreMainW", client.pid)
        mark = len(read_log(log_path))
        u.PostMessageW(main_ch, WM_COMMAND, 966, 0)          # restore the public channel
        ok_pub = wait_for(lambda: "chan[0]: public channel restored" in read_log(log_path)[mark:], 10)
        check("channel menu: public #0 restored", ok_pub)
        ok &= ok_pub

        # the documented hashtag key for "#test" is 9cd8fcf22a47333b...
        if fin:
            mark = len(read_log(log_path))
            u.SendMessageW(fin, WM_SETTEXT, 0, ctypes.c_wchar_p("/join #test"))
            u.PostMessageW(find_window("MeshCoreMainW", client.pid), WM_COMMAND, ID_BTN_SEND, 0)
            ok_vec = wait_for(lambda: "name='#test' key=9cd8fcf22a47333b" in read_log(log_path)[mark:], 10)
            check("hashtag key matches the spec vector", ok_vec)
            ok &= ok_vec

        # flood guard: two messages back to back, the second must be refused
        if fin:
            mark = len(read_log(log_path))
            u.SendMessageW(fin, WM_SETTEXT, 0, ctypes.c_wchar_p("flood one"))
            u.PostMessageW(find_window("MeshCoreMainW", client.pid), WM_COMMAND, ID_BTN_SEND, 0)
            time.sleep(0.4)
            u.SendMessageW(fin, WM_SETTEXT, 0, ctypes.c_wchar_p("flood two"))
            u.PostMessageW(find_window("MeshCoreMainW", client.pid), WM_COMMAND, ID_BTN_SEND, 0)
            ok_rate = wait_for(lambda: "chan: rate limited" in read_log(log_path)[mark:], 5)
            check("channel flood guard", ok_rate)
            ok &= ok_rate

        # 151..300 bytes: the client sends exactly two frames for one press
        if fin:
            mark = len(read_log(log_path))
            u.SendMessageW(fin, WM_SETTEXT, 0, ctypes.c_wchar_p("z" * 200))
            u.PostMessageW(find_window("MeshCoreMainW", client.pid), WM_COMMAND, ID_BTN_SEND, 0)
            ok_two = wait_for(lambda: sum(1 for l in read_log(log_path)[mark:].splitlines()
                                          if "chan send: #" in l) == 2, 10)
            check("a 200-byte message goes out as two frames", ok_two,
                  "%d frame(s)" % sum(1 for l in read_log(log_path)[mark:].splitlines()
                                      if "chan send: #" in l))
            ok &= ok_two

        mark = len(read_log(log_path))
        u.PostMessageW(main_ch, WM_COMMAND, ID_CHAN_MENU_REF, 0)
        ok_ref = wait_for(lambda: "chan: asked for" in read_log(log_path)[mark:], 10)
        check("channel menu: refresh", ok_ref)
        ok &= ok_ref
        mark = len(read_log(log_path))
        u.PostMessageW(main_ch, WM_COMMAND, ID_CHAN_MENU_SET, 0)
        ok_set = wait_for(lambda: "settings: window opened (tab 6)" in read_log(log_path)[mark:], 10)
        check("channel menu: opens the Каналы tab", ok_set)
        ok &= ok_set
        stw = find_window("MeshCoreSettingsW", client.pid)
        if stw:
            u.PostMessageW(stw, WM_CLOSE, 0, 0)
            time.sleep(0.4)

        ok_hist = wait_for(lambda: sum(1 for l in read_log(hist_path).splitlines()
                                       if ROOM_PREFIX in l and "Mock room:" in l) >= 3, 10)
        stored_lines = sum(1 for l in read_log(hist_path).splitlines()
                           if ROOM_PREFIX in l and "Mock room:" in l)
        check("posts stored in history", ok_hist, "%d/3 lines" % stored_lines)
        ok &= ok_hist

        # failure branch: a wrong password must come back as 0x86 and be shown as such.
        # "Login with the password from the input" (id 973) reads the chat's input field.
        entry = None
        for h, cid in children(hwnd):
            if cid == ID_CHAT_INPUT:
                entry = h
                break
        ok5 = False
        if entry:
            u.SendMessageW(entry, WM_SETTEXT, 0, ctypes.c_wchar_p("wrong"))
            u.SendMessageW(hwnd, WM_COMMAND, ID_LOGIN_PROMPT, 0)
            ok5 = wait_for(lambda: "room: login FAILED" in read_log(log_path), 15)
        check("wrong password rejected", ok5)
        ok &= ok5

        # contact menu actions: reset the path and delete a contact through the same
        # WM_COMMAND the context menu posts (index in lp). Deleting shifts every chat
        # after it, so the follow-up send proves the chat still points at the right peer.
        main_hwnd = find_window("MeshCoreMainW", client.pid)
        mark = len(read_log(log_path))
        u.PostMessageW(main_hwnd, WM_COMMAND, 9003, 1)          # "Mock node" is index 1
        ok10 = wait_for(lambda: "path reset for 'Mock node'" in read_log(log_path)[mark:], 10)
        check("contact path reset", ok10)
        ok &= ok10

        u.PostMessageW(main_hwnd, WM_COMMAND, 9004, 1)          # delete, needs confirmation
        dlg = 0
        deadline = time.time() + 6
        while time.time() < deadline and not dlg:
            dlg = find_window("MeshCoreMsgBoxW", client.pid)
            if not dlg:
                time.sleep(0.2)
        if dlg:
            u.PostMessageW(dlg, WM_COMMAND, 1400, 0)            # ID_MB_OK
        ok11 = wait_for(lambda: "contact: removed" in read_log(log_path)[mark:], 10)
        check("contact deleted", ok11, "dialog=%s" % bool(dlg))
        ok &= ok11

        chat = find_window("MeshCoreChatW", client.pid)
        entry = send_btn = None
        for h, cid in children(chat) if chat else []:
            if cid == ID_CHAT_INPUT:
                entry = h
            elif cid == ID_CHAT_SEND:
                send_btn = h
        if entry and send_btn:
            mark = len(read_log(log_path))
            u.SendMessageW(entry, WM_SETTEXT, 0, ctypes.c_wchar_p("after delete"))
            u.SendMessageW(send_btn, BM_CLICK, 0, 0)
        ok12 = wait_for(lambda: any("dm -> Mock room (attempt 0" in l and ": 12 bytes" in l
                                    for l in read_log(log_path)[mark:].splitlines()), 10)
        check("chat kept the right peer", ok12)
        ok &= ok12

        # Info tab: 0x14 (battery/storage) and 0x38 (core/radio/packet stats)
        main_hwnd = find_window("MeshCoreMainW", client.pid)
        mark = len(read_log(log_path))
        u.PostMessageW(main_hwnd, WM_COMMAND, 903, 0)          # ID_TAB_INFO
        ok13 = wait_for(lambda: "info: packets recv=1234 sent=456" in read_log(log_path)[mark:], 15)
        check("info: stats requested", ok13)
        ok &= ok13
        st = find_child_id(client.pid, 1200)                   # ID_INFO_TEXT
        text = ""
        if st:
            n = u.SendMessageW(st, WM_GETTEXTLENGTH, 0, 0)
            buf = ctypes.create_unicode_buffer(n + 2)
            u.SendMessageW(st, WM_GETTEXT, n + 1, buf)
            text = buf.value
        shown = [s for s in ("4.05", "312 / 1024", "1234", "SF7") if s in text]
        check("info: figures rendered", len(shown) == 4, "%d/4" % len(shown))
        ok &= len(shown) == 4

        # status request to the repeater (index 0): the answer must open its chat by the
        # UI thread (the reader thread must not create windows) and show the text there
        mark = len(read_log(log_path))
        u.PostMessageW(main_hwnd, WM_COMMAND, 9005, 0)
        ok14 = wait_for(lambda: "status: 'Mock repeater'" in read_log(log_path)[mark:], 15)
        rep_line = [l for l in read_log(log_path)[mark:].splitlines() if "status: 'Mock repeater'" in l]
        ok14 = ok14 and bool(rep_line) and "rx 7 s" in rep_line[-1] and "cerr 3" in rep_line[-1]
        check("status answer received", ok14,
              (rep_line[-1].split("status: ")[-1][:70] if rep_line else ""))
        ok &= ok14
        chats = windows_of("MeshCoreChatW", client.pid)
        ok15 = any("4.05 V" in chat_text(h) for h in chats)
        check("status shown in the chat", ok15, "%d chat windows" % len(chats))
        ok &= ok15

        # trace: the answer carries the tag back, two hops and three SNR values
        mark = len(read_log(log_path))
        u.PostMessageW(main_hwnd, WM_COMMAND, 9006, 0)
        ok16 = wait_for(lambda: "trace from Mock repeater: 4 hop(s), 8 hash byte(s) of 2, "
                                "hashes=a1b2c3d4e5f60718" in read_log(log_path)[mark:], 15)
        check("trace answer received", ok16)
        ok &= ok16
        chats = windows_of("MeshCoreChatW", client.pid)
        ok17 = any("SNR 8.50" in chat_text(h) and "a1b2c3d4e5f60718" in chat_text(h)
                   for h in chats)
        check("trace shown in the chat", ok17, "%d chat windows" % len(chats))
        ok &= ok17

        # history search: the bar inside the chat drives the loaded scroll
        room_chat = None
        for h in windows_of("MeshCoreChatW", client.pid):
            if "Mock room:" in chat_text(h):
                room_chat = h
        ok18 = ok19 = False
        if room_chat:
            u.PostMessageW(room_chat, WM_COMMAND, 949, 0)          # ID_CHAT_SEARCH
            q = 0
            deadline = time.time() + 5
            while time.time() < deadline and not q:
                q = find_child_in(room_chat, 1300)                 # ID_CHAT_FIND
                if not q:
                    time.sleep(0.2)
            if q:
                u.SendMessageW(q, WM_SETTEXT, 0, ctypes.c_wchar_p("SECOND"))
                mark = len(read_log(log_path))
                u.PostMessageW(room_chat, WM_COMMAND, 1302, 0)     # ID_CHAT_FIND_NEXT
                ok18 = wait_for(lambda: "search: match 1 of 1 at" in read_log(log_path)[mark:], 5)
                ok19 = wait_for(lambda: "log: goto offset=" in read_log(log_path)[mark:], 5)
                # the arrows in the find bar step through the matches (VK_DOWN=0x28, VK_UP=0x26)
                mark_a = len(read_log(log_path))
                u.PostMessageW(q, WM_KEYDOWN, VK_DOWN, 0)
                ok_a1 = wait_for(lambda: "search: match" in read_log(log_path)[mark_a:], 5)
                mark_a = len(read_log(log_path))
                u.PostMessageW(q, WM_KEYDOWN, VK_UP, 0)
                ok_a2 = wait_for(lambda: "search: match" in read_log(log_path)[mark_a:], 5)
                u.PostMessageW(room_chat, WM_COMMAND, 1303, 0)     # ID_CHAT_FIND_CLOSE
        check("search finds in the scroll", ok18)
        ok &= ok18
        check("search scrolls the log", ok19)
        ok &= ok19
        check("Down steps to the next match", ok_a1)
        ok &= ok_a1
        check("Up steps to the previous match", ok_a2)
        ok &= ok_a2

        # heal phase: contacts arriving without CONTACT_END (a dump cut off by a dropped
        # link) must not leave the tree empty - the tick rebuilds it from what it has.
        close_client(client)
        mock_out.append(stop_server(server))
        server = subprocess.Popen([sys.executable, "-u", os.path.join(HERE, "mock_companion.py"),
                                   "--port", str(PORT), "--no-end"],
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        time.sleep(0.8)
        mark = len(read_log(log_path))
        client = subprocess.Popen([os.path.join(RUN, "noconnect.exe"), "--allow-multi"], cwd=RUN)
        ok6 = wait_for(lambda: "tree: heal" in read_log(log_path)[mark:], 55)
        check("tree healed without END", ok6)
        ok &= ok6
        ok7 = wait_for(lambda: "tree: 3 of 3 contacts shown" in read_log(log_path)[mark:], 10)
        check("tree shows the contacts", ok7)
        ok &= ok7

        # queue phase: messages that queued while the app was closed must all be pulled,
        # one CMD_SYNC_NEXT_MESSAGE each, until NO_MORE_MESSAGES.
        close_client(client)
        mock_out.append(stop_server(server))
        server = subprocess.Popen([sys.executable, "-u", os.path.join(HERE, "mock_companion.py"),
                                   "--port", str(PORT), "--queue", "3", "--hops", "3", "--dup"],
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        time.sleep(0.8)
        mark = len(read_log(log_path))
        client = subprocess.Popen([os.path.join(RUN, "noconnect.exe"), "--allow-multi"], cwd=RUN)
        ok8 = wait_for(lambda: read_log(log_path)[mark:].count("dm from " + QUEUE_PREFIX) >= 3, 25)
        got = read_log(log_path)[mark:].count("dm from " + QUEUE_PREFIX)
        check("queued messages pulled", ok8, "%d/3" % got)
        ok &= ok8
        ok_hops = wait_for(lambda: "dm from " + QUEUE_PREFIX + " hops=3" in read_log(log_path)[mark:], 10)
        check("hop count parsed", ok_hops)
        ok &= ok_hops
        ok_dup = wait_for(lambda: "duplicate" in read_log(log_path)[mark:], 10)
        got_lines = read_log(log_path)[mark:].count("dm from " + QUEUE_PREFIX)
        check("duplicate message ignored", ok_dup, "%d dm lines" % got_lines)
        ok &= ok_dup
        # relayed messages carry the hop count on the author line in the UI. Since 14.11.2026 an
        # incoming DM no longer opens its own window (tray + badge instead), so the test opens
        # that conversation the way a user does: the contact menu's "open chat" (9010) with the
        # contact's index, read from the client's own offline cache.
        try:
            with open(os.path.join(RUN, "noconnect-contacts.txt"), "r", encoding="utf-8",
                      errors="replace") as fh:
                names = [ln.split() for ln in fh if ln.startswith("contact ")]
            idx = [i for i, parts in enumerate(names) if parts[1].startswith(QUEUE_PREFIX)]
            if idx:
                mw = windows_of("MeshCoreMainW", client.pid)
                if mw:
                    u.PostMessageW(mw[0], WM_COMMAND, 9010, idx[0])
                wait_for(lambda: len(windows_of("MeshCoreChatW", client.pid)) > 1, 5)
        except OSError:
            pass
        chats = windows_of("MeshCoreChatW", client.pid)
        ok_hop_ui = any("\u00b7 3" in chat_text(h) for h in chats)
        check("hops shown on the message", ok_hop_ui, "%d chat windows" % len(chats))
        ok &= ok_hop_ui
        ok9 = wait_for(lambda: "queue: empty" in read_log(log_path)[mark:], 10)
        check("queue drained to empty", ok9)
        ok &= ok9

        # pane find bar: the same bar, opened by the pane's magnifier (chat beside the list)
        close_client(client)
        mock_out.append(stop_server(server))
        server = subprocess.Popen([sys.executable, "-u", os.path.join(HERE, "mock_companion.py"),
                                   "--port", str(PORT)],
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        time.sleep(0.8)
        mark = len(read_log(log_path))
        client = subprocess.Popen([os.path.join(RUN, "noconnect.exe"), "--allow-multi",
                                   "--pane-tabs", "--open=" + ROOM_PREFIX], cwd=RUN)
        ok20 = wait_for(lambda: "pane: tab opened" in read_log(log_path)[mark:], 20)
        check("pane tab opened", ok20)
        ok &= ok20
        main_hwnd = find_window("MeshCoreMainW", client.pid)
        u.PostMessageW(main_hwnd, WM_COMMAND, 1314, 0)            # the magnifier
        ok21 = wait_for(lambda: "search: pane bar shown" in read_log(log_path)[mark:], 5)
        check("pane find bar opens", ok21)
        ok &= ok21
        q = find_child_id(client.pid, 1310)                      # ID_PANE_FIND
        if q:
            u.SendMessageW(q, WM_SETTEXT, 0, ctypes.c_wchar_p("Mock room"))
        mark2 = len(read_log(log_path))
        u.PostMessageW(main_hwnd, WM_COMMAND, 1312, 0)           # ID_PANE_FIND_NEXT
        ok22 = wait_for(lambda: "search: match" in read_log(log_path)[mark2:], 5)
        check("pane find jumps in the log", ok22)
        ok &= ok22

        # a context-menu reply goes to the pane tab that shows that conversation: telemetry
        # used to be written only to g_chats[ci].hwndRich (a separate window that pane mode
        # never creates), so asking showed nothing at all
        ci_node = contact_index(QUEUE_PREFIX)
        if ci_node >= 0:
            u.PostMessageW(main_hwnd, WM_COMMAND, 9010, ci_node)  # open/activate its tab
            time.sleep(0.8)
            mark5 = len(read_log(log_path))
            u.PostMessageW(main_hwnd, WM_COMMAND, 9011, ci_node)  # telemetry
            ok_tm = wait_for(lambda: "telemetry from Mock node" in read_log(log_path)[mark5:], 10)
            pane = "".join(text_of(h) for h, _ in children(main_hwnd)
                           if class_name(h) == "MeshCoreLog")
            shown = pane.count("21.5")
            check("telemetry reply reaches the pane tab", ok_tm and shown == 1,
                  "reply=%s copies=%d" % (ok_tm, shown))
            ok &= (ok_tm and shown)
        else:
            check("telemetry reply reaches the pane tab", False, "no Mock node index")
            ok = False

        # back to the room: the telemetry check above activated the node's tab, and the
        # Enter check types into whichever conversation is on screen
        ci_room2 = contact_index(ROOM_PREFIX)
        if ci_room2 >= 0:
            u.PostMessageW(main_hwnd, WM_COMMAND, 9010, ci_room2)
            time.sleep(0.6)

        # Enter in the pane's input sends, like in the chat window
        pin = find_child_id(client.pid, 981)                      # ID_PANE_IN
        ok23 = False
        if pin:
            u.SendMessageW(pin, WM_SETTEXT, 0, ctypes.c_wchar_p("pane enter"))
            mark3 = len(read_log(log_path))
            u.PostMessageW(pin, WM_KEYDOWN, VK_RETURN, 0)
            ok23 = wait_for(lambda: any("dm -> Mock room (attempt 0" in l and ": 10 bytes" in l
                                        for l in read_log(log_path)[mark3:].splitlines()), 10)
        check("pane input sends on Enter", ok23, "input=%s" % bool(pin))
        ok &= ok23
        if pin:
            mark4 = len(read_log(log_path))
            u.SendMessageW(pin, WM_SETTEXT, 0, ctypes.c_wchar_p("/clear"))
            u.PostMessageW(pin, WM_KEYDOWN, VK_RETURN, 0)
            ok24 = wait_for(lambda: "cmd: clear" in read_log(log_path)[mark4:], 10)
            check("slash command clears the pane log", ok24)
            ok &= ok24

        # node settings phase: a fresh client, the window reads six values, writes one,
        # reads it back. It gets its own session so the reads cannot collide with the
        # earlier checks.
        close_client(client)
        mock_out.append(stop_server(server))
        server = subprocess.Popen([sys.executable, "-u", os.path.join(HERE, "mock_companion.py"),
                                   "--port", str(PORT)],
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        time.sleep(0.8)
        mark = len(read_log(log_path))
        client = subprocess.Popen([os.path.join(RUN, "noconnect.exe"), "--allow-multi"], cwd=RUN)
        wait_for(lambda: "contacts sync done: 3" in read_log(log_path)[mark:], 20)
        main_hwnd = find_window("MeshCoreMainW", client.pid)
        u.PostMessageW(main_hwnd, WM_COMMAND, 921, 0)      # the table, again
        time.sleep(1.5)
        # the node settings window: read six values, write one, read it back
        mark_set = len(read_log(log_path))
        repi2 = contact_index("111111111111")
        u.PostMessageW(main_hwnd, WM_COMMAND, 9015, repi2)
        time.sleep(1.0)
        card2 = find_window("MeshCoreRoomW", client.pid)
        u.PostMessageW(card2, WM_COMMAND, 248, 0)
        ns = 0
        for _ in range(20):
            ns = find_window("MeshCoreNodeSetW", client.pid)
            if ns:
                break
            time.sleep(0.25)
        ok_ns = bool(ns)
        fields = {}
        if ok_ns:
            deadline = time.time() + 60
            while time.time() < deadline:
                if text_of(find_child_in(ns, 14)).startswith("\u043f\u0440\u043e\u0447\u0438\u0442\u0430\u043d\u043e"):
                    break
                time.sleep(0.4)
            for fid in (20, 21, 22, 23, 40, 41, 42, 46, 50, 52, 57, 61):
                fields[fid] = text_of(find_child_in(ns, fid))
            ok_ns = (fields.get(20) == "869.6179809" and fields.get(21) == "62.5" and
                     fields.get(22) == "8" and fields.get(23) == "5" and
                     fields.get(40) == "22" and fields.get(41) == "1.0" and
                     fields.get(42) == "on" and fields.get(46) == "50.0" and
                     fields.get(50) == "off" and fields.get(52) == "0" and
                     fields.get(57) == "on" and fields.get(61) == "mock-owner")
        check("node settings read the six tunables", ok_ns, "%r" % (fields,))
        ok &= ok_ns

        # nothing changed: the write button says so and sends nothing
        ok_noch = False
        if ok_ns:
            u.PostMessageW(ns, WM_COMMAND, 11, 0)
            ok_noch = wait_for(
                lambda: "\u0438\u0437\u043c\u0435\u043d\u0435\u043d\u0438\u0439 \u043d\u0435\u0442"
                        in text_of(find_child_in(ns, 14)), 5)
        check("node settings: nothing to write", ok_noch)
        ok &= ok_noch

        # one changed value: confirm the dialog, see the command and the fresh value
        ok_wr = False
        if ok_ns:
            tx = find_child_in(ns, 40)
            tbuf = ctypes.create_unicode_buffer("17")
            u.SendMessageW(tx, 0x000C, 0, ctypes.byref(tbuf))
            u.PostMessageW(ns, WM_COMMAND, 11, 0)
            dlg = 0
            deadline = time.time() + 15
            while time.time() < deadline and not dlg:
                dlg = find_window("#32770", client.pid)   # the client's own MessageBox
                if not dlg:
                    time.sleep(0.2)
            if dlg:
                u.PostMessageW(dlg, WM_COMMAND, 6, 0)      # IDYES
                time.sleep(0.5)
                if find_window("#32770", client.pid):
                    u.PostMessageW(dlg, WM_COMMAND, 6, 0)
            ok_wr = wait_for(lambda: "node settings: set tx 17" in read_log(log_path)[mark_set:], 10)
            deadline = time.time() + 60
            while ok_wr and time.time() < deadline:
                if text_of(find_child_in(ns, 40)) == "17":
                    break
                time.sleep(0.4)
            # the field shows what the node reported on the fresh read, not what we typed
            ok_wr = ok_wr and text_of(find_child_in(ns, 40)) == "17"
        check("node settings write goes out and is read back", ok_wr,
              "%r" % (text_of(find_child_in(ns, 40)) if ok_ns else "",))
        ok &= ok_wr
        if ns:
            u.PostMessageW(ns, 0x0010, 0, 0)          # WM_CLOSE: no timer left behind
            time.sleep(0.5)

        # roles phase: a room and a plain node must keep their own paths untouched by the
        # node/repeater work - a room keeps its card, owner panel, USB console and air CLI,
        # a plain node keeps its text status and trace and must not grow a node card
        close_client(client)
        mock_out.append(stop_server(server))
        server = subprocess.Popen([sys.executable, "-u", os.path.join(HERE, "mock_companion.py"),
                                   "--port", str(PORT)],
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        time.sleep(0.8)
        mark = len(read_log(log_path))
        client = subprocess.Popen([os.path.join(RUN, "noconnect.exe"), "--allow-multi"], cwd=RUN)
        wait_for(lambda: "contacts sync done: 3" in read_log(log_path)[mark:], 20)
        main_hwnd = find_window("MeshCoreMainW", client.pid)
        room_i = contact_index(ROOM_PREFIX)
        node_i = contact_index("222222222222")

        u.PostMessageW(main_hwnd, WM_COMMAND, 9015, room_i)
        time.sleep(1.2)
        rcard = find_window("MeshCoreRoomW", client.pid)
        rcap = ""
        if rcard:
            rcb = ctypes.create_unicode_buffer(64)
            u.GetWindowTextW(rcard, rcb, 64)
            rcap = rcb.value
        ok_rc = bool(rcard) and rcap == "\u041a\u043e\u043c\u043d\u0430\u0442\u0430"
        check("room: card still opens as a room", ok_rc, "caption=%r" % rcap)
        ok &= ok_rc

        u.PostMessageW(main_hwnd, WM_COMMAND, 9017, room_i)
        time.sleep(1.0)
        ok_ow2 = bool(find_window("MeshCoreOwnerW", client.pid))
        check("room: owner panel still opens", ok_ow2)
        ok &= ok_ow2

        u.PostMessageW(main_hwnd, WM_COMMAND, 9035, room_i)
        time.sleep(1.0)
        ok_cons2 = bool(find_window("MeshCoreRcsW", client.pid))
        check("room: USB console still opens", ok_cons2)
        ok &= ok_cons2

        u.PostMessageW(main_hwnd, WM_COMMAND, 9036, room_i)
        time.sleep(1.0)
        rcli2 = find_window("MeshCoreRoomCliW", client.pid)
        ok_rcli2 = bool(rcli2)
        check("room: air CLI still opens", ok_rcli2)
        ok &= ok_rcli2

        # a plain node: no card and no settings, and the ASCII answer keeps working
        if rcard:
            u.PostMessageW(rcard, 0x0010, 0, 0)          # WM_CLOSE the room's card first
            time.sleep(0.5)
        u.PostMessageW(main_hwnd, WM_COMMAND, 9015, node_i)
        time.sleep(1.2)
        ok_nocard = not find_window("MeshCoreRoomW", client.pid)
        check("plain node: no card appears", ok_nocard)
        ok &= ok_nocard

        mark2 = len(read_log(log_path))
        u.PostMessageW(main_hwnd, WM_COMMAND, 9005, node_i)
        ok_nstat = wait_for(lambda: "status from Mock node: uptime:" in read_log(log_path)[mark2:], 20)
        check("plain node: text status still parsed", ok_nstat,
              read_log(log_path)[mark2:][-90:] if not ok_nstat else "")
        ok &= ok_nstat

        mark3 = len(read_log(log_path))
        u.PostMessageW(main_hwnd, WM_COMMAND, 9006, node_i)
        ok_ntr = wait_for(lambda: "trace from Mock node" in read_log(log_path)[mark3:], 20)
        check("plain node: trace still answers", ok_ntr)
        ok &= ok_ntr

        mock_out.append(stop_server(server))
        print("--- mock said:")
        for out in mock_out:
            for line in out.splitlines():
                print("   " + line)
    finally:
        close_client(client)
        if server.poll() is None:
            server.terminate()
    print("checks=%d passed=%d" % (len(results), sum(1 for r in results if r)))
    print("ok=%d" % (1 if ok else 0))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
