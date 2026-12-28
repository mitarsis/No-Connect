# -*- coding: utf-8 -*-
"""Shoot every settings page (start with --settings-page=N, open the dialog, grab it).

It runs its own copy of the client in dev/shots-run against a dead port: the dialog needs no node,
and the real one has a single TCP slot - seven connect/disconnect cycles per screenshot run is a
rude way to treat it.
"""
import ctypes
import ctypes.wintypes as w
import os
import shutil
import subprocess
import time

import winfind
from PIL import ImageGrab

u = ctypes.windll.user32
REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
EXE = os.environ.get("MC_EXE", os.path.join(REPO, "noconnect.exe"))
RUN = os.path.join(REPO, "dev", "shots-run")
SHOTS = os.path.join(REPO, "dev", "shots")


def kill_clients():
    winfind.close_under(RUN)      # only stale copies in this directory
    time.sleep(2.5)


def prepare():
    os.makedirs(RUN, exist_ok=True)
    shutil.copy2(EXE, os.path.join(RUN, "noconnect.exe"))
    # Synthetic config only: a real ini holds the node address, room passwords and the BLE PIN,
    # and these screenshots are meant to be publishable.
    with open(os.path.join(RUN, "noconnect.ini"), "w", newline="\r\n") as f:
        f.write("host=127.0.0.1\nport=1\nsound=0\nhints=1\npane=1\nsplit=35\n"
                "blepin=123456\nroompwd=example\n")


prepare()
for n in range(7):
    kill_clients()
    p = subprocess.Popen([os.path.join(RUN, "noconnect.exe"), "--allow-multi",
                          "--settings-page=%d" % n], cwd=RUN)
    time.sleep(8)
    h = winfind.main_window(p.pid)
    if not h:
        print("page", n, ": no client")
        continue
    u.PostMessageW(h, 0x0111, 1003, 0)
    time.sleep(1.6)
    s = winfind.window_of_class("MeshCoreSettingsW", p.pid)
    if not s:
        print("page", n, ": no dialog")
        continue
    r = w.RECT()
    u.GetWindowRect(s, ctypes.byref(r))
    u.SetForegroundWindow(s)
    time.sleep(0.4)
    ImageGrab.grab(bbox=(r.left, r.top, r.right, r.bottom)).save(
        os.path.join(SHOTS, "settings-page%d.png" % n))
    print("page %d: %dx%d" % (n, r.right - r.left, r.bottom - r.top))
    u.PostMessageW(s, 0x0010, 0, 0)
    time.sleep(0.5)
kill_clients()
print("done")
