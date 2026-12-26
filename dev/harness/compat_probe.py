# -*- coding: utf-8 -*-
"""Firmware compatibility gate, node passport and unsupported-command handling.

    python dev/harness/compat_probe.py

Five mock profiles, one after another on 127.0.0.1:5099:
  A compatible : fw 14, model/version/limits/repeat/hash -> no warning, passport in the
                 About card and in noconnect-diagnostics.txt, settings gates open;
  B old        : --fw 2 (short DEVICE_INFO) -> warning box once, compat line in diagnostics,
                 repeat/hash controls disabled;
  C no SELF_INFO: --no-self-info -> the 8 s handshake timeout warns once;
  D no DEVICE_INFO: --no-device-info -> 7 asks, then the warning and the compat line;
  E unsupported: --unsupported 0x28,0x3D,0x0B --disabled 0x17,0x18 -> each command marks
                 its capability, shows one box, greys the menu/settings control and a
                 repeated action does not send the command again.
"""
import ctypes
import ctypes.wintypes as w
import os
import re
import shutil
import subprocess
import sys
import threading
import time

import winfind

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
EXE = os.environ.get("MC_EXE", os.path.join(REPO, "noconnect.exe"))
MOCK = os.path.join(HERE, "mock_companion.py")
RUN = os.path.join(HERE, "run-compat")
PORT = 5099

u = ctypes.windll.user32
u.IsWindowEnabled.argtypes = [w.HWND]
u.IsWindowEnabled.restype = w.BOOL
u.SendMessageW.argtypes = [w.HWND, ctypes.c_uint, ctypes.c_size_t, ctypes.c_void_p]
u.SendMessageW.restype = ctypes.c_ssize_t
u.PostMessageW.argtypes = [w.HWND, ctypes.c_uint, ctypes.c_size_t, ctypes.c_void_p]
u.PostMessageW.restype = w.BOOL
u.GetDlgItem.argtypes = [w.HWND, ctypes.c_int]
u.GetDlgItem.restype = w.HWND
u.GetMenu.argtypes = [w.HWND]
u.GetMenu.restype = w.HMENU
u.GetSubMenu.argtypes = [w.HMENU, ctypes.c_int]
u.GetSubMenu.restype = w.HMENU
u.GetMenuItemCount.argtypes = [w.HMENU]
u.GetMenuItemCount.restype = ctypes.c_int
u.GetMenuItemID.argtypes = [w.HMENU, ctypes.c_int]
u.GetMenuItemID.restype = ctypes.c_uint
u.GetMenuState.argtypes = [w.HMENU, ctypes.c_uint, ctypes.c_uint]
u.GetMenuState.restype = ctypes.c_uint

WM_COMMAND = 0x0111
WM_SETTEXT = 0x000C
WM_CLOSE = 0x0010
BM_CLICK = 0x00F5
CB_GETCURSEL = 0x0147
CB_SETCURSEL = 0x014E
CBN_SELCHANGE = 1
ID_TRAY_EXIT = 934
ID_MB_OK = 1400
ID_MB_CANCEL = 1401
ID_MENU_HELP = 922
ID_SET_OPEN = 1003
ID_SET_AA_HOPS = 1004
ID_SET_AA_APPLY = 1005
ID_SET_HASHMODE = 1028
ID_SET_AA_CHAT = 1036
ID_SET_RADIO_TX = 1044
ID_SET_RADIO_APPLY = 1045
ID_SET_RADIO_REPEAT = 1066
ID_MENU_KEY_EXPORT = 1330
ID_MENU_KEY_IMPORT = 1331
ID_MENU_DIAG = 1334
ID_MENU_VARS_GET = 1337
ID_MENU_VARS_SET = 1338
ID_MENU_BUGREPORT = 1491
ID_ABOUT_BUG = 4407
ID_TAB_INFO = 903
ID_TAB_OKLIK = 905
ID_INFO_TEXT = 1200

u.GetDlgCtrlID.argtypes = [w.HWND]
u.GetDlgCtrlID.restype = ctypes.c_int
u.EnumChildWindows.argtypes = [w.HWND, ctypes.c_void_p, w.LPARAM]
_k = ctypes.windll.kernel32
_k.GlobalLock.argtypes = [w.HGLOBAL]
_k.GlobalLock.restype = ctypes.c_void_p
_k.GlobalUnlock.argtypes = [w.HGLOBAL]
u.GetClipboardData.argtypes = [ctypes.c_uint]
u.GetClipboardData.restype = w.HANDLE

results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    if not isinstance(detail, str):
        detail = str(detail)
    print("  %-62s %-4s %s" % (name, "ok" if ok else "FAIL",
                               detail.encode("ascii", "backslashreplace").decode("ascii")),
          flush=True)
    return bool(ok)


