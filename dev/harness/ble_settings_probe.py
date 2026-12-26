# -*- coding: utf-8 -*-
"""Bluetooth LE settings gate: the helper exe decides whether BLE can be picked.

    python dev/harness/ble_settings_probe.py

The BLE transport is a separate process (noconnect-ble.exe next to the client, or
MESHCORE_BLE_EXE for tests). Without it the settings row, the device/PIN/scan fields
and the Add node "Bluetooth" tab must be disabled and say why; an ini with useble=1
falls back to TCP instead of hanging in a transport that cannot work. With the helper
present the row works as before.
"""
import ctypes
import ctypes.wintypes as w
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
EXE = os.environ.get("MC_EXE", os.path.join(REPO, "noconnect.exe"))
RUN = os.path.join(HERE, "run-ble-gate")

u = ctypes.windll.user32
u.IsWindowEnabled.argtypes = [w.HWND]
u.IsWindowEnabled.restype = w.BOOL
WM_COMMAND = 0x0111
WM_CLOSE = 0x0010
WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0201, 0x0202
BM_CLICK = 0x00F5
ID_TRAY_EXIT = 934
ID_SET_OPEN = 1003
ID_SET_TAB = 1017
ID_SET_HUB_ADD = 1126
ID_SET_BLE = 1102
ID_SET_BLE_DEV = 1111
ID_SET_BLE_PIN = 1112
ID_SET_BLE_SCAN = 1113
ID_ADD_TAB_NET, ID_ADD_TAB_COM, ID_ADD_TAB_BT = 1430, 1431, 1432
ID_ADD_CANCEL = 1444

results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print("  %-58s %-4s %s" % (name, "ok" if ok else "FAIL", detail))
    return bool(ok)


def wait_for(pred, timeout):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.1)
    return False


def read_text(path):
    try:
        with open(path, "rb") as f:
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def class_name(h):
    b = ctypes.create_unicode_buffer(128)
    u.GetClassNameW(h, b, 128)
    return b.value


def window_of_class(pid, cls):
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
    def cb(h, l):
        p = w.DWORD(0)
        u.GetWindowThreadProcessId(h, ctypes.byref(p))
        if p.value == pid and class_name(h) == cls and u.IsWindowVisible(h):
            found.append(h)
        return True

    u.EnumWindows(cb, 0)
    return found[-1] if found else 0


def text_of(h):
    if not h:
        return ""
    n = int(u.SendMessageW(h, 0x000E, 0, 0))
    b = ctypes.create_unicode_buffer(n + 2)
    u.SendMessageW(h, 0x000D, n + 1, ctypes.byref(b))
    return b.value


def click_tab(st, idx):
    tab = u.GetDlgItem(st, ID_SET_TAB)
    lp = (15 << 16) | (idx * 80 + 40)
    u.PostMessageW(tab, WM_LBUTTONDOWN, 1, lp)
    u.PostMessageW(tab, WM_LBUTTONUP, 0, lp)


def prep(tag, helper, useble):
    d = os.path.join(RUN, tag)
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d)
    shutil.copy2(EXE, os.path.join(d, "noconnect.exe"))
    if helper:
        # only the presence matters to the settings gate; an empty file is enough
        open(os.path.join(d, "noconnect-ble.exe"), "wb").close()
    with open(os.path.join(d, "noconnect.ini"), "w", newline="\r\n") as f:
        f.write("host=127.0.0.1\nport=1\nsound=0\nlang=ru\nsettab=1\nuseble=%d\n" % useble)
    return d


def launch(d):
    env = dict(os.environ)
    env.pop("MESHCORE_BLE_EXE", None)
    app = subprocess.Popen([os.path.join(d, "noconnect.exe"), "--allow-multi"], cwd=d, env=env)
    logp = os.path.join(d, "noconnect.log")
    wait_for(lambda: "init: main shown" in read_text(logp), 25)
    main = 0
    for _ in range(60):
        main = window_of_class(app.pid, "MeshCoreMainW")
        if main:
            break
        time.sleep(0.1)
    return app, logp, main


def stop(app, logp):
    st = window_of_class(app.pid, "MeshCoreSettingsW")
    if st:
        u.PostMessageW(st, WM_CLOSE, 0, 0)
        time.sleep(0.2)
    main = window_of_class(app.pid, "MeshCoreMainW")
    if main:
        u.PostMessageW(main, WM_COMMAND, ID_TRAY_EXIT, 0)
    try:
        app.wait(6)
    except Exception:
        app.kill()


