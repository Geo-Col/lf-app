#!/usr/bin/env python3
"""
Loot Farmer - Clash of Clans farming bot for BlueStacks (ADB).
The code lives in the lootfarmer/ folder; this file checks the packages and starts it.

How it works
------------
Every loop it takes ONE screenshot, works out which screen the game is on
(home, attack menu, army, scouting, battle, surrender dialog, battle end)
from your captured button templates, and does the right thing for that
screen. Because it always looks before it taps, it can pick up from any
screen - after a popup, a lag spike, a game restart or an emulator restart.

Unrecognised screen for a while -> press Back -> relaunch the game ->
(if enabled) restart the emulator. It never gives up, it just backs off.

Run:           python bot.py
Self-check:    python bot.py --selftest
"""
import ctypes
import importlib.util
import subprocess
import sys
import tkinter as tk


def _splash():
    """A small 'loading' window at once: the packages can take 10+ s to load the first time after a restart."""
    try:  # crisp text on scaled (125-200%) Windows displays: only counts before the first window of all
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    w = tk.Tk()
    tk._default_root = None  # the main window is the app's root, not this one
    w.overrideredirect(True)
    w.configure(bg="#0f1420")
    tk.Label(w, text="Loot Farmer", bg="#0f1420", fg="#f5b942", font=("Segoe UI", 20, "bold")).pack(padx=70, pady=(26, 2))
    tk.Label(w, text="Loading...", bg="#0f1420", fg="#aab2c5", font=("Segoe UI", 11)).pack(pady=(0, 26))
    w.update_idletasks()
    w.geometry(f"+{(w.winfo_screenwidth() - w.winfo_reqwidth()) // 2}+{(w.winfo_screenheight() - w.winfo_reqheight()) // 3}")
    w.update()
    return w


def _splash_off():
    global splash
    if splash:
        splash.destroy()
        splash = None


splash = _splash() if __name__ == "__main__" and len(sys.argv) == 1 else None


def _ensure(pkgs):
    missing = [pip for mod, pip in pkgs.items() if importlib.util.find_spec(mod) is None]
    if missing:
        print("Installing:", ", ".join(missing))
        subprocess.check_call([sys.executable, "-m", "pip", "install", *missing])


_ensure({"cv2": "opencv-python", "PIL": "Pillow", "numpy": "numpy", "sv_ttk": "sv-ttk",
         "pytesseract": "pytesseract"})

import traceback  # noqa: E402  (after the package check)
from tkinter import messagebox  # noqa: E402

from lootfarmer.config import APP_ID, log_file  # noqa: E402
from lootfarmer.system import single_instance  # noqa: E402
from lootfarmer.ui.app import App  # noqa: E402
from lootfarmer.updater import make_package, make_update, pc_blocked, pc_names, publish  # noqa: E402


if __name__ == "__main__":
    if "--publish" in sys.argv:
        i = sys.argv.index("--publish")
        publish(" ".join(sys.argv[i + 1:]).strip())
    elif "--update" in sys.argv:
        make_update()
    elif "--package" in sys.argv:
        make_package()
    elif "--selftest" in sys.argv:
        from lootfarmer.selftest import selftest
        selftest()
    else:
        try:  # its own taskbar identity: the King icon, not Python's (the shortcuts carry the same ID)
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
        except Exception:
            pass
        if pc_blocked(remote=False):  # GitHub's list is checked once the window is up (a slow network held it)
            log_file.warning(f"Blocked PC {sorted(pc_names())} - not starting.")
            _splash_off()
            tk.Tk().withdraw()
            messagebox.showerror("Loot Farmer", "Loot Farmer isn't available on this PC.")
            sys.exit()
        _instance = single_instance()
        if _instance is None:
            _splash_off()
            tk.Tk().withdraw()
            messagebox.showinfo("Loot Farmer", "Loot Farmer is already running (maybe from another folder).\n\n"
                                               "Two copies would fight over the same emulator - close the other one.")
            sys.exit()
        try:
            app = App()
            _splash_off()
            app.mainloop()
        except Exception:
            log_file.error("Loot Farmer crashed:\n" + traceback.format_exc())
            _splash_off()
            tk.Tk().withdraw()
            messagebox.showerror("Loot Farmer", "Loot Farmer hit an error and closed - details are in bot.log.\n\n"
                                                + traceback.format_exc(limit=2))