def read_log(path):
    try:
        with open(path, "rb") as f:
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def wait_for(pred, timeout):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.1)
    return False


class Case(object):
    def __init__(self, name, mock_args, ini_extra="", env_extra=None):
        self.name = name
        self.mock_args = mock_args
        self.ini_extra = ini_extra
        self.env_extra = env_extra or {}
        self.dir = os.path.join(RUN, name)
        self.log_path = os.path.join(self.dir, "noconnect.log")
        self.diag_path = os.path.join(self.dir, "noconnect-diagnostics.txt")
        self.out = [""]
        self.mock = None
        self.client = None
        self.main_w = 0

    def log(self):
        return read_log(self.log_path)

    def diag(self):
        return read_log(self.diag_path)

    def start(self):
        shutil.rmtree(self.dir, ignore_errors=True)
        os.makedirs(self.dir)
        shutil.copy2(EXE, os.path.join(self.dir, "noconnect.exe"))
        with open(os.path.join(self.dir, "noconnect.ini"), "w", newline="\r\n") as f:
            f.write("host=127.0.0.1\nport=%d\nsound=0\nlang=ru\ncheckupd=0\n"
                    "autobackup=0\n%s" % (PORT, self.ini_extra))
        self.mock = subprocess.Popen(
            [sys.executable, "-u", MOCK, "--port", str(PORT)] + self.mock_args,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
            errors="replace")
        out = self.out

        def reader():
            for line in self.mock.stdout:
                out[0] += line

        threading.Thread(target=reader, daemon=True).start()
        time.sleep(0.8)
        if self.mock.poll() is not None:
            raise RuntimeError("mock died (port busy?)")
        env = dict(os.environ)
        env.update(self.env_extra)
        self.client = subprocess.Popen([os.path.join(self.dir, "noconnect.exe"), "--allow-multi"],
                                       cwd=self.dir, env=env)
        self.main_w = 0

    def find_main(self, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            h = winfind.main_window(self.client.pid)
            if h:
                self.main_w = h
                return h
            time.sleep(0.1)
        return 0

    def msgbox(self, timeout=8):
        end = time.time() + timeout
        while time.time() < end:
            h = winfind.window_of_class("MeshCoreMsgBoxW", self.client.pid)
            if h:
                return h
            time.sleep(0.1)
        return 0

    def answer(self, h, bid=ID_MB_OK):
        u.PostMessageW(h, WM_COMMAND, bid, None)
        wait_for(lambda: not u.IsWindow(h), 5)
        time.sleep(0.2)

    def main_cmd(self, cid):
        u.PostMessageW(self.main_w, WM_COMMAND, cid, None)

    def settings_window(self, timeout=6):
        self.main_cmd(ID_SET_OPEN)
        end = time.time() + timeout
        while time.time() < end:
            h = winfind.window_of_class("MeshCoreSettingsW", self.client.pid)
            if h:
                return h
            time.sleep(0.1)
        return 0

    def close_settings(self, sw):
        if sw and u.IsWindow(sw):
            u.PostMessageW(sw, WM_CLOSE, 0, None)
            wait_for(lambda: not u.IsWindow(sw), 3)

    def click_about(self):
        self.main_cmd(ID_MENU_HELP)
        end = time.time() + 5
        while time.time() < end:
            h = winfind.window_of_class("MeshCoreAboutW", self.client.pid)
            if h:
                return h
            time.sleep(0.1)
        return 0

    def write_diag(self):
        try:
            os.remove(self.diag_path)
        except OSError:
            pass
        self.main_cmd(ID_MENU_DIAG)
        end = time.time() + 6
        dlg = 0
        while time.time() < end:
            dlg = find_native_dialog(self.main_w)
            if dlg:
                break
            time.sleep(0.1)
        if dlg:
            btn = u.GetDlgItem(dlg, 1)
            if btn:
                u.PostMessageW(btn, BM_CLICK, 0, None)
            else:
                u.PostMessageW(dlg, WM_CLOSE, 0, None)
            wait_for(lambda: not u.IsWindow(dlg), 4)
        return self.diag()

    def stop(self):
        try:
            for _ in range(4):
                if not self.client:
                    break
                mb = winfind.window_of_class("MeshCoreMsgBoxW", self.client.pid)
                if not mb:
                    break
                u.PostMessageW(mb, WM_COMMAND, ID_MB_CANCEL, None)
                time.sleep(0.2)
            if self.client and self.client.poll() is None:
                h = winfind.main_window(self.client.pid)
                if h:
                    u.PostMessageW(h, WM_COMMAND, ID_TRAY_EXIT, None)
                end = time.time() + 8
                while time.time() < end and self.client.poll() is None:
                    time.sleep(0.2)
                if self.client.poll() is None:
                    self.client.kill()
        finally:
            if self.mock and self.mock.poll() is None:
                self.mock.terminate()
                try:
                    self.mock.wait(3)
                except Exception:
                    self.mock.kill()
            time.sleep(0.3)


@ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)
def _dlg_cb(h, l):
    cls = ctypes.create_unicode_buffer(64)
    u.GetClassNameW(h, cls, 64)
    if cls.value == "#32770" and u.GetWindow(h, 4) == _dlg_owner[0]:
        _dlg_found.append(h)
        return False
    return True