def open_settings(main, logp):
    mark = len(read_text(logp))
    u.PostMessageW(main, WM_COMMAND, ID_SET_OPEN, 0)
    st = 0
    for _ in range(100):
        st = window_of_class(client.pid, "MeshCoreSettingsW")
        if st:
            break
        time.sleep(0.1)
    if not st:
        return 0
    time.sleep(0.4)
    mark = len(read_text(logp))
    click_tab(st, 1)
    wait_for(lambda: "settings: tab 1" in read_text(logp)[mark:], 3)
    time.sleep(0.3)
    return st


def open_addnode(st, logp):
    mark = len(read_text(logp))
    click_tab(st, 3)
    wait_for(lambda: "settings: tab 3" in read_text(logp)[mark:], 3)
    time.sleep(0.3)
    mark = len(read_text(logp))
    u.SendMessageW(st, WM_COMMAND, ID_SET_HUB_ADD, 0)
    dlg = 0
    for _ in range(60):
        dlg = window_of_class(client.pid, "MeshCoreAddNodeW")
        if dlg:
            break
        time.sleep(0.1)
    time.sleep(0.3)
    return dlg


def main():
    global client
    if not os.path.exists(EXE):
        print("no noconnect.exe - build it first")
        return 1
    ok = True

    # ---- A: no helper -> BLE row, its fields and the Add node BT tab are disabled ----
    d = prep("nohelper", helper=False, useble=0)
    client, logp, main_h = launch(d)
    try:
        st = open_settings(main_h, logp)
        ok &= check("A: settings window opens on the Link tab", bool(st))
        if st:
            ble = u.GetDlgItem(st, ID_SET_BLE)
            dev = u.GetDlgItem(st, ID_SET_BLE_DEV)
            pin = u.GetDlgItem(st, ID_SET_BLE_PIN)
            scn = u.GetDlgItem(st, ID_SET_BLE_SCAN)
            label = text_of(ble)
            ok &= check("A: BLE checkbox is disabled without noconnect-ble.exe",
                        not u.IsWindowEnabled(ble))
            ok &= check("A: the label says the helper is missing",
                        "нет noconnect-ble.exe" in label, label)
            ok &= check("A: device, PIN and scan fields stay disabled",
                        not u.IsWindowEnabled(dev) and not u.IsWindowEnabled(pin) and
                        not u.IsWindowEnabled(scn))
            u.SendMessageW(ble, BM_CLICK, 0, 0)
            time.sleep(0.3)
            ok &= check("A: a click cannot tick the disabled BLE row",
                        u.SendMessageW(ble, 0x00F0, 0, 0) == 0 and
                        not u.IsWindowEnabled(dev),
                        "checked=%d dev_enabled=%d" %
                        (u.SendMessageW(ble, 0x00F0, 0, 0), bool(u.IsWindowEnabled(dev))))
            dlg = open_addnode(st, logp)
            ok &= check("A: Add node dialog opens", bool(dlg))
            if dlg:
                bt = u.GetDlgItem(dlg, ID_ADD_TAB_BT)
                ok &= check("A: Add node Bluetooth tab is disabled without the helper",
                            bool(bt) and not u.IsWindowEnabled(bt) and
                            bool(u.IsWindowEnabled(u.GetDlgItem(dlg, ID_ADD_TAB_COM))),
                            "bt=%s enabled=%s" % (bool(bt), bool(u.IsWindowEnabled(bt or 0))))
                mark = len(read_text(logp))
                if bt:
                    u.SendMessageW(bt, BM_CLICK, 0, 0)
                time.sleep(0.3)
                ok &= check("A: a disabled BT tab does not switch",
                            "addnode: tab bluetooth" not in read_text(logp)[mark:])
                u.PostMessageW(dlg, WM_COMMAND, ID_ADD_CANCEL, 0)
                time.sleep(0.3)
    finally:
        stop(client, logp)

    # ---- B: ini with useble=1 and no helper -> ignored, unchecked, message in the log ----
    d = prep("useble-nohelper", helper=False, useble=1)
    client, logp, main_h = launch(d)
    try:
        time.sleep(0.6)
        ltxt = read_text(logp)
        ok &= check("B: useble=1 is ignored when the helper is missing",
                    "conn: useble=1 ignored - noconnect-ble.exe is missing next to the client"
                    in ltxt)
        st = open_settings(main_h, logp)
        if st:
            ble = u.GetDlgItem(st, ID_SET_BLE)
            ok &= check("B: checkbox stays unchecked and disabled",
                        u.SendMessageW(ble, 0x00F0, 0, 0) == 0 and not u.IsWindowEnabled(ble))
    finally:
        stop(client, logp)

    # ---- C: helper present -> BLE row works, fields follow the checkbox, BT tab opens ----
    d = prep("helper", helper=True, useble=0)
    client, logp, main_h = launch(d)
    try:
        st = open_settings(main_h, logp)
        ok &= check("C: settings window opens with the helper present", bool(st))
        if st:
            ble = u.GetDlgItem(st, ID_SET_BLE)
            dev = u.GetDlgItem(st, ID_SET_BLE_DEV)
            pin = u.GetDlgItem(st, ID_SET_BLE_PIN)
            scn = u.GetDlgItem(st, ID_SET_BLE_SCAN)
            label = text_of(ble)
            ok &= check("C: BLE checkbox is enabled with the helper present",
                        bool(u.IsWindowEnabled(ble)))
            ok &= check("C: the label is the normal one",
                        "помощник" in label and "недоступно" not in label, label)
            ok &= check("C: fields are off while the box is unticked",
                        not u.IsWindowEnabled(dev) and not u.IsWindowEnabled(pin) and
                        not u.IsWindowEnabled(scn))
            u.SendMessageW(ble, BM_CLICK, 0, 0)
            ok &= check("C: ticking BLE enables device, PIN and scan",
                        wait_for(lambda: bool(u.IsWindowEnabled(dev)) and
                                 bool(u.IsWindowEnabled(pin)) and
                                 bool(u.IsWindowEnabled(scn)), 2))
            u.SendMessageW(ble, BM_CLICK, 0, 0)
            ok &= check("C: unticking BLE disables them again",
                        wait_for(lambda: not u.IsWindowEnabled(dev) and
                                 not u.IsWindowEnabled(pin) and
                                 not u.IsWindowEnabled(scn), 2))
            dlg = open_addnode(st, logp)
            if dlg:
                bt = u.GetDlgItem(dlg, ID_ADD_TAB_BT)
                ok &= check("C: Add node Bluetooth tab is enabled with the helper",
                            bool(bt) and bool(u.IsWindowEnabled(bt)))
                mark = len(read_text(logp))
                u.SendMessageW(dlg, WM_COMMAND, ID_ADD_TAB_BT, 0)
                ok &= check("C: the Bluetooth tab switches and shows its scan button",
                            wait_for(lambda: "addnode: tab bluetooth" in read_text(logp)[mark:], 3)
                            and bool(u.IsWindowVisible(u.GetDlgItem(dlg, 1455))))
                u.PostMessageW(dlg, WM_COMMAND, ID_ADD_CANCEL, 0)
                time.sleep(0.3)
    finally:
        stop(client, logp)

    # ---- D: helper present and useble=1 in the ini -> checked and fields live ----
    d = prep("helper-useble", helper=True, useble=1)
    client, logp, main_h = launch(d)
    try:
        time.sleep(0.6)
        ok &= check("D: useble=1 is kept when the helper is present",
                    "conn: useble=1" in read_text(logp))
        st = open_settings(main_h, logp)
        if st:
            ble = u.GetDlgItem(st, ID_SET_BLE)
            dev = u.GetDlgItem(st, ID_SET_BLE_DEV)
            pin = u.GetDlgItem(st, ID_SET_BLE_PIN)
            scn = u.GetDlgItem(st, ID_SET_BLE_SCAN)
            ok &= check("D: checkbox is ticked and enabled with useble=1",
                        u.SendMessageW(ble, 0x00F0, 0, 0) == 1 and
                        bool(u.IsWindowEnabled(ble)))
            ok &= check("D: device, PIN and scan are live with useble=1",
                        bool(u.IsWindowEnabled(dev)) and bool(u.IsWindowEnabled(pin)) and
                        bool(u.IsWindowEnabled(scn)))
    finally:
        stop(client, logp)

    passed = sum(1 for r in results if r)
    print("\nchecks=%d passed=%d" % (len(results), passed))
    print("ok=1" if passed == len(results) else "ok=0")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
