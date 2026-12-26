# -*- coding: utf-8 -*-
"""Settings window: tabs and the node policies / actions inside it.

    python dev/harness/run_settings.py

Starts the mock companion on 127.0.0.1:5098, the client against it, then drives the
settings window the way a user would (tab clicks, a policy checkbox, the auto-advert
combo, the action buttons, the footer "Применить") and checks the results in the
client log and in the mock's output:

  * all six tabs switch
  * "Применить политики" with nothing changed says so and sends no frame
  * a changed policy goes out as 0x26 (ack=0) and the mock sees it
  * the auto-advert combo enables 12 h and announces immediately
  * the actions tab sends an advert and sets the node clock
  * the footer "Применить" does not hang up an unchanged connection
  * the region field still takes an arbitrary scope
"""
import ctypes
import ctypes.wintypes as w
import os
import shutil
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
EXE = os.environ.get("MC_EXE", os.path.join(REPO, "noconnect.exe"))
RUN = os.path.join(HERE, "run-settings")
PORT = 5099

u = ctypes.windll.user32
WM_COMMAND = 0x0111
WM_SETTEXT = 0x000C
WM_CLOSE = 0x0010
WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0201, 0x0202
BM_CLICK = 0x00F5
CB_SETCURSEL = 0x014E
CBN_SELCHANGE = 1
TCN_SELCHANGE = 0

ID_SET_OPEN = 1003
ID_SET_WIFI = 1001
ID_SET_WIFI_SSID = 1030
ID_SET_WIFI_PWD = 1031
ID_SET_WIFI_PS = 1032
ID_SET_WIFI_READ = 1034
ID_SET_WIFI_STATE = 1035
ID_SET_CONN = 1002
ID_SET_TAB = 1017
ID_SET_APPLY_ALL = 1026
ID_SET_SCOPE = 1013
ID_SET_APPLY_SCOPE = 1014
ID_SET_POL_ACKS = 1050
ID_SET_ADVH = 1055
ID_SET_HASHMODE = 1028
ID_SET_AA_SENSOR = 1039
ID_SET_AA_OVERWRITE = 1029
ID_SET_CH_LIST = 1056
ID_SET_CH_NAME = 1057
ID_SET_CH_SECRET = 1058
ID_SET_CH_SAVE = 1059
ID_SET_CH_DEL = 1068
ID_SET_CH_REFRESH = 1069
ID_SET_RADIO_REPEAT = 1066
ID_SET_LANG = 1084
ID_SET_TIPS = 1142
ID_SET_BLE = 1102
ID_SET_BLE_DEV = 1111
ID_SET_HUB_LIST = 1123
LBN_SELCHANGE = 1
ID_SET_AA_APPLY = 1005
ID_SET_ACT_ADVERT = 1080
ID_SET_ACT_REBOOT = 1082
ID_SET_ACT_TIME = 1081
ID_TRAY_EXIT = 934

results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    d = detail if isinstance(detail, str) else str(detail)
    print("  %-32s %-14s %s" % (name, "ok" if ok else "FAIL",
                                d.encode("ascii", "backslashreplace").decode("ascii")))
    return bool(ok)


def read_log(path):
    try:
        with open(path, "rb") as f:
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def wait_for(pred, timeout):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(0.2)
    return False


def class_name(h):
    b = ctypes.create_unicode_buffer(128)
    u.GetClassNameW(h, b, 128)
    return b.value


def find_window(cls):
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
    def cb(h, l):
        if class_name(h) == cls:
            pid = w.DWORD()
            u.GetWindowThreadProcessId(h, ctypes.byref(pid))
            if pid.value == client.pid:
                found.append(h)
        return True

    u.EnumWindows(cb, 0)
    return found[0] if found else 0


def pump_mock(timeout=0.0):
    """Let the reader thread swallow what the mock has printed."""
    if timeout:
        time.sleep(timeout)


def text_of(h):
    if not h:
        return ""
    n = u.SendMessageW(h, 0x000E, 0, 0)          # WM_GETTEXTLENGTH
    buf = ctypes.create_unicode_buffer(n + 2)
    u.SendMessageW(h, 0x000D, n + 1, buf)        # WM_GETTEXT
    return buf.value


def click(win, cid):
    u.SendMessageW(win, WM_COMMAND, cid, 0)


def post(win, cid):
    """async: needed when the command opens a modal box inside its own handler"""
    u.PostMessageW(win, WM_COMMAND, cid, 0)