_dlg_owner = [0]
_dlg_found = []


def find_native_dialog(owner):
    _dlg_owner[0] = owner
    del _dlg_found[:]
    u.EnumWindows(_dlg_cb, None)
    return _dlg_found[0] if _dlg_found else 0


def menu_state(root, item_id):
    """MF_* state of a menu item anywhere in the root window's menu, or None."""
    def walk(hm, depth=0):
        if not hm or depth > 6:
            return None
        n = u.GetMenuItemCount(hm)
        for i in range(n):
            sub = u.GetSubMenu(hm, i)
            if sub:
                r = walk(sub, depth + 1)
                if r is not None:
                    return r
            elif u.GetMenuItemID(hm, i) == item_id:
                return int(u.GetMenuState(hm, item_id, 0))
        return None
    return walk(u.GetMenu(root))


def greyed(root, item_id):
    st = menu_state(root, item_id)
    return st is not None and (st & 0x3) != 0


def get_text(h, size=200):
    buf = ctypes.create_unicode_buffer(size)
    u.SendMessageW(h, 0x000D, size, ctypes.cast(buf, ctypes.c_void_p))
    return buf.value


def set_text(h, text):
    buf = ctypes.create_unicode_buffer(text)
    u.SendMessageW(h, WM_SETTEXT, 0, ctypes.cast(buf, ctypes.c_void_p))


def _child_cb(h, l):
    if u.GetDlgCtrlID(h) == _want_id[0]:
        _child_hit.append(h)
    return True


_want_id = [0]
_child_hit = []


def find_ctrl_id(root, cid):
    _want_id[0] = cid
    del _child_hit[:]
    cb = ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)(_child_cb)
    u.EnumChildWindows(root, ctypes.cast(cb, ctypes.c_void_p), 0)
    return _child_hit[0] if _child_hit else 0


def info_text(case):
    """Text of the Info tab's static control (WM_GETTEXT works across processes)."""
    case.main_cmd(ID_TAB_INFO)
    time.sleep(0.4)
    st = find_ctrl_id(case.main_w, ID_INFO_TEXT)
    if not st:
        return ""
    return get_text(st, 16000)


_cls_want = [""]
_cls_hit = []


def _cls_cb(h, l):
    buf = ctypes.create_unicode_buffer(64)
    u.GetClassNameW(h, buf, 64)
    if buf.value == _cls_want[0]:
        _cls_hit.append(h)
    return True


def find_child_class(root, cls):
    _cls_want[0] = cls
    del _cls_hit[:]
    cb = ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)(_cls_cb)
    u.EnumChildWindows(root, ctypes.cast(cb, ctypes.c_void_p), 0)
    return _cls_hit[-1] if _cls_hit else 0


def click(h, x, y):
    lp = (int(y) << 16) | (int(x) & 0xFFFF)
    u.PostMessageW(h, 0x0201, 1, lp)
    time.sleep(0.06)
    u.PostMessageW(h, 0x0202, 0, lp)


def clipboard_text(timeout=3):
    end = time.time() + timeout
    while time.time() < end:
        if u.OpenClipboard(0):
            try:
                h = u.GetClipboardData(13)      # CF_UNICODETEXT
                if h:
                    p = _k.GlobalLock(h)
                    if p:
                        try:
                            return ctypes.wstring_at(p)
                        finally:
                            _k.GlobalUnlock(h)
            finally:
                u.CloseClipboard()
        time.sleep(0.1)
    return ""


