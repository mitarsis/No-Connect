# -*- coding: utf-8 -*-
"""Language switch check: start a throwaway copy in English, read the captions of the
toolbar and the menu by WM_GETTEXT, switch to Russian through the settings combo and read
them again. Nothing goes on the air (dead host 192.0.2.1).

    python dev/harness/lang_check.py
Prints ok=1 / ok=0.
"""
import ctypes
import ctypes.wintypes as w
import os
import shutil
import subprocess
import sys
import time

import winfind

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, "..", ".."))
EXE = os.environ.get("MC_EXE", os.path.join(REPO, "noconnect.exe"))
RUN = os.path.join(HERE, "run-lang")
u = ctypes.windll.user32
WM_COMMAND = 0x0111
CB_SETCURSEL = 0x014E

ID_BTN_CONN = 913
ID_BTN_SYNC = 914
ID_BTN_ADVERT = 915
ID_BTN_PANE = 991
ID_SET_OPEN = 1003
ID_SET_LANG = 1084


def caption(h):
    # WM_GETTEXT is marshalled across processes; GetWindowText on another process's control
    # comes back empty (this cost a false negative here on the first run)
    n = u.SendMessageW(h, 0x000E, 0, 0)          # WM_GETTEXTLENGTH
    buf = ctypes.create_unicode_buffer(n + 2)
    u.SendMessageW(h, 0x000D, n + 1, ctypes.byref(buf))   # WM_GETTEXT
    return buf.value


def find(cls, pid=None):
    got = []

    def cb(h, l):
        b = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(h, b, 64)
        if b.value == cls:
            if pid is None:
                got.append(h)
            else:
                p = w.DWORD()
                u.GetWindowThreadProcessId(h, ctypes.byref(p))
                if p.value == pid:
                    got.append(h)
        return True
    u.EnumWindows(ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)(cb), 0)
    return got[0] if got else 0


def menu_text(hwnd, pos):
    m = u.GetMenu(hwnd)
    buf = ctypes.create_unicode_buffer(128)
    u.GetMenuStringW(m, pos, buf, 128, 0x0400)      # MF_BYPOSITION
    return buf.value


def close_all():
    winfind.close_under(RUN)      # only a stale copy in run/, never the live client
    time.sleep(2)


def main():
    close_all()
    exe = EXE
    os.makedirs(RUN, exist_ok=True)
    shutil.copy2(exe, os.path.join(RUN, "noconnect.exe"))
    with open(os.path.join(RUN, "noconnect.ini"), "w", newline="\r\n") as f:
        f.write("host=192.0.2.1\nport=5000\nsound=0\nlang=en\ntab=900\nchan=0\npane=0\nsplit=20\n")
    p = subprocess.Popen([os.path.join(RUN, "noconnect.exe"), "--allow-multi"], cwd=RUN)
    hwnd = 0
    for _ in range(40):
        hwnd = find("MeshCoreMainW", p.pid)
        if hwnd:
            break
        time.sleep(0.25)
    if not hwnd:
        print("no main window")
        return 1
    time.sleep(3)

    def by_id(cid):
        # the toolbar buttons hang off the toolbar panel, not off the main window
        found = []

        def cb(h, l):
            if u.GetDlgCtrlID(h) == cid:
                found.append(h)
                return False
            return True
        u.EnumChildWindows(hwnd, ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p,
                                                   ctypes.c_void_p)(cb), 0)
        return found[0] if found else 0

    def caps():
        return [caption(by_id(i)) for i in (ID_BTN_CONN, ID_BTN_SYNC, ID_BTN_ADVERT)]

    en = caps()
    en_menu = [menu_text(hwnd, i) for i in range(5)]     # File, Actions, Node, Settings, Help
    ok_en = (en[0] in ("Link", "Unlink") and en[1:] == ["Refresh", "Advert"] and
             en_menu == ["File", "Actions", "Node", "Settings", "Help"])
    print("en:", en, en_menu)

    u.PostMessageW(hwnd, WM_COMMAND, ID_SET_OPEN, 0)
    time.sleep(1.5)
    st = find("MeshCoreSettingsW", p.pid)
    combo = u.GetDlgItem(st, ID_SET_LANG) if st else 0
    if not combo:
        print("no language combo")
        return 1
    u.SendMessageW(combo, CB_SETCURSEL, 0, 0)                 # Русский
    u.PostMessageW(st, WM_COMMAND, (1 << 16) | ID_SET_LANG, 0)  # CBN_SELCHANGE
    time.sleep(1.5)
    ru = caps()
    ru_menu = [menu_text(hwnd, i) for i in range(5)]
    ok_ru = (ru[0].startswith(("\u0421", "\u0420")) and "File" not in ru_menu and
             "Node" not in ru_menu)
    print("ru:", ru, ru_menu)

    ini = open(os.path.join(RUN, "noconnect.ini"), "rb").read().decode("cp1251", "replace")
    ok_ini = "lang=ru" in ini
    ok = ok_en and ok_ru and ok_ini
    print("ok=%d (en=%d ru=%d ini=%d)" % (1 if ok else 0, ok_en, ok_ru, ok_ini))
    u.PostMessageW(hwnd, WM_COMMAND, 934, 0)
    time.sleep(1.5)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
