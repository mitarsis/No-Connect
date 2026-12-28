# -*- coding: utf-8 -*-
"""Bluetooth LE settings: the bridge is built into noconnect.exe.

    python dev/harness/ble_settings_probe.py

On Windows 10/11 the BLE row, its device/PIN/scan fields and the Add node "Bluetooth"
tab work with no separate helper file next to the client; useble=1 from the ini is
kept. MESHCORE_BLE_EXE still overrides the transport for the hub tests (fake helper).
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


def prep(tag, useble):
    d = os.path.join(RUN, tag)
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d)
    shutil.copy2(EXE, os.path.join(d, "noconnect.exe"))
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


def pe_imports(path):
    """DLL names in the PE import table (enough for the Win7 import audit)."""
    import struct
    try:
        b = open(path, "rb").read()
        pe = struct.unpack_from("<I", b, 0x3C)[0]
        nsec = struct.unpack_from("<H", b, pe + 6)[0]
        opt = pe + 24
        magic = struct.unpack_from("<H", b, opt)[0]
        ddir = opt + (96 if magic == 0x10B else 112)
        imp_rva = struct.unpack_from("<I", b, ddir + 8)[0]
        so = opt + struct.unpack_from("<H", b, pe + 20)[0]
        secs = []
        for i in range(nsec):
            s = so + 40 * i
            vsz, va, rsz, ra = struct.unpack_from("<IIII", b, s + 8)
            secs.append((va, vsz, ra, rsz))
        def off(rva):
            for va, vsz, ra, rsz in secs:
                if va <= rva < va + max(vsz, rsz):
                    return ra + (rva - va)
            return None
        def cstr(rva):
            o = off(rva)
            e = b.index(b"\0", o)
            return b[o:e].decode("latin1")
        o = off(imp_rva)
        out = []
        i = 0
        while o is not None:
            nr = struct.unpack_from("<I", b, o + 20 * i + 12)[0]
            if not nr:
                break
            out.append(cstr(nr))
            i += 1
        return out
    except Exception:
        return []


def main():
    global client
    if not os.path.exists(EXE):
        print("no noconnect.exe - build it first")
        return 1
    ok = True
    imports = pe_imports(EXE)
    low = [d.lower() for d in imports]
    ok &= check("EXE imports: no WinRT/API-set DLLs (starts on Windows 7)",
                bool(imports) and not any("winrt" in d or d.startswith("api-ms-") for d in low),
                ", ".join(imports))
    ok &= check("EXE links ole32/oleaut32 for the lazy WinRT bridge",
                "ole32.dll" in low and "oleaut32.dll" in low)

    # ---- A: built-in BLE -> the row works with no helper file next to the exe ----
    d = prep("builtin", useble=0)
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
            ok &= check("A: BLE checkbox is enabled without a helper exe",
                        bool(u.IsWindowEnabled(ble)))
            ok &= check("A: the label names the built-in transport",
                        "встроенный" in label and "недоступно" not in label, label)
            ok &= check("A: fields are off while the box is unticked",
                        not u.IsWindowEnabled(dev) and not u.IsWindowEnabled(pin) and
                        not u.IsWindowEnabled(scn))
            u.SendMessageW(ble, BM_CLICK, 0, 0)
            ok &= check("A: ticking BLE enables device, PIN and scan",
                        wait_for(lambda: bool(u.IsWindowEnabled(dev)) and
                                 bool(u.IsWindowEnabled(pin)) and
                                 bool(u.IsWindowEnabled(scn)), 2))
            u.SendMessageW(ble, BM_CLICK, 0, 0)
            ok &= check("A: unticking BLE disables them again",
                        wait_for(lambda: not u.IsWindowEnabled(dev) and
                                 not u.IsWindowEnabled(pin) and
                                 not u.IsWindowEnabled(scn), 2))
            dlg = open_addnode(st, logp)
            ok &= check("A: Add node dialog opens", bool(dlg))
            if dlg:
                bt = u.GetDlgItem(dlg, ID_ADD_TAB_BT)
                ok &= check("A: Add node Bluetooth tab is enabled without a helper",
                            bool(bt) and bool(u.IsWindowEnabled(bt)))
                mark = len(read_text(logp))
                u.SendMessageW(dlg, WM_COMMAND, ID_ADD_TAB_BT, 0)
                ok &= check("A: the Bluetooth tab switches and shows its scan button",
                            wait_for(lambda: "addnode: tab bluetooth" in read_text(logp)[mark:], 3)
                            and bool(u.IsWindowVisible(u.GetDlgItem(dlg, 1455))))
                u.PostMessageW(dlg, WM_COMMAND, ID_ADD_CANCEL, 0)
                time.sleep(0.3)
    finally:
        stop(client, logp)

    # ---- B: useble=1 with the built-in bridge -> kept, checked and live ----
    d = prep("builtin-useble", useble=1)
    client, logp, main_h = launch(d)
    try:
        time.sleep(0.6)
        ltxt = read_text(logp)
        ok &= check("B: useble=1 is kept with the built-in bridge",
                    "conn: useble=1" in ltxt)
        st = open_settings(main_h, logp)
        if st:
            ble = u.GetDlgItem(st, ID_SET_BLE)
            dev = u.GetDlgItem(st, ID_SET_BLE_DEV)
            pin = u.GetDlgItem(st, ID_SET_BLE_PIN)
            scn = u.GetDlgItem(st, ID_SET_BLE_SCAN)
            ok &= check("B: checkbox is ticked and enabled with useble=1",
                        u.SendMessageW(ble, 0x00F0, 0, 0) == 1 and
                        bool(u.IsWindowEnabled(ble)))
            ok &= check("B: device, PIN and scan are live with useble=1",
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