def main():
    if not os.path.exists(EXE):
        print("no noconnect.exe - build it first")
        return 1
    ok = True
    case = None

    # ---------- A: compatible firmware, passport, gates open ----------
    try:
        print("\n[A] compatible firmware profile (fw 14, Heltec V3 / v1.18.0)", flush=True)
        case = Case("compatible", ["--fw", "14", "--model", "Heltec V3", "--fw-version", "v1.18.0",
                                   "--build", "15 Oct 2026", "--max-contacts", "240",
                                   "--max-channels", "40", "--repeat", "1", "--hash-mode", "2"],
                    env_extra={"MESHCORE_BUGREPORT_NOOPEN": "1"})
        case.start()
        ok &= check("A: handshake with the mock", wait_for(
            lambda: "handshake ok" in case.log(), 20))
        ok &= check("A: main window", bool(case.find_main()))
        if not case.main_w:
            raise RuntimeError("no main window")
        ok &= check("A: compat ok logged", wait_for(
            lambda: "compat: ok (protocol 14," in case.log(), 10), case.log()[-260:])
        ok &= check("A: contacts arrived", wait_for(
            lambda: "contacts sync done" in case.log(), 15))
        time.sleep(1.2)
        ok &= check("A: no compatibility warning box", "msgbox: 'Совместимость прошивки'" not in case.log())
        # About card: taller card for the node passport
        about = case.click_about()
        ok &= check("A: About card opens", bool(about))
        if about:
            r = w.RECT()
            u.GetWindowRect(about, ctypes.byref(r))
            ok &= check("A: About card is taller (>=340 px, was 300)", (r.bottom - r.top) >= 340,
                        "h=%d" % (r.bottom - r.top))
            ok &= check("A: About card is wider for the bug report button (>=640 px, was 540)",
                        (r.right - r.left) >= 640, "w=%d" % (r.right - r.left))
            ok &= check("A: About card has the bug report button",
                        bool(u.GetDlgItem(about, ID_ABOUT_BUG)))
            u.PostMessageW(about, WM_CLOSE, 0, None)
            wait_for(lambda: not u.IsWindow(about), 2)
        diag = case.write_diag()
        ok &= check("A: diagnostics has the node passport",
                    "node      Heltec V3 / v1.18.0 (protocol 14)" in diag and
                    "node limits contacts=240 channels=40 repeat=1 hash=2" in diag and
                    "transport TCP 127.0.0.1:5099" in diag and
                    "compat    ok" in diag, D(diag, 900))
        itxt = info_text(case)
        ok &= check("A: Info tab shows compatibility supported",
                    "совместимость" in itxt and "поддерживается" in itxt, D(itxt[-260:]))

        # bug report: diagnostics to the file + clipboard, no browser in the probe
        case.main_cmd(ID_MENU_BUGREPORT)
        ok &= check("A: bug report box appears", wait_for(
            lambda: "msgbox: 'Сообщить о проблеме' kind=0 buttons=1" in case.log(), 6),
            case.log()[-260:])
        mb = case.msgbox(5)
        ok &= check("A: bug report box window found", bool(mb))
        clip = clipboard_text(3)
        ok &= check("A: bug report copied to clipboard",
                    "MeshCore client diagnostics" in clip and
                    "node      Heltec V3 / v1.18.0 (protocol 14)" in clip and
                    "compat    ok" in clip, "clipboard len=%d" % len(clip))
        ok &= check("A: bug report logged and did not open a browser (test seam)",
                    "bugreport: browser open suppressed by test seam" in case.log() and
                    "bugreport: diagnostics written" in case.log(), case.log()[-260:])
        if mb:
            case.answer(mb)
        sw = case.settings_window()
        ok &= check("A: settings window opens", bool(sw))
        if sw:
            time.sleep(0.8)
            ok &= check("A: hash mode combo enabled on fw 14",
                        bool(u.IsWindowEnabled(u.GetDlgItem(sw, ID_SET_HASHMODE))))
            ok &= check("A: repeat checkbox enabled on fw 14",
                        bool(u.IsWindowEnabled(u.GetDlgItem(sw, ID_SET_RADIO_REPEAT))))
            case.close_settings(sw)
    except Exception as e:
        print("  [A] error:", e)
        ok = False
    finally:
        if case:
            case.stop()

    # ---------- B: old firmware (short DEVICE_INFO) ----------
    try:
        print("\n[B] old firmware profile (--fw 2, short DEVICE_INFO)", flush=True)
        case = Case("oldfw", ["--fw", "2"])
        case.start()
        ok &= check("B: handshake with the mock", wait_for(
            lambda: "handshake ok" in case.log(), 20))
        ok &= check("B: main window", bool(case.find_main()))
        ok &= check("B: short DEVICE_INFO logged", wait_for(
            lambda: "device: short DEVICE_INFO (fw=2, 2 bytes)" in case.log(), 10))
        ok &= check("B: compat old firmware logged", wait_for(
            lambda: "compat: old firmware: protocol code 2" in case.log(), 5), case.log()[-260:])
        mb = case.msgbox(8)
        ok &= check("B: compatibility warning box appears", bool(mb))
        ok &= check("B: warning logged as a warn box with its own title", wait_for(
            lambda: "msgbox: 'Совместимость прошивки' kind=1 buttons=1" in case.log(), 3),
            case.log()[-300:])
        if mb:
            case.answer(mb)
        ok &= check("B: box dismissed with OK", wait_for(
            lambda: "msgbox: result=1" in case.log(), 4))
        diag = case.write_diag()
        ok &= check("B: diagnostics marks the old firmware",
                    "compat    old firmware (protocol code 2, need 3+)" in diag and
                    "node      no data" in diag, D(diag, 700))
        itxt = info_text(case)
        ok &= check("B: Info tab persistently marks the old firmware",
                    "совместимость" in itxt and "Прошивка не поддерживается (код 2)" in itxt,
                    D(itxt[-260:]))
        sw = case.settings_window()
        ok &= check("B: settings window opens", bool(sw))
        if sw:
            time.sleep(0.8)
            ok &= check("B: hash mode combo disabled on fw 2",
                        not u.IsWindowEnabled(u.GetDlgItem(sw, ID_SET_HASHMODE)))
            ok &= check("B: repeat checkbox disabled on fw 2",
                        not u.IsWindowEnabled(u.GetDlgItem(sw, ID_SET_RADIO_REPEAT)))
            case.close_settings(sw)
        time.sleep(2.0)
        ok &= check("B: the warning box was shown once",
                    case.log().count("msgbox: 'Совместимость прошивки'") == 1,
                    "count=%d" % case.log().count("msgbox: 'Совместимость прошивки'"))
    except Exception as e:
        print("  [B] error:", e)
        ok = False
    finally:
        if case:
            case.stop()

    # ---------- C: no SELF_INFO -> handshake timeout warns ----------
    try:
        print("\n[C] no SELF_INFO (--no-self-info)", flush=True)
        case = Case("noself", ["--no-self-info"])
        case.start()
        ok &= check("C: main window", bool(case.find_main()))
        ok &= check("C: handshake timeout logged", wait_for(
            lambda: "compat: no SELF_INFO in 8 s" in case.log(), 15), case.log()[-220:])
        mb = case.msgbox(6)
        ok &= check("C: compatibility warning box appears", bool(mb))
        ok &= check("C: warning title logged", wait_for(
            lambda: "msgbox: 'Совместимость прошивки'" in case.log(), 3))
        if mb:
            case.answer(mb)
        diag = case.write_diag()
        ok &= check("C: diagnostics marks no SELF_INFO", "compat    no SELF_INFO answer" in diag,
                    D(diag, 500))
        ok &= check("C: client reconnects after the timeout", wait_for(
            lambda: case.log().count("connected, handshake sent") >= 2, 10))
        time.sleep(0.5)
        ok &= check("C: the warning box was shown once",
                    case.log().count("msgbox: 'Совместимость прошивки'") == 1,
                    "count=%d" % case.log().count("msgbox: 'Совместимость прошивки'"))
    except Exception as e:
        print("  [C] error:", e)
        ok = False
    finally:
        if case:
            case.stop()

    # ---------- D: no DEVICE_INFO -> 7 asks, then the warning ----------
    try:
        print("\n[D] no DEVICE_INFO (--no-device-info)", flush=True)
        case = Case("nodevinfo", ["--no-device-info"])
        case.start()
        ok &= check("D: handshake with the mock", wait_for(
            lambda: "handshake ok" in case.log(), 20))
        ok &= check("D: main window", bool(case.find_main()))
        ok &= check("D: no-DEVICE_INFO warning logged after the retries", wait_for(
            lambda: "compat: no DEVICE_INFO after 7 asks" in case.log(), 55),
            case.log()[-260:])
        ok &= check("D: seven DEVICE_QUERY asks reached the mock",
                    case.out[0].count("device info suppressed") >= 7,
                    "asks=%d" % case.out[0].count("device info suppressed"))
        mb = case.msgbox(6)
        ok &= check("D: compatibility warning box appears", bool(mb))
        if mb:
            case.answer(mb)
        diag = case.write_diag()
        ok &= check("D: diagnostics marks no DEVICE_INFO answer",
                    "compat    no DEVICE_INFO answer" in diag, D(diag, 500))
    except Exception as e:
        print("  [D] error:", e)
        ok = False
    finally:
        if case:
            case.stop()

    # ---------- E: unsupported / disabled commands ----------
    try:
        print("\n[E] unsupported commands (ERR 1 for 0x28, 0x3D, 0x0B, 0x37, 0x3A; 0x0F for 0x17, 0x18)", flush=True)
        case = Case("unsupported", ["--fw", "14", "--hash-mode", "2",
                                    "--unsupported", "0x28,0x3D,0x0B,0x37,0x3A",
                                    "--disabled", "0x17,0x18"])
        case.start()
        ok &= check("E: handshake with the mock", wait_for(
            lambda: "handshake ok" in case.log(), 20))
        ok &= check("E: main window", bool(case.find_main()))
        ok &= check("E: compat ok logged", wait_for(
            lambda: "compat: ok (protocol 14," in case.log(), 10))
        ok &= check("E: contacts arrived", wait_for(
            lambda: "contacts sync done" in case.log(), 15))

        # custom variables: ERR 0x01 -> capability NO, one box, menu greyed, no resend
        ok &= check("E: vars menu items start enabled",
                    not greyed(case.main_w, ID_MENU_VARS_GET) and
                    not greyed(case.main_w, ID_MENU_VARS_SET))
        case.main_cmd(ID_MENU_VARS_GET)
        ok &= check("E: mock answered 0x28 with ERR 0x01", wait_for(
            lambda: case.out[0].count("unsupported: cmd 0x28") == 1, 5))
        ok &= check("E: vars unsupported is logged as compat", wait_for(
            lambda: "compat: 0x28 custom variables not supported (ERR 1)" in case.log(), 5),
            case.log()[-300:])
        mb = case.msgbox(5)
        ok &= check("E: vars unsupported box appears", bool(mb))
        ok &= check("E: vars box has the variables title", wait_for(
            lambda: "msgbox: 'Переменные прошивки'" in case.log(), 3))
        if mb:
            case.answer(mb)
        ok &= check("E: vars menu items are greyed out",
                    greyed(case.main_w, ID_MENU_VARS_GET) and
                    greyed(case.main_w, ID_MENU_VARS_SET),
                    "get=%s set=%s" % (menu_state(case.main_w, ID_MENU_VARS_GET),
                                       menu_state(case.main_w, ID_MENU_VARS_SET)))
        n_boxes = case.log().count("msgbox: 'Переменные прошивки'")
        case.main_cmd(ID_MENU_VARS_GET)
        ok &= check("E: repeated vars action shows the box again", wait_for(
            lambda: case.log().count("msgbox: 'Переменные прошивки'") > n_boxes, 4))
        mb = case.msgbox(3)
        if mb:
            case.answer(mb)
        time.sleep(0.3)
        ok &= check("E: repeated vars action sent nothing to the mock",
                    case.out[0].count("unsupported: cmd 0x28") == 1,
                    "count=%d" % case.out[0].count("unsupported: cmd 0x28"))

        # key export: 0x0F -> existing box, both key items greyed
        ok &= check("E: key menu items start enabled",
                    not greyed(case.main_w, ID_MENU_KEY_EXPORT) and
                    not greyed(case.main_w, ID_MENU_KEY_IMPORT))
        case.main_cmd(ID_MENU_KEY_EXPORT)
        ok &= check("E: mock answered 0x17 with 0x0F", wait_for(
            lambda: case.out[0].count("disabled: cmd 0x17") == 1, 5))
        ok &= check("E: key disabled logged", wait_for(
            lambda: "key: this firmware build has key export/import disabled (0x0F)" in case.log(), 5))
        mb = case.msgbox(5)
        ok &= check("E: key box appears", bool(mb))
        ok &= check("E: key box has the key title", wait_for(
            lambda: "msgbox: 'Ключ'" in case.log(), 3))
        if mb:
            case.answer(mb)
        ok &= check("E: key menu items are greyed out",
                    greyed(case.main_w, ID_MENU_KEY_EXPORT) and
                    greyed(case.main_w, ID_MENU_KEY_IMPORT))
        n_key = case.log().count("msgbox: 'Ключ'")
        case.main_cmd(ID_MENU_KEY_IMPORT)
        ok &= check("E: repeated key action shows the box again", wait_for(
            lambda: case.log().count("msgbox: 'Ключ'") > n_key, 4))
        mb = case.msgbox(3)
        if mb:
            case.answer(mb)
        time.sleep(0.3)
        ok &= check("E: repeated key action sent nothing to the mock",
                    case.out[0].count("disabled: cmd 0x") == 1,
                    "count=%d" % case.out[0].count("disabled: cmd 0x"))

        # settings: hash mode (ERR 1) and radio (ERR 1)
        sw = case.settings_window()
        ok &= check("E: settings window opens", bool(sw))
        if sw:
            time.sleep(0.8)
            combo = u.GetDlgItem(sw, ID_SET_HASHMODE)
            ok &= check("E: hash combo enabled on fw 14 before the failure",
                        bool(u.IsWindowEnabled(combo)))
            u.SendMessageW(combo, CB_SETCURSEL, 2, None)     # 3 bytes (initial is 2)
            u.PostMessageW(sw, WM_COMMAND, (CBN_SELCHANGE << 16) | ID_SET_HASHMODE,
                           ctypes.cast(combo, ctypes.c_void_p))
            ok &= check("E: mock answered 0x3D with ERR 0x01", wait_for(
                lambda: case.out[0].count("unsupported: cmd 0x3d") == 1, 5))
            ok &= check("E: hash unsupported is logged as compat", wait_for(
                lambda: "compat: 0x3D path hash mode not supported (ERR 1)" in case.log(), 5),
                case.log()[-300:])
            ok &= check("E: hash mode rolled back to the old value", wait_for(
                lambda: "path: hash mode rejected by the firmware, kept 2 byte(s)" in case.log(), 5),
                case.log()[-300:])
            mb = case.msgbox(5)
            ok &= check("E: hash unsupported box appears", bool(mb))
            if mb:
                case.answer(mb)
            ok &= check("E: hash combo is disabled after the failure", wait_for(
                lambda: not u.IsWindowEnabled(combo), 3))
            ok &= check("E: hash combo selection reverted to 2 bytes",
                        int(u.SendMessageW(combo, CB_GETCURSEL, 0, None)) == 1,
                        "sel=%s" % u.SendMessageW(combo, CB_GETCURSEL, 0, None))

            # radio: edit TX 20 -> 14, Apply, confirm the warn box, node answers ERR 1
            tx = u.GetDlgItem(sw, ID_SET_RADIO_TX)
            ok &= check("E: radio TX field starts enabled", bool(u.IsWindowEnabled(tx)))
            set_text(tx, "14")
            u.PostMessageW(sw, WM_COMMAND, ID_SET_RADIO_APPLY, None)
            mb = case.msgbox(5)
            ok &= check("E: radio confirmation box appears", bool(mb))
            ok &= check("E: radio confirmation box has two buttons", wait_for(
                lambda: "msgbox: 'Радио' kind=1 buttons=2" in case.log(), 3), case.log()[-300:])
            if mb:
                case.answer(mb, ID_MB_OK)
            ok &= check("E: mock answered 0x0B with ERR 0x01", wait_for(
                lambda: case.out[0].count("unsupported: cmd 0x0b") == 1, 5))
            ok &= check("E: radio unsupported is logged as compat", wait_for(
                lambda: "compat: 0x0B radio settings not supported (ERR 1)" in case.log(), 5),
                case.log()[-320:])
            mb = case.msgbox(5)
            ok &= check("E: radio unsupported box appears", bool(mb))
            if mb:
                case.answer(mb)
            ok &= check("E: radio TX field is disabled after the failure", wait_for(
                lambda: not u.IsWindowEnabled(tx), 3))
            ok &= check("E: radio TX field rolled back to 20", get_text(tx) == "20",
                        "tx=%r" % get_text(tx))

            # auto-add: change hops so the form differs, Apply -> 0x3A -> ERR 1
            hops = u.GetDlgItem(sw, ID_SET_AA_HOPS)
            chat = u.GetDlgItem(sw, ID_SET_AA_CHAT)
            ok &= check("E: auto-add controls start enabled", bool(u.IsWindowEnabled(hops)))
            set_text(hops, "3")
            u.PostMessageW(sw, WM_COMMAND, ID_SET_AA_APPLY, None)
            ok &= check("E: mock answered 0x3A with ERR 0x01", wait_for(
                lambda: case.out[0].count("unsupported: cmd 0x3a") == 1, 5))
            ok &= check("E: auto-add unsupported is logged as compat", wait_for(
                lambda: "compat: 0x3A auto-add not supported (ERR 1)" in case.log(), 5),
                case.log()[-320:])
            mb = case.msgbox(5)
            ok &= check("E: auto-add unsupported box appears", bool(mb))
            ok &= check("E: auto-add box has the auto-add title", wait_for(
                lambda: "msgbox: 'Авто-добавление' kind=0 buttons=1" in case.log(), 3),
                case.log()[-300:])
            if mb:
                case.answer(mb)
            ok &= check("E: auto-add controls are disabled after the failure", wait_for(
                lambda: not u.IsWindowEnabled(hops) and not u.IsWindowEnabled(chat), 3))
            n_aa = case.log().count("msgbox: 'Авто-добавление'")
            u.PostMessageW(sw, WM_COMMAND, ID_SET_AA_APPLY, None)
            ok &= check("E: repeated auto-add action shows the box again", wait_for(
                lambda: case.log().count("msgbox: 'Авто-добавление'") > n_aa, 4))
            mb = case.msgbox(3)
            if mb:
                case.answer(mb)
            time.sleep(0.3)
            ok &= check("E: repeated auto-add action sent nothing to the mock",
                        case.out[0].count("unsupported: cmd 0x3a") == 1,
                        "count=%d" % case.out[0].count("unsupported: cmd 0x3a"))
            case.close_settings(sw)

        # callout (0x37): the panel button -> ERR 1 -> capability NO, box, no resend
        case.main_cmd(ID_TAB_OKLIK)
        ok &= check("E: Oklik panel opens", wait_for(
            lambda: "oklik: panel created" in case.log(), 6))
        panel = find_child_class(case.main_w, "MeshCoreOklikW")
        ok &= check("E: MeshCoreOklikW child found", bool(panel))
        if panel:
            time.sleep(0.3)
            rc = w.RECT()
            u.GetClientRect(panel, ctypes.byref(rc))
            click(panel, rc.right - 12 - 62, 24)
            ok &= check("E: mock answered 0x37 with ERR 0x01", wait_for(
                lambda: case.out[0].count("unsupported: cmd 0x37") == 1, 5))
            ok &= check("E: callout unsupported is logged as compat", wait_for(
                lambda: "compat: 0x37 callout not supported (ERR 1)" in case.log(), 5),
                case.log()[-320:])
            mb = case.msgbox(5)
            ok &= check("E: callout unsupported box appears", bool(mb))
            ok &= check("E: callout box has the callout title", wait_for(
                lambda: "msgbox: 'Оклик' kind=0 buttons=1" in case.log(), 3),
                case.log()[-300:])
            if mb:
                case.answer(mb)
            asks = case.log().count("oklik: ask tag=")
            ok &= check("E: first callout attempt sent the ask once", asks == 1, "asks=%d" % asks)
            n_ok = case.log().count("msgbox: 'Оклик'")
            click(panel, rc.right - 12 - 62, 24)
            ok &= check("E: repeated callout action shows the box again", wait_for(
                lambda: case.log().count("msgbox: 'Оклик'") > n_ok, 4))
            mb = case.msgbox(3)
            if mb:
                case.answer(mb)
            time.sleep(0.3)
            ok &= check("E: repeated callout action sent nothing to the mock",
                        case.out[0].count("unsupported: cmd 0x37") == 1 and
                        case.log().count("oklik: ask tag=") == 1,
                        "mock=%d asks=%d" % (case.out[0].count("unsupported: cmd 0x37"),
                                             case.log().count("oklik: ask tag=")))

        diag = case.write_diag()
        ok &= check("E: diagnostics still reports a compatible node (capabilities do not change it)",
                    "compat    ok" in diag and
                    "node limits contacts=120 channels=8 repeat=0 hash=2" in diag, D(diag, 700))
    except Exception as e:
        print("  [E] error:", e)
        ok = False
    finally:
        if case:
            case.stop()

    # ---------- F: malformed contact/channel records from a foreign layout ----------
    try:
        print("\n[F] malformed contact and channel records (--garbage-frames)", flush=True)
        case = Case("garbage", ["--garbage-frames"])
        case.start()
        ok &= check("F: handshake with the mock", wait_for(
            lambda: "handshake ok" in case.log(), 20))
        ok &= check("F: main window", bool(case.find_main()))
        ok &= check("F: contacts sync done", wait_for(
            lambda: "contacts sync done" in case.log(), 15))
        ok &= check("F: device info and channels arrived", wait_for(
            lambda: "device: fw=3" in case.log() and "chan[0] 'mock' free=0" in case.log(), 10))
        ok &= check("F: malformed contact refused with a reason", wait_for(
            lambda: "contact: malformed frame (132 bytes, bad type), ignored" in case.log(), 6),
            case.log()[-320:])
        ok &= check("F: channels with an out-of-range index refused", wait_for(
            lambda: "chan: index 60 out of range, ignored" in case.log() and
            "chan: index 61 out of range, ignored" in case.log(), 6),
            case.log()[-320:])
        time.sleep(0.5)
        diag = case.write_diag()
        m = re.search(r"rejected  (\d+) contact, (\d+) channel frame\(s\)", diag)
        ok &= check("F: diagnostics has the rejection counters and clean counts",
                    bool(m) and int(m.group(1)) >= 1 and int(m.group(2)) >= 2 and
                    "channels  1 known" in diag and "compat    ok" in diag, D(diag, 800))
    except Exception as e:
        print("  [F] error:", e)
        ok = False
    finally:
        if case:
            case.stop()

    passed = sum(1 for r in results if r)
    print("\nchecks=%d passed=%d" % (len(results), passed))
    print("ok=1" if passed == len(results) else "ok=0")
    return 0 if passed == len(results) else 1


def D(text, n=800):
    """Small ascii-safe tail for failure details."""
    return text[-n:].replace("\r", "")


if __name__ == "__main__":
    sys.exit(main())