def click_tab(st, idx):
    tab = u.GetDlgItem(st, ID_SET_TAB)
    x, y = idx * 80 + 40, 15        # tabs are TCM_SETITEMSIZE 62 wide
    lp = (y << 16) | x
    u.PostMessageW(tab, WM_LBUTTONDOWN, 1, lp)
    u.PostMessageW(tab, WM_LBUTTONUP, 0, lp)


def main():
    global client, server, buffered
    exe = EXE
    if not os.path.exists(exe):
        print("no noconnect.exe - build it first")
        return 1
    os.makedirs(RUN, exist_ok=True)
    shutil.copy2(exe, os.path.join(RUN, "noconnect.exe"))
    # the BLE row stays enabled only when the helper sits next to the client
    ble = os.path.join(REPO, "noconnect-ble.exe")
    if os.path.exists(ble):
        shutil.copy2(ble, os.path.join(RUN, "noconnect-ble.exe"))
    with open(os.path.join(RUN, "noconnect.ini"), "w", newline="\r\n") as f:
        f.write("host=127.0.0.1\nport=%d\nsound=0\n" % PORT)
    log_path = os.path.join(RUN, "noconnect.log")
    for name in ("noconnect.log", "noconnect-history.log"):
        try:
            os.remove(os.path.join(RUN, name))
        except OSError:
            pass

    server = subprocess.Popen([sys.executable, "-u", os.path.join(HERE, "mock_companion.py"),
                               "--port", str(PORT)],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    buffered = [""]

    def reader():
        for line in server.stdout:
            buffered[0] += line

    threading.Thread(target=reader, daemon=True).start()
    time.sleep(0.8)
    if server.poll() is not None:
        print("mock companion died")
        return 1
    client = subprocess.Popen([os.path.join(RUN, "noconnect.exe"), "--allow-multi"], cwd=RUN)

    ok = True
    try:
        ok &= check("client connected", wait_for(lambda: "handshake ok" in read_log(log_path), 20))
        pump_mock(2)

        u.PostMessageW(find_window("MeshCoreMainW"), WM_COMMAND, ID_SET_OPEN, 0)
        st = 0
        deadline = time.time() + 10
        while time.time() < deadline and not st:
            st = find_window("MeshCoreSettingsW")
            if not st:
                time.sleep(0.2)
        ok &= check("settings window opens", st != 0, "hwnd=%s" % st)
        if not st:
            return 1

        # Bluetooth LE row: off by default, and its fields follow the checkbox
        ble = u.GetDlgItem(st, ID_SET_BLE)
        ble_dev = u.GetDlgItem(st, ID_SET_BLE_DEV)
        ok &= check("ble: row present, fields off",
                    bool(ble) and bool(ble_dev) and not u.IsWindowEnabled(ble_dev))
        u.SendMessageW(ble, BM_CLICK, 0, 0)
        ok &= check("ble: fields follow the checkbox", bool(u.IsWindowEnabled(ble_dev)))
        u.SendMessageW(ble, BM_CLICK, 0, 0)
        ok &= check("ble: unchecked again, fields off", not u.IsWindowEnabled(ble_dev))

        for i in range(7):
            click_tab(st, i)
            wait_for(lambda i=i: ("settings: tab %d" % i) in read_log(log_path), 2)
        ok &= check("all seven tabs switch", wait_for(lambda: "settings: tab 6" in read_log(log_path), 5))
        mark = len(read_log(log_path))
        click_tab(st, 3)
        ok &= check("hub tab: the node list is there", wait_for(
            lambda: "settings: tab 3" in read_log(log_path)[mark:], 5)
            and bool(u.IsWindowVisible(u.GetDlgItem(st, ID_SET_HUB_LIST))))

        # radio and Wi-Fi controls live on the Node tab; language/interface on View (tab 0)
        mark = len(read_log(log_path))
        click_tab(st, 2)
        wait_for(lambda: "settings: tab 2" in read_log(log_path)[mark:], 2)
        time.sleep(0.3)
        rp = u.GetDlgItem(st, ID_SET_RADIO_REPEAT)
        ok &= check("radio: repeat box, fw<9 disabled",
                    bool(rp) and class_name(rp) == "Button" and not u.IsWindowEnabled(rp),
                    "hwnd=%s enabled=%s" % (rp, bool(u.IsWindowEnabled(rp)) if rp else "-"))
        ok &= check("node tab shows radio controls and hides language",
                    bool(u.IsWindowVisible(rp)) and
                    not u.IsWindowVisible(u.GetDlgItem(st, ID_SET_LANG)))
        u.SendMessageW(st, 0x0115, 7, 0)               # WM_VSCROLL, SB_BOTTOM
        time.sleep(0.3)
        ok &= check("node tab scrolled down shows Wi-Fi controls",
                    u.IsWindowVisible(u.GetDlgItem(st, ID_SET_WIFI_READ)) and
                    not u.IsWindowVisible(u.GetDlgItem(st, ID_SET_LANG)))
        mark = len(read_log(log_path))
        click_tab(st, 0)
        wait_for(lambda: "settings: tab 0" in read_log(log_path)[mark:], 2)
        time.sleep(0.3)
        ok &= check("view tab shows language and display switches",
                    u.IsWindowVisible(u.GetDlgItem(st, ID_SET_LANG)) and
                    u.IsWindowVisible(u.GetDlgItem(st, ID_SET_TIPS)) and
                    not u.IsWindowVisible(u.GetDlgItem(st, ID_SET_RADIO_REPEAT)))
        mark = len(read_log(log_path))
        click_tab(st, 1)
        wait_for(lambda: "settings: tab 1" in read_log(log_path)[mark:], 2)
        time.sleep(0.3)
        ok &= check("connection tab hides language/interface controls",
                    not u.IsWindowVisible(u.GetDlgItem(st, ID_SET_LANG)) and
                    not u.IsWindowVisible(u.GetDlgItem(st, ID_SET_TIPS)))
        # leave the window on the policies page: the checks below press the footer, and the
        # footer applies the page it shows
        mark = len(read_log(log_path))
        click_tab(st, 4)
        wait_for(lambda: "settings: tab 4" in read_log(log_path)[mark:], 2)

        # nothing changed -> nothing on the air
        mark = len(read_log(log_path))
        click_tab(st, 4)
        # the tab click is posted: wait until the page really changed, otherwise the footer
        # applies the previous page and the check below fails for the wrong reason
        if not wait_for(lambda: "settings: tab 4" in read_log(log_path)[mark:], 2):
            click_tab(st, 4)
            wait_for(lambda: "settings: tab 4" in read_log(log_path)[mark:], 2)
        click(st, ID_SET_APPLY_ALL)   # the page has no apply of its own: the footer is it
        ok &= check("policies unchanged", wait_for(
            lambda: "policies: unchanged, nothing sent" in read_log(log_path)[mark:], 5))

        # flip multi-ACK, apply, the mock must see acks=0
        pump_mock(0.5)
        before = buffered[0]
        u.SendMessageW(u.GetDlgItem(st, ID_SET_POL_ACKS), BM_CLICK, 0, 0)
        click(st, ID_SET_APPLY_ALL)
        ok &= check("policy change sent", wait_for(
            lambda: "policies: acks=0" in read_log(log_path)[mark:], 5))
        pump_mock(1)
        ok &= check("mock saw the policy frame",
                    "policies: client set manual=1 telem=1/1/1 (packed 0x15) loc=0 acks=0"
                    in buffered[0][len(before):])

        # auto-add policy: unchanged first, then the sensor bit goes out
        pump_mock(0.5)
        mark = len(read_log(log_path))
        before = buffered[0]
        click(st, ID_SET_AA_APPLY)
        ok &= check("auto-add unchanged", wait_for(
            lambda: "autoadd: unchanged, nothing sent" in read_log(log_path)[mark:], 5))
        u.SendMessageW(u.GetDlgItem(st, ID_SET_AA_SENSOR), BM_CLICK, 0, 0)
        click(st, ID_SET_AA_APPLY)
        ok &= check("auto-add sent", wait_for(
            lambda: "autoadd: set mask=0x1e hops=2" in read_log(log_path)[mark:], 5))
        pump_mock(1)
        ok &= check("mock saw the auto-add frame",
                    "autoadd: client set mask=0x1e hops=2" in buffered[0][len(before):])

        # overwrite-oldest: the mode that eats the least recently heard contact when full;
        # set it, then make sure the node's own readback (0x3B) carries the bit
        u.SendMessageW(u.GetDlgItem(st, ID_SET_AA_OVERWRITE), BM_CLICK, 0, 0)
        click(st, ID_SET_AA_APPLY)
        ok &= check("overwrite sent", wait_for(
            lambda: "autoadd: set mask=0x1f hops=2" in read_log(log_path)[mark:], 5))
        pump_mock(1)
        ok &= check("node kept overwrite", wait_for(
            lambda: "autoadd: mask=0x1f hops=2 (overwrite=1" in read_log(log_path)[mark:], 5))
        ok &= check("mock echoed overwrite",
                    "autoadd: mask=0x1f hops=2 sent" in buffered[0][len(before):])

        # auto advert: 12 h, applied at once by the combo
        pump_mock(0.5)
        before = buffered[0]
        mark = len(read_log(log_path))
        combo = u.GetDlgItem(st, ID_SET_ADVH)
        u.SendMessageW(combo, CB_SETCURSEL, 2, 0)
        u.SendMessageW(st, WM_COMMAND, (CBN_SELCHANGE << 16) | ID_SET_ADVH, combo)
        ok &= check("auto advert 12 h", wait_for(
            lambda: "advert: auto sent (every 12 h)" in read_log(log_path)[mark:], 5))
        pump_mock(1)
        ok &= check("advert left the client", "advert: client asked for an advert (flood=1)"
                    in buffered[0][len(before):])
        # back off, so the rest of the run does not announce
        u.SendMessageW(combo, CB_SETCURSEL, 0, 0)
        u.SendMessageW(st, WM_COMMAND, (CBN_SELCHANGE << 16) | ID_SET_ADVH, combo)

        # actions tab: advert + clock
        click_tab(st, 5)
        pump_mock(0.5)
        before = buffered[0]
        mark = len(read_log(log_path))
        click(st, ID_SET_ACT_ADVERT)
        ok &= check("action: flood advert", wait_for(
            lambda: "advert: flood sent from the settings window" in read_log(log_path)[mark:], 5))
        pump_mock(1)
        ok &= check("advert reached the mock", "advert: client asked for an advert (flood=1)"
                    in buffered[0][len(before):])
        before = buffered[0]
        click(st, ID_SET_ACT_TIME)
        pump_mock(1)
        ok &= check("action: node clock set", "clock: client set node time to" in buffered[0][len(before):])

        # hash mode combo: 2-byte hashes go out as 0x3D 00 02
        click_tab(st, 2)
        pump_mock(0.5)
        before = buffered[0]
        mark = len(read_log(log_path))
        combo_hm = u.GetDlgItem(st, ID_SET_HASHMODE)
        u.SendMessageW(combo_hm, CB_SETCURSEL, 1, 0)
        u.SendMessageW(st, WM_COMMAND, (CBN_SELCHANGE << 16) | ID_SET_HASHMODE, combo_hm)
        ok &= check("path hash mode set", wait_for(
            lambda: "path: hash mode -> 2 byte(s)" in read_log(log_path)[mark:], 5))
        pump_mock(1)
        ok &= check("hash mode reached the mock",
                    "path: hash mode -> 2" in buffered[0][len(before):])

        # reboot: the confirmation dialog, then the payload the firmware expects
        pump_mock(0.5)
        before = buffered[0]
        mark = len(read_log(log_path))
        post(st, ID_SET_ACT_REBOOT)
        dlg = 0
        deadline = time.time() + 6
        while time.time() < deadline and not dlg:
            dlg = find_window("MeshCoreMsgBoxW")
            if not dlg:
                time.sleep(0.2)
        if dlg:
            u.PostMessageW(dlg, WM_COMMAND, 1400, 0)          # ID_MB_OK
        ok &= check("reboot asked and sent", wait_for(
            lambda: "node: reboot command sent (0x13 'reboot')" in read_log(log_path)[mark:], 5),
            "dialog=%s" % bool(dlg))
        pump_mock(1)
        ok &= check("mock accepted the reboot payload",
                    "reboot: accepted (payload 'reboot')" in buffered[0][len(before):])

        # channels tab: the list comes from GET_CHANNEL, editing sends SET_CHANNEL
        click_tab(st, 6)
        time.sleep(0.5)
        lb = u.GetDlgItem(st, ID_SET_CH_LIST)
        count = u.SendMessageW(lb, 0x018B, 0, 0)        # LB_GETCOUNT
        u.SendMessageW(lb, 0x0186, 0, 0)                 # LB_SETCURSEL 0
        u.SendMessageW(st, WM_COMMAND, (LBN_SELCHANGE << 16) | ID_SET_CH_LIST, lb)
        time.sleep(0.3)
        name_now = text_of(u.GetDlgItem(st, ID_SET_CH_NAME))
        ok &= check("channels listed and read", count > 0 and name_now == "mock",
                    "%d slots, name=%r" % (count, name_now))
        pump_mock(0.5)
        before = buffered[0]
        u.SendMessageW(u.GetDlgItem(st, ID_SET_CH_NAME), WM_SETTEXT, 0, ctypes.c_wchar_p("test"))
        u.SendMessageW(u.GetDlgItem(st, ID_SET_CH_SECRET), WM_SETTEXT, 0,
                       ctypes.c_wchar_p("aa" * 16))
        mark = len(read_log(log_path))
        click(st, ID_SET_CH_SAVE)
        ok &= check("channel saved (0x20)", wait_for(
            lambda: "chan[0]: set sent (name='test')" in read_log(log_path)[mark:], 5))
        pump_mock(1)
        ok &= check("mock got the channel", "chan: set slot 0 name=b'test' secret="
                    + "aa" * 16 in buffered[0][len(before):])
        # and the list follows the refreshed dump
        u.SendMessageW(st, WM_COMMAND, ID_SET_CH_REFRESH, 0)
        ok &= check("channel list refreshed", wait_for(
            lambda: "chan: refresh asked" in read_log(log_path)[mark:], 5))

        # Esc in a confirmation must cancel: the box used to fold IDCANCEL into IDOK, so
        # Esc answered "yes" to a delete, a reboot or a factory wipe
        mark = len(read_log(log_path))
        lb = u.GetDlgItem(st, ID_SET_CH_LIST)
        u.SendMessageW(lb, 0x0186, 0, 0)                 # the refresh cleared the selection
        time.sleep(0.3)
        post(st, ID_SET_CH_DEL)                          # async: the handler opens a modal box
        dlg = 0
        deadline = time.time() + 6
        while time.time() < deadline and not dlg:
            dlg = find_window("MeshCoreMsgBoxW")
            if not dlg:
                time.sleep(0.2)
        ok &= check("delete slot: the box appears", bool(dlg), "hwnd=%s" % dlg)
        if dlg:
            u.PostMessageW(dlg, 0x0100, 0x1B, 0)        # WM_KEYDOWN, VK_ESCAPE
        ok &= check("Esc in the box cancels, not confirms", wait_for(
            lambda: "delete cancelled by user" in read_log(log_path)[mark:], 5))

        # Wi-Fi: reading fills the fields, and the spelling the firmware does not know is retried
        click_tab(st, 2)
        mark = len(read_log(log_path))
        pump_mock(0.5)
        before = buffered[0]
        click(st, ID_SET_WIFI_READ)
        ok &= check("wifi: unknown spelling retried", wait_for(
            lambda: "'wifi.powersaving' is unknown here" in read_log(log_path)[mark:], 6))
        ok &= check("wifi: the link line is shown", wait_for(
            lambda: "connected" in text_of(u.GetDlgItem(st, ID_SET_WIFI_STATE)), 6),
            repr(text_of(u.GetDlgItem(st, ID_SET_WIFI_STATE))))
        ok &= check("wifi: fields filled from the answers", wait_for(
            lambda: text_of(u.GetDlgItem(st, ID_SET_WIFI_SSID)) == "MockNet"
            and u.SendMessageW(u.GetDlgItem(st, ID_SET_WIFI_PS), 0x0147, 0, 0) == 3, 6),
            "ssid=%r ps=%d" % (text_of(u.GetDlgItem(st, ID_SET_WIFI_SSID)),
                               u.SendMessageW(u.GetDlgItem(st, ID_SET_WIFI_PS), 0x0147, 0, 0)))
        pump_mock(0.5)
        ok &= check("mock saw the retry", "cli: client asked 'get wifi.powersave'"
                    in buffered[0][len(before):])

        # apply: the footer on this page, through the warning box, with the working spelling
        u.SendMessageW(u.GetDlgItem(st, ID_SET_WIFI_PWD), WM_SETTEXT, 0, ctypes.c_wchar_p("pw123"))
        u.SendMessageW(u.GetDlgItem(st, ID_SET_WIFI_PS), 0x014E, 2, 0)      # CB_SETCURSEL "min"
        mark = len(read_log(log_path))
        pump_mock(0.5)
        before = buffered[0]
        post(st, ID_SET_APPLY_ALL)
        dlg = 0
        deadline = time.time() + 6
        while time.time() < deadline and not dlg:
            dlg = find_window("MeshCoreMsgBoxW")
            if not dlg:
                time.sleep(0.2)
        if dlg:
            u.PostMessageW(dlg, WM_COMMAND, 1400, 0)
        ok &= check("wifi apply sent", wait_for(
            lambda: "wifi: settings sent" in read_log(log_path)[mark:], 5), "dialog=%s" % bool(dlg))
        pump_mock(1)
        tail = buffered[0][len(before):]
        ok &= check("wifi apply used the working spelling",
                    "cli: client asked 'set wifi.powersave min'" in tail
                    and "cli: client asked 'set wifi.pwd pw123'" in tail)
        ok &= check("wifi apply did not rewrite the ssid", "set wifi.ssid" not in tail)

        # power saving alone: applies at once, no warning box, no credential frames
        u.SendMessageW(u.GetDlgItem(st, ID_SET_WIFI_PWD), WM_SETTEXT, 0, ctypes.c_wchar_p(""))
        u.SendMessageW(u.GetDlgItem(st, ID_SET_WIFI_PS), 0x014E, 3, 0)      # CB_SETCURSEL "max"
        mark = len(read_log(log_path))
        pump_mock(0.5)
        before = buffered[0]
        click(st, ID_SET_APPLY_ALL)
        ok &= check("wifi: power saving alone applies", wait_for(
            lambda: "wifi: settings sent" in read_log(log_path)[mark:], 5))
        ok &= check("wifi: no warning for a settings-only change",
                    find_window("MeshCoreMsgBoxW") == 0)
        pump_mock(1)
        tail = buffered[0][len(before):]
        ok &= check("wifi: only the power saving went out",
                    "cli: client asked 'set wifi.powersave max'" in tail
                    and "set wifi.ssid" not in tail and "set wifi.pwd" not in tail)

        # footer "Применить" with an unchanged connection must not reconnect
        click_tab(st, 1)
        mark = len(read_log(log_path))
        click(st, ID_SET_APPLY_ALL)
        ok &= check("apply: connection unchanged", wait_for(
            lambda: "settings: connection unchanged" in read_log(log_path)[mark:], 5))
        time.sleep(1.0)
        ok &= check("apply: link kept", "reconnecting" not in read_log(log_path)[mark:])

        # arbitrary scope still works from the connection tab
        mark = len(read_log(log_path))
        u.SendMessageW(u.GetDlgItem(st, ID_SET_SCOPE), WM_SETTEXT, 0, ctypes.c_wchar_p("spb"))
        click(st, ID_SET_APPLY_SCOPE)
        ok &= check("scope: arbitrary region", wait_for(
            lambda: "settings: region -> 'spb'" in read_log(log_path)[mark:], 5))

        u.PostMessageW(st, WM_CLOSE, 0, 0)
        ok &= check("settings closes", wait_for(lambda: find_window("MeshCoreSettingsW") == 0, 5))

        # the two menu shortcuts open the window on their own tab
        main = find_window("MeshCoreMainW")
        u.PostMessageW(main, WM_COMMAND, 1001, 0)          # settings -> Wi-Fi node
        ok &= check("menu: Wi-Fi link opens Node tab 2",
                    wait_for(lambda: "settings: window opened (tab 2)" in read_log(log_path), 5))
        u.PostMessageW(find_window("MeshCoreSettingsW"), WM_CLOSE, 0, 0)
        time.sleep(0.5)
        u.PostMessageW(main, WM_COMMAND, 1002, 0)          # settings -> connection
        ok &= check("menu: connection opens tab 1",
                    wait_for(lambda: "settings: window opened (tab 1)" in read_log(log_path), 5))
    finally:
        h = find_window("MeshCoreMainW")
        if h:
            u.PostMessageW(h, WM_COMMAND, ID_TRAY_EXIT, 0)
        try:
            client.wait(timeout=8)
        except subprocess.TimeoutExpired:
            client.terminate()
        server.terminate()
        try:
            server.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()

    print("")
    print("checks=%d passed=%d" % (len(results), sum(1 for r in results if r)))
    print("ok=%d" % (1 if ok else 0))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
