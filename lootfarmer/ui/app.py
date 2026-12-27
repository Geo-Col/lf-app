"""The main window."""
import collections
import json
import os
import queue
import re
import secrets
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk
import tkinter.font as tkfont
import traceback
import zipfile

import cv2
import numpy as np
from PIL import Image, ImageTk
import sv_ttk

from lootfarmer.bot.core import Bot
from lootfarmer.config import (
    APP_VERSION, ATTACK_LOG, BASE_DIR, BUTTONS, LAUNCHER, LOG_DIR, LOG_FILE, OCR_REGIONS, REQUIRED_BUTTONS, SETTINGS,
    load_config, log_file, save_config, tpath)
from lootfarmer.device import ADB, battery, find_device
from lootfarmer.gamedata import WIKI_DIR, farm_model, load_attacks, smart_text
from lootfarmer.remote import PHONE_OPTIONS, PHONE_SETTINGS, PhoneView, SETTING_KIND, Tunnel, phone_value
from lootfarmer.system import fix_shortcuts, get_cloudflared
from lootfarmer.ui import theme
from lootfarmer.ui.dashboard import Dashboard
from lootfarmer.ui.planner import PlannerTab
from lootfarmer.ui.setup_page import SetupPages
from lootfarmer.ui.theme import (
    AMBER, BG, BLUE, CARD, CARD2, CARD_HI, DEEP, GOLD, GREEN, LEVEL_COLORS, MODES, MUTED, Pill, RED, S, SIDE, TEXT,
    VILLAGES, mix, mode_name, retheme)
from lootfarmer.updater import apply_update, check_update, install_version, list_versions, pc_blocked, pc_names
from lootfarmer.vision import Vision


class App(Dashboard, SetupPages, tk.Tk):
    def __init__(self):
        super().__init__()
        theme.UI_SCALE = self.winfo_fpixels("1i") / 96
        self.title("Loot Farmer")
        try:  # the King on the title bar + taskbar (same as the Start menu / desktop shortcut)
            self.iconbitmap(default=os.path.join(WIKI_DIR, "ui", "app.ico"))
        except tk.TclError:
            pass
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry(f"{min(S(1240), int(sw * .92))}x{min(S(800), int(sh * .85))}+{int(sw * .04)}+{int(sh * .03)}")
        self.minsize(min(S(1060), int(sw * .8)), min(S(680), int(sh * .7)))
        sv_ttk.set_theme("dark")
        retheme(self)
        for name in tkfont.names(self):  # the theme sizes fonts in pixels; scale them for high-DPI screens
            f = tkfont.nametofont(name, self)
            if name.startswith("SunValley") and f.cget("size") < 0:
                f.configure(size=int(f.cget("size") * theme.UI_SCALE))
        self.configure(bg=BG)
        self.cfg, warn = load_config()
        self.adb = ADB(self.cfg["adb_path"], self.cfg["device"])
        self.q = queue.Queue()
        self.bot = self.thread = None
        self.started_at = None
        self.vision = Vision()
        self.recent = collections.deque(maxlen=10)
        self.phone, self.tunnel, self.public_url = None, None, ""
        self._resume = None  # (when, mode): start again then - a pause / mode switch from the phone
        if not self.cfg["phone_view_key"]:
            self.cfg["phone_view_key"] = secrets.token_urlsafe(9)
            save_config(self.cfg)
        if self.cfg["phone_view_enabled"]:
            key, port = self.cfg["phone_view_key"], self.cfg["phone_view_port"]
            try:
                self.phone = PhoneView(port, key, lambda cmd: self.emit("phone_cmd", cmd))
                exe = os.path.join(BASE_DIR, "cloudflared.exe")
                start = lambda: Tunnel(exe, port, lambda url: self.ui(lambda: self._public_url(url)))
                if self.cfg["public_link_enabled"] and os.path.isfile(exe):
                    self.tunnel = start()
                elif self.cfg["public_link_enabled"]:  # Setup skipped, or antivirus removed it: fetch it now
                    self.tunnel = True  # (the label says 'starting'; the real Tunnel once it's downloaded)

                    def fetch():
                        if get_cloudflared(exe):
                            self.tunnel = start()
                        else:
                            self.tunnel = None
                            self.ui(lambda: self.public_label.config(text="Phone link: off (see log)",
                                                                    foreground=MUTED))
                    threading.Thread(target=fetch, daemon=True).start()
                else:
                    Tunnel.kill_saved()
            except OSError as e:
                warn = f"Phone view couldn't start on port {self.cfg['phone_view_port']} ({e})."
        self._styles()
        self._build()
        self.refresh_setup()
        self.after(100, self._pump)
        self.protocol("WM_DELETE_WINDOW", self._close)
        if warn:
            self.log(warn, "warn")
        self.bg(self._initial_connect)
        if self.phone:
            threading.Thread(target=self._idle_frames, daemon=True).start()
        if self.cfg.get("shortcuts_v") != APP_VERSION:  # after an update: shortcuts get the King icon
            def shortcuts():
                if fix_shortcuts():
                    self.cfg["shortcuts_v"] = APP_VERSION
                    save_config(self.cfg)
            self.bg(shortcuts)
        self.after(3000, self._update_tick)

        def blocked():
            if pc_blocked():
                log_file.warning(f"Blocked PC {sorted(pc_names())} - closing.")
                self.ui(lambda: (messagebox.showerror("Loot Farmer", "Loot Farmer isn't available on this PC."),
                                 self._close()))
        self.bg(blocked)

    # --- helpers ---
    def emit(self, kind, data):
        self.q.put((kind, data))

    def bg(self, fn, *a):
        """Run fn on a worker thread; exceptions go to the log instead of freezing the UI."""
        def wrap():
            try:
                fn(*a)
            except Exception as e:
                self.emit("log", ("err", f"{getattr(fn, '__name__', 'task')}: {e}"))
        threading.Thread(target=wrap, daemon=True).start()

    def ui(self, fn):
        self.q.put(("call", fn))

    def log(self, msg, level="info"):
        getattr(log_file, {"ok": "info", "warn": "warning", "err": "error"}.get(level, "info"))(msg)  # in reports too
        self.emit("log", (level, msg))

    def _styles(self):
        s = ttk.Style(self)
        f = "Segoe UI Variable Display" if "Segoe UI Variable Display" in self.tk.call("font", "families") else "Segoe UI"
        self._font = f
        s.layout("Hidden.TNotebook.Tab", [])  # pages switch from the sidebar, not a tab row
        s.layout("Hidden.TNotebook", [("Label.fill", {"sticky": "nsew"})])  # no frame round the page
        s.configure("Title.TLabel", font=(f, 20, "bold"))
        s.configure("Sub.TLabel", font=("Segoe UI", 10), foreground=MUTED)
        s.configure("CardTitle.TLabel", font=("Segoe UI", 9, "bold"), foreground=MUTED)
        s.configure("CardValue.TLabel", font=(f, 22, "bold"))
        s.configure("Big.TLabel", font=(f, 15, "bold"))
        s.configure("Res.TLabel", font=(f, 17, "bold"))
        s.configure("Muted.TLabel", foreground=MUTED)
        s.configure("Pill.TLabel", font=("Segoe UI", 10, "bold"))
        s.configure("Start.Accent.TButton", font=("Segoe UI", 11, "bold"), padding=S(22, 9))
        s.configure("Treeview", rowheight=S(30))

    def card(self, parent, title, **grid):
        f = ttk.Frame(parent, style="Card.TFrame", padding=S(16, 12, 16, 14))
        f.grid(**grid, sticky="nsew")
        if title:
            ttk.Label(f, text=title.upper(), style="CardTitle.TLabel").pack(anchor="w", pady=S(0, 6))
        return f

    def text_widget(self, parent, height):
        t = tk.Text(parent, height=height, bg=DEEP, fg=TEXT, insertbackground=TEXT, relief="flat",
                    font=("Cascadia Mono", 9) if "Cascadia Mono" in self.tk.call("font", "families")
                    else ("Consolas", 9), padx=S(10), pady=S(8), wrap="word", borderwidth=0, highlightthickness=0)
        for lvl, col in LEVEL_COLORS.items():
            t.tag_configure(lvl, foreground=col)
        t.tag_configure("ts", foreground="#565e70")
        t.configure(state="disabled")
        return t

    # --- layout ---
    def ui_icon(self, name, size):
        """A Clash icon from wiki/ui/ (from the wiki) at that height, cached; None if missing."""
        cache = self.__dict__.setdefault("_ui_icons", {})
        if (name, size) not in cache:
            try:
                im = Image.open(os.path.join(WIKI_DIR, "ui", f"{name}.png")).convert("RGBA")
                im = im.resize((max(1, round(im.width * size / im.height)), size), Image.LANCZOS)
                cache[(name, size)] = ImageTk.PhotoImage(im)
            except Exception:
                cache[(name, size)] = None
        return cache[(name, size)]

    def _build(self):
        """Sidebar (pages, connection) | header (what's picked + Start) over the page."""
        self.bind_class("Toplevel", "<Map>", lambda e: theme.dark_title(e.widget), add="+")
        self.bind("<Map>", lambda e: e.widget is self and theme.dark_title(self))
        side = tk.Frame(self, bg=SIDE, width=S(212))
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        logo = tk.Frame(side, bg=SIDE)
        logo.pack(fill="x", padx=S(18), pady=S(18, 18))
        tk.Label(logo, image=self.ui_icon("king", S(38)), bg=SIDE).pack(side="left")
        lt = tk.Frame(logo, bg=SIDE)
        lt.pack(side="left", padx=S(10, 0))
        tk.Label(lt, text="Loot Farmer", bg=SIDE, fg=TEXT, font=(self._font, 14, "bold"), pady=0).pack(anchor="w")
        tk.Label(lt, text=f"Version {APP_VERSION}", bg=SIDE, fg=MUTED, font=("Segoe UI", 8), pady=0).pack(anchor="w")

        self.nav = {}
        for page, label, icon in (("Dashboard", "Dashboard", "trophy"), ("Upgrade planner", "Upgrade planner", "builder"),
                                  ("Setup", "Setup", "hammer"), ("Settings", "Settings", "lab"),
                                  ("Log", "Activity log", "clock")):
            self.nav[page] = n = theme.NavItem(side, label, self.ui_icon(icon, S(22)),
                                               lambda p=page: self.nb.select(self.tabs[p]))
            n.pack(fill="x", padx=S(10), pady=S(1))

        foot = tk.Frame(side, bg=SIDE)
        foot.pack(side="bottom", fill="x", padx=S(12), pady=S(14))
        self.update_btn = ttk.Button(foot, text="Update available", style="Accent.TButton", command=self.do_update)
        self._update = None  # shown only when GitHub has a newer version
        conn = self.conn_card = ttk.Frame(foot, style="Tile.TFrame", padding=S(11, 9))
        conn.pack(fill="x")
        top = tk.Frame(conn, bg=CARD2)
        top.pack(fill="x")
        self.pill = tk.Label(top, text="●  Connecting…", bg=CARD2, fg=AMBER, font=("Segoe UI", 9, "bold"))
        self.pill.pack(side="left")
        self.batt_label = tk.Label(top, text="", bg=CARD2, fg=MUTED, font=("Segoe UI", 9))
        self.batt_label.pack(side="right")
        self._batt_t, self._batt_warned = 0.0, False
        dev = tk.Frame(conn, bg=CARD2)
        dev.pack(fill="x", pady=S(7, 0))
        self.dev_combo = ttk.Combobox(dev, width=10, state="readonly")
        self.dev_combo.pack(side="left", fill="x", expand=True)
        self.dev_combo.bind("<<ComboboxSelected>>", self._device_chosen)
        Pill(dev, "↻", lambda: self.bg(self._initial_connect), bg=CARD2, fill=CARD_HI, hover="#3a445e",
             font=("Segoe UI", 11), padx=9, pady=4, radius=8).pack(side="left", padx=S(6, 0))
        if self.phone:
            self.public_label = tk.Label(conn, text="Phone link: starting…" if self.tunnel else "Phone link: off",
                                         bg=CARD2, fg=BLUE if self.tunnel else MUTED, font=("Segoe UI", 9),
                                         cursor="hand2", anchor="w")
            self.public_label.pack(fill="x", pady=S(7, 0))
            self.public_label.bind("<Button-1>",
                                   lambda e: self.public_url and self._copy(self.public_url, "Phone link"))
        more = ttk.Menubutton(foot, text="More")
        menu = tk.Menu(more, tearoff=False, bg=CARD2, fg=TEXT, activebackground=CARD_HI, activeforeground=TEXT, bd=0)
        for label, cmd in (("Restart the app", self.restart_app), ("Switch version…", self.pick_version),
                           ("Save a debug report", self.save_report)):
            menu.add_command(label=label, command=cmd)
        more["menu"] = menu
        more.pack(fill="x", pady=S(8, 0))

        main = ttk.Frame(self)
        main.pack(side="left", fill="both", expand=True)
        top = tk.Frame(main, bg=BG)
        top.pack(fill="x", padx=S(22), pady=S(16, 10))
        self.start_btn = Pill(top, "▶   Start", lambda: self.toggle(self.mode_var.get()), fill=GOLD, hover="#ffcf6e",
                              fg="#1b1405", font=(self._font, 12, "bold"), padx=30, pady=11, radius=12)
        self.start_btn.pack(side="right", padx=S(16, 0))
        head = tk.Frame(top, bg=BG)
        head.pack(side="left", fill="x", expand=True)
        self.page_title = tk.Label(head, text="Dashboard", bg=BG, fg=TEXT, font=(self._font, 18, "bold"), anchor="w",
                                   pady=0)
        self.page_title.pack(fill="x")
        self.mode_desc = tk.Label(head, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9), anchor="w", pady=0)
        self.mode_desc.pack(fill="x")

        nb = self.nb = ttk.Notebook(main, style="Hidden.TNotebook")  # pages; the sidebar is the tab row
        nb.pack(fill="both", expand=True, padx=S(20), pady=S(0, 16))
        self.tabs = tabs = {}
        for name in ("Dashboard", "Upgrade planner", "Setup", "Settings", "Log"):
            tabs[name] = ttk.Frame(nb)
            nb.add(tabs[name], text=name)
        self.planner_tab, self.planner = tabs["Upgrade planner"], None
        nb.bind("<<NotebookTabChanged>>", self._tab_changed)
        self._build_modes(tabs["Dashboard"])
        page = ttk.Frame(tabs["Dashboard"])
        page.pack(fill="both", expand=True)
        self._build_dashboard(page)
        self.setup_tab = tabs["Setup"]  # built on first visit (~150 table rows)
        self.svars, self.settings_tab = {}, tabs["Settings"]  # built on first visit (~1.3 s of start-up)
        self._build_log(tabs["Log"])

    def _build_modes(self, tab):
        """The mode picker: which village, a tile per mode, and the options that go with the chosen one."""
        self.mode_var = tk.StringVar(value=self.cfg.get("ui_mode") if self.cfg.get("ui_mode") in MODES else "farm")
        # ('busy' - 'All Builders Busy' - was Farm & Upgrade with account switching off: falls back to 'farm')
        bar = tk.Frame(tab, bg=BG)
        bar.pack(fill="x", pady=S(0, 8))
        self.village = tk.StringVar(value=self.village_of(self.mode_var.get()))
        theme.Segmented(bar, self.village, [(v, v) for v, _ in VILLAGES], self.pick_village, size=10,
                        padx=11).pack(side="left")
        self.opts = tk.Frame(bar, bg=BG)  # the chosen mode's own options, on the right
        self.opts.pack(side="right")
        self.mode_cards, self.mode_rows = {}, {}
        self.mode_slot = tk.Frame(tab, bg=BG)
        self.mode_slot.pack(fill="x", pady=S(0, 12))
        for village, ms in VILLAGES:
            row = self.mode_rows[village] = tk.Frame(self.mode_slot, bg=BG)
            for i, m in enumerate(ms):
                title, text, icon = MODES[m]
                row.columnconfigure(i, weight=1, uniform="m")
                card = self.mode_cards[m] = theme.ModeTile(row, title, text, self.ui_icon(icon, S(34)),
                                                           lambda m=m: self.pick_mode(m))
                card.grid(row=0, column=i, sticky="ew", padx=S(0 if i == 0 else 8, 0))
        # Farm & Upgrade's two choices, right where the mode is picked (same settings as on the Settings page)
        self.opt_row, self.opt_vars = tk.Frame(self.opts, bg=BG), {}
        self.tune_row = tk.Frame(self.opts, bg=BG)  # (the switches for every attacking mode)
        for row, key, label, on, off in (
                (self.tune_row, "realism", "Realism anti-ban",
                 "Realism anti-ban on: troops go down at random spots along your line, in a varied order and rhythm.",
                 "Realism anti-ban off: troops are spread evenly along your line."),
                (self.opt_row, "rotate_accounts", "Switch accounts",
                 "Account switching on: when every builder and the lab are busy, the next account takes over.",
                 "Account switching off: stays on this account (keeps its builders busy, farming in between)."),
                (self.opt_row, "builder_base_enabled", "Builder Base",
                 "Builder Base on: each account gets a visit (collect, cart, upgrades, daily stars).",
                 "Builder Base off.")):
            v = self.opt_vars[key] = tk.BooleanVar(value=bool(self.cfg[key]))

            def flip(key=key, v=v, on=on, off=off):
                self.cfg[key] = v.get()  # the running bot shares this dict: takes effect at once
                if key in getattr(self, "svars", {}):
                    self.svars[key][0].set(v.get())
                save_config(self.cfg)
                self.log(on if v.get() else off, "ok")
            ttk.Checkbutton(row, text="  " + label, variable=v, command=flip,
                            style="Bg.Switch.TCheckbutton").pack(side="left", padx=S(0, 10))
        # which accounts take part in the rotation (Farm & Upgrade with switching, Fill & Switch)
        self.rot_row = tk.Frame(self.opts, bg=BG)
        self.rot_btn = ttk.Menubutton(self.rot_row, text="", style="TMenubutton")
        self.rot_btn.pack(side="left", padx=S(0, 10))
        self.rot_menu = tk.Menu(self.rot_btn, tearoff=False, bg=CARD2, fg=TEXT, activebackground=CARD_HI,
                                activeforeground=TEXT, selectcolor=GOLD, bd=0, postcommand=self.fill_rot_menu)
        self.rot_btn["menu"] = self.rot_menu
        self.rot_vars = {}
        self.fill_rot_menu()
        # smart farming: on/off right by the modes that attack at home; what it's using is under the page title
        self.tune_var = tk.BooleanVar(value=bool(self.cfg["smart_farm"]))
        ttk.Checkbutton(self.tune_row, text="  Smart farming", variable=self.tune_var,
                        command=self.flip_tune, style="Bg.Switch.TCheckbutton")
        self.smart_switch = self.tune_row.winfo_children()[-1]
        self.pick_mode(self.mode_var.get(), save=False)

    @staticmethod
    def village_of(mode):
        return next(v for v, ms in VILLAGES if mode in ms)

    def pick_village(self):
        """A village clicked: its first mode is picked too, so Start never runs a mode that isn't on screen."""
        self.show_village()
        if not self.thread and self.village_of(self.mode_var.get()) != self.village.get():
            self.pick_mode(dict(VILLAGES)[self.village.get()][0])

    def show_village(self):
        for v, row in self.mode_rows.items():
            row.pack_forget()
            if v == self.village.get():
                row.pack(fill="x")

    def rotation(self):
        """(saved accounts, the ones in the rotation)."""
        accs = [a["sc"] for a in self.cfg.get("sc_accounts") or []]
        picked = self.cfg.get("rotation_accounts")
        nm = lambda x: re.sub(r"\W", "", x.lower())
        return accs, [a for a in accs if picked is None or nm(a) in {nm(p) for p in picked}]

    def set_rotation(self, picked, by=""):
        accs, _ = self.rotation()
        nm = lambda x: re.sub(r"\W", "", x.lower())
        picked = [a for a in accs if nm(a) in {nm(p) for p in picked}]
        self.cfg["rotation_accounts"] = None if len(picked) == len(accs) else picked  # None: everyone, new ones too
        save_config(self.cfg)  # the running bot shares this dict: the next switch uses it
        self.log(f"{by}Accounts in the rotation: " + (", ".join(picked) if picked else "none") + ".", "ok")
        self.fill_rot_menu()

    def fill_rot_menu(self):
        accs, on = self.rotation()
        self.rot_btn.config(text=f"Accounts {len(on)}/{len(accs)}    " if accs else "Accounts    ")
        m = self.rot_menu
        m.delete(0, "end")
        self.rot_vars = {}
        games = {x["sc"]: x.get("game") for x in self.cfg.get("sc_accounts") or []}
        for a in accs:
            v = self.rot_vars[a] = tk.BooleanVar(value=a in on)
            g = games.get(a)
            m.add_checkbutton(label=f"{g}  ·  {a}" if g and g not in a else a, variable=v, command=lambda: self.set_rotation(
                [x for x, vv in self.rot_vars.items() if vv.get()]))
        if accs:
            m.add_separator()
            m.add_command(label="Select all", command=lambda: self.set_rotation(accs))
        m.add_command(label="↻  Rescan accounts", command=lambda: self.phone_cmd({"action": "load_accounts"}))

    def tune_text(self):
        """'ON · attacks bases worth 1.2M+ · ...' / 'OFF · ...' - also on the phone."""
        c = self.cfg
        if not c["smart_farm"]:
            short = lambda v: f"{v / 1e6:.2f}".rstrip("0").rstrip(".") + "M" if v >= 1e6 else f"{v / 1e3:.0f}k"
            skip = "attacks every base" if c["loot_force_attack"] else \
                f"skip below {short(max(c['loot_gold_threshold'], c['loot_elixir_threshold']))}"
            return f"OFF · {skip} · surrender at {c['surrender_damage_threshold']:.0f}% (your own settings)"
        try:
            mt = os.path.getmtime(ATTACK_LOG)
        except OSError:
            mt = None
        if getattr(self, "_tune_mt", 0) != mt:  # (the attack log is only re-read when it changes)
            recs = load_attacks()[-400:] if mt else []
            acc = getattr(self.bot, "_last_name", None) if self.bot else None
            mine = [r for r in recs if r.get("account") == acc]
            self._tune_mt, self._tune_m = mt, farm_model(mine if len(mine) >= 5 else recs)
        return smart_text(self._tune_m)

    def show_tune(self):
        on = bool(self.cfg["smart_farm"])
        if self.tune_var.get() != on:
            self.tune_var.set(on)
        home = not self.mode_var.get().startswith("bb_")
        self.mode_desc.config(text=mode_name(self.mode_var.get())
                              + (("   ·   Smart farming " if on else "   ·   ") + self.tune_text().replace("OFF · ", "")
                                 .replace(" (your own settings)", "") if home else ""))

    def flip_tune(self):
        self.cfg["smart_farm"] = self.tune_var.get()  # the running bot shares this dict: takes effect at once
        if "smart_farm" in getattr(self, "svars", {}):
            self.load_settings_vars(["smart_farm"])
        save_config(self.cfg)
        self.log("Smart farming on: each base is attacked or skipped, and each battle left, by what brings the most "
                 "loot per hour on your own attacks." if self.cfg["smart_farm"] else
                 "Smart farming off: your own skip amounts and surrender % are used.", "ok")
        self.show_tune()

    def set_start(self, state):
        """The big button: Start (gold) / Stop (red) / Stopping... (greyed, not clickable)."""
        text, fill, hover, fg = {"start": ("▶   Start", GOLD, "#ffcf6e", "#1b1405"),
                                 "stop": ("■   Stop", "#e5534b", "#f06a62", "#ffffff"),
                                 "stopping": ("Stopping…", CARD_HI, CARD_HI, MUTED)}[state]
        self.start_btn.set(text=text, fill=fill, hover=hover, fg=fg, enabled=state != "stopping")

    def pick_mode(self, m, save=True):
        if self.thread:  # can't change mode while running
            return
        self.mode_var.set(m)
        for k, card in self.mode_cards.items():
            card.select(k == m)
        self.village.set(self.village_of(m))
        self.show_village()
        for row, on in ((self.opt_row, m == "farm"), (self.rot_row, m in ("farm", "loot_rotate")),
                        (self.tune_row, m != "bb_elixir")):  # (only what this mode uses)
            row.pack_forget()
            if on:
                row.pack(side="left")
        self.smart_switch.pack_forget()
        if not m.startswith("bb_"):  # (smart farming is for the home village)
            self.smart_switch.pack(side="left")
        self.show_tune()
        self.set_start("start")
        if save and self.cfg.get("ui_mode") != m:
            self.cfg["ui_mode"] = m
            save_config(self.cfg)

    # --- event pump (the only place the UI is updated from bot/background work) ---
    def report_callback_exception(self, exc, val, tb):
        """Tk errors would go to a console pythonw doesn't have: log them and keep the window alive."""
        log_file.error("UI error:\n" + "".join(traceback.format_exception(exc, val, tb)))

    def _pump(self):
        self.after(100, self._pump)  # re-arm first: one bad message must never freeze the window for good
        frame = None
        try:
            for _ in range(500):
                kind, data = self.q.get_nowait()
                if kind == "log":
                    self._append_log(*data)
                elif kind == "state":
                    col = RED if data == "Recovering" else MUTED if data in ("Stopped", "Idle") else GREEN
                    self.state_label.config(text=data, foreground=col)
                    self._dot_col = col
                elif kind == "stats":
                    for k, v in data.items():
                        if k in self.stat_labels:
                            self.count_to(self.stat_labels[k], v)
                elif kind == "frame":
                    frame = data
                elif kind == "device":
                    self._set_pill(data)
                elif kind == "phone_cmd":
                    self.phone_cmd(data)
                elif kind == "devices":
                    self.dev_combo["values"] = data
                    if self.adb.device in data:
                        self.dev_combo.set(self.adb.device)
                elif kind == "storage":
                    self.set_bb_view(data.pop("village", "home") == "builder")
                    for k, v in data.items():
                        if v is not None:
                            self.res_labels["s_" + k].config(text=f"{v:,}")
                elif kind == "loot":
                    self.loot_rows = data
                    self.render_loot()
                elif kind == "base":
                    for k, v in zip(("b_gold", "b_elixir"), data if "b_gold" in self.res_labels else ()):
                        self.res_labels[k].config(text="?" if v is None else f"{v:,}")
                elif kind == "call":
                    data()
                elif kind == "accounts":
                    self.fill_rot_menu()
                elif kind == "settings":  # smart farming changed these
                    if getattr(self, "svars", None):
                        self.load_settings_vars(data)
                    self.show_tune()
                elif kind == "smart":
                    self.show_tune()
                elif kind == "lifetime":
                    self.render_lifetime()
                elif kind == "scan":
                    p = getattr(self, "planner", None)
                    if p is not None and p.winfo_exists():
                        p.refresh()
        except queue.Empty:
            pass
        if frame is not None:
            self._show_frame(frame)
            if self.phone:
                self.phone.jpeg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 70])[1].tobytes()
        if time.time() - self._batt_t > 15:
            self._batt_t = time.time()
            b = battery()
            if b:
                pct, plugged = b
                self.batt_label.config(text=f"{pct}%" + (" ⚡" if plugged else ""),
                                       foreground=RED if pct <= 20 and not plugged else
                                       AMBER if not plugged else MUTED)
                if not plugged and pct <= 20 and not self._batt_warned:
                    self.log(f"Laptop battery at {pct}% and unplugged - plug it in or farming will stop.", "err")
                self._batt_warned = not plugged and pct <= 20
        if self.started_at and time.time() - getattr(self, "_loot_t", 0) > 5:  # keep the /hr rates current
            self._loot_t = time.time()
            self.render_loot()
        if self.phone and time.time() - getattr(self, "_st_t", 0) >= 1:
            self._st_t = time.time()
            st = {k: lbl.cget("text") for k, lbl in {**self.stat_labels, **self.res_labels}.items()}
            st["battery"] = self.batt_label.cget("text") or "-"
            st["loot"] = getattr(self, "loot_view", [])
            st["rates"] = {k: [a.cget("text"), b.cget("text")] for k, (a, b) in self.rate_labels.items()}
            st["lifetime"] = self.lifetime_view()
            st["running"] = bool(self.thread)
            st["mode_key"] = self.bot.mode if self.bot else self.mode_var.get()
            st["modes"] = [[v, [[k, MODES[k][0]] for k in ms]] for v, ms in VILLAGES]
            st["options"] = {k: bool(self.cfg[k]) for k in PHONE_OPTIONS}
            st["settings"] = [[g, [[k, label, "bool" if kind is bool else "choice" if isinstance(kind, tuple) else
                                    "num", self.cfg[k], list(kind) if isinstance(kind, tuple) else None]
                                   for k, label, kind in fs if k in PHONE_SETTINGS]] for g, _, fs in SETTINGS
                              if any(k in PHONE_SETTINGS for k, _, _ in fs)]
            st["rotation"] = self.rotation()[1]
            st["tune"] = self.tune_text()
            self.show_tune()
            st["resume_in"] = max(0, int(self._resume[0] - time.time())) if self._resume else 0
            st["accounts"] = [[a["sc"], (f"{a['game']} · {a['sc']}" if a.get("game") and a["game"] not in a["sc"]
                                         else a["sc"])
                               + (f" (TH{a['th']})" if a.get("th") else "")] for a in self.cfg.get("sc_accounts") or []]
            st["current_acc"] = getattr(self.bot, "_cur_sc", None) if self.bot else None
            st["bb"] = self.bb_view
            st["mode"] = mode_name(self.bot.mode if self.bot else self.mode_var.get())
            st.update(state=self.state_label.cget("text"), log=list(self.recent))
            self.phone.status = st
        if self.started_at:
            s = int(time.time() - self.started_at)
            self.stat_labels["runtime"].config(text=f"{s // 3600}h {s // 60 % 60:02d}m")
        if self.thread and not self.thread.is_alive():
            self.thread = self.bot = None
            self.started_at = None
            self.pick_mode(self.mode_var.get(), save=False)
        if self._resume and not self.thread and time.time() >= self._resume[0]:  # end of a phone pause / switch
            mode, self._resume = self._resume[1], None
            self.start_bot(mode, "phone")

    def _append_log(self, level, msg):
        ts = time.strftime("%H:%M:%S ")
        self.recent.append(ts + msg.splitlines()[0])
        for t, cap in ((self.full_log, 3000), (self.mini_log, 200)):
            t.configure(state="normal")
            t.insert("end", ts, "ts")
            t.insert("end", msg + "\n", level)
            n = int(t.index("end-1c").split(".")[0])
            if n > cap:
                t.delete("1.0", f"{n - cap}.0")
            t.see("end")
            t.configure(state="disabled")

    def _clear_log(self):
        self.full_log.configure(state="normal")
        self.full_log.delete("1.0", "end")
        self.full_log.configure(state="disabled")

    def _show_frame(self, frame):
        cw, ch = max(self.preview.winfo_width(), 50), max(self.preview.winfo_height(), 50)
        h, w = frame.shape[:2]
        s = min(cw / w, ch / h)
        img = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)).resize(
            (max(1, int(w * s)), max(1, int(h * s))), Image.BILINEAR)
        prev, self._prev_img = getattr(self, "_prev_img", None), img
        if getattr(self, "_xfade", None):
            self.after_cancel(self._xfade)

        def show(i=1, n=4):  # a quick crossfade from the last frame (same size only)
            pic = Image.blend(prev, img, i / n) if prev is not None and prev.size == img.size and i < n else img
            self._photo = ImageTk.PhotoImage(pic)
            self.preview.delete("all")
            self.preview.create_image(cw // 2, ch // 2, image=self._photo)
            self._xfade = self.after(40, show, i + 1) if i < n and prev is not None and prev.size == img.size else None
        show()

    def _copy(self, text, what):
        self.clipboard_clear()
        self.clipboard_append(text)
        self.log(f"{what} copied - paste it to yourself and open it on your phone: {text}", "ok")

    def _public_url(self, url):
        if url:
            new = f"{url}/?k={self.cfg['phone_view_key']}"
            if new != self.public_url:
                self.log(f"Anywhere link ready (click 'Copy phone link' in the sidebar): {new}", "ok")
            self.public_url = new
            self.public_label.config(text="Copy phone link", foreground=BLUE)
        else:
            self.public_url = ""
            self.public_label.config(text="Phone link: reconnecting…", foreground=AMBER)

    def _set_pill(self, ok):
        self.pill.config(text="●  Connected" if ok else "●  Offline", foreground=GREEN if ok else RED)

    # --- device ---
    def _initial_connect(self):
        devs, notes = find_device(self.adb, self.cfg)
        for n in notes:
            self.log(n, "warn" if not devs else "info")
        self.emit("devices", devs)
        self.emit("device", bool(devs) and self.adb.ready())
        self.log(f"Devices: {', '.join(devs) or 'none - is the emulator running with ADB enabled?'}",
                 "ok" if devs else "warn")

    def _device_chosen(self, _e=None):
        self.adb.device = self.cfg["device"] = self.dev_combo.get()
        self.adb.close_shell()
        save_config(self.cfg)
        self.bg(lambda: self.emit("device", self.adb.ready()))

    # --- start / stop ---
    def missing_setup(self):
        c = self.cfg
        miss = [f"Button: {d}" for n, d in BUTTONS if n in REQUIRED_BUTTONS and not os.path.exists(tpath(n))]
        need = ["damage_percent_region"] + ([] if c["loot_force_attack"] else ["loot_gold_region",
                                                                              "loot_elixir_region"])
        miss += [f"Text region: {d}" for n, d in OCR_REGIONS if n in need and n not in c["ocr_regions"]]
        if "deploy_point" not in c["fixed_points"]:
            miss.append("Screen point: troop drop point")
        return miss

    def toggle(self, mode="farm"):
        self._resume = None  # the PC's own Start / Stop overrides a pause set from the phone
        if self.thread:
            self.bot.stop_evt.set()
            self.set_start("stopping")
            return
        miss = self.missing_setup()
        if miss:
            messagebox.showwarning("Setup not finished", "Finish these on the Setup tab first:\n\n"
                                   + "\n".join("•  " + m for m in miss))
            return
        if self.cfg["fixed_points"].get("deploy_point") and self.cfg.get("line_view") != 2:
            if not messagebox.askyesno("Check your troop line", "The bot now zooms fully out before it deploys "
                                       "(the view is then the same on every account).\n\nIf your troop/spell line "
                                       "was picked before this update, re-pick it: Setup > Set troop line > 'Zoom "
                                       "out + pan + refresh'.\n\nStart farming with the current line anyway?"):
                return
            self.cfg["line_view"] = 2
            save_config(self.cfg)
        self.start_bot(mode)

    def start_bot(self, mode, by=None):
        """Start farming in `mode` (setup already checked). by='phone': from the live view - no dialogs."""
        if by:
            miss = self.missing_setup()
            if miss:
                return self.log("📱 Phone: can't start - finish Setup first (" + "; ".join(miss) + ").", "warn")
            self.pick_mode(mode, save=False)
            self.log(f"📱 Phone: start ({mode_name(mode)}).", "ok")
        self.reset_dashboard()
        self.bot = Bot(self.cfg, self.adb, self.emit, mode)
        self.thread = threading.Thread(target=self.bot.run, daemon=True)
        self.thread.start()
        self.started_at = time.time()
        self.set_start("stop")
        self.village.set(self.village_of(mode))
        self.show_village()
        for k, card in self.mode_cards.items():
            card.select(k == mode)

    def _idle_frames(self):
        """While the bot is stopped (it sends its own frames when running) and someone has the phone view open:
        a fresh game screenshot every 2 s, so the live view isn't blank."""
        while True:
            time.sleep(2)
            if self.thread or time.time() - self.phone.last_seen > 20:
                continue
            try:
                self.emit("frame", self.adb.screenshot())
            except Exception:
                time.sleep(8)  # emulator not up: don't hammer adb

    def phone_cmd(self, c):
        """A button on the live view: start (a mode) / stop / pause N minutes / restart the game."""
        a, mode = c.get("action"), c.get("mode") if c.get("mode") in MODES else self.mode_var.get()
        running = bool(self.thread)
        if a == "start":
            if running and self.bot and self.bot.mode == mode:
                return self.log("📱 Phone: already farming.")
            self._resume = (time.time(), mode)  # starts as soon as the bot is stopped (now, if it isn't running)
            if running:
                self.log(f"📱 Phone: switching to {mode_name(mode)}.", "ok")
                self.bot.stop_evt.set()
        elif a == "stop":
            self._resume = None
            if running:
                self.log("📱 Phone: stop.", "ok")
                self.bot.stop_evt.set()
        elif a == "pause":
            mins = max(5, min(int(c.get("minutes") or 30), 720))
            self._resume = (time.time() + mins * 60, self.bot.mode if self.bot else mode)
            self.log(f"📱 Phone: pause for {mins} min.", "ok")
            if running:
                self.bot.stop_evt.set()
        elif a == "load_accounts":
            self.log("📱 Phone: reading the account list.", "ok")
            if running:
                self.bot.list_req = True  # at the next village screen
            else:
                self.bg(lambda: Bot(self.cfg, self.adb, self.emit, mode).read_accounts())
        elif a == "switch_account":
            sc = c.get("account")
            nm = lambda x: re.sub(r"\W", "", (x or "").lower())
            if not isinstance(sc, str) or nm(sc) not in [nm(x["sc"]) for x in self.cfg.get("sc_accounts") or []]:
                return self.log("📱 Phone: switch - that account isn't on the saved list.", "warn")
            self.log(f"📱 Phone: switch to {sc} (at the next village screen).", "ok")
            if not running:
                self._resume = None
                self.start_bot(mode, "phone")
            if self.bot:
                self.bot.switch_req = sc
        elif a == "set_rotation":
            picked = c.get("accounts")
            if not isinstance(picked, list) or not all(isinstance(x, str) for x in picked):
                return self.log("📱 Phone: rotation - that list isn't valid.", "warn")
            self.set_rotation(picked, "📱 Phone: ")
        elif a == "set_option":
            key, val = c.get("key"), phone_value(c.get("key"), c.get("value"))
            if val is None:
                return self.log("📱 Phone: that setting can't be changed from the phone.", "warn")
            self.cfg[key] = val  # the running bot shares this dict: takes effect at once
            if key in self.opt_vars:
                self.opt_vars[key].set(val)
            if key in getattr(self, "svars", {}):
                self.load_settings_vars([key])
            save_config(self.cfg)
            self.log(f"📱 Phone: {SETTING_KIND[key][0]} - " + ("on" if val is True else "off" if val is False else
                                                              f"{val:,}" if isinstance(val, int) else str(val)) + ".",
                     "ok")
        elif a == "scan_upgrades":
            self.log("📱 Phone: scan this account's upgrades" + (" (at the next village screen)." if running else "."),
                     "ok")
            if running:
                self.bot.scan_req = True
            else:
                def scan():
                    acc, _ = Bot(self.cfg, self.adb, self.emit).scan_now()
                    self.log(f"Upgrade planner: {acc} scanned.", "ok")
                self.bg(scan)
        elif a == "restart_game":
            if running:
                self.log("📱 Phone: restart the game.", "ok")
                self.bot.relaunch_req = True
            else:
                self.log("📱 Phone: restart the game - the bot isn't running.", "warn")

    def _update_tick(self):
        """Check GitHub for a newer version now and every 30 minutes."""
        def work():
            man = check_update()
            if man:
                self.ui(lambda: self._show_update(man))
        self.bg(work)
        self.after(30 * 60 * 1000, self._update_tick)

    def _show_update(self, man):
        if not self._update:
            self.log(f"Update available: version {man['version']} (you have {APP_VERSION}). Click ⬆ Update.", "ok")
            self.update_btn.pack(fill="x", pady=S(0, 10), before=self.conn_card)
        self._update = man

    def do_update(self):
        if not self._update:
            return
        msg = "Download the update and restart Loot Farmer?"
        if self.thread:
            msg = "Farming is running - stop it, download the update and restart?"
        if not messagebox.askyesno("Update", msg + "\n\nYour settings and drop lines are kept."):
            return
        if self.thread:
            self.bot.stop_evt.set()
        self.update_btn.config(text="Updating…", state="disabled")

        def work():
            try:
                n = apply_update(self._update)
            except Exception as e:
                self.log(f"Update failed: {e}", "err")
                return self.ui(lambda: self.update_btn.config(text="Update available",
                                                              state="normal"))
            self.log(f"Updated {n} files to version {self._update['version']} - restarting.", "ok")
            self.ui(lambda: self.after(800, self._restart_now))
        self.bg(work)

    def _pulse(self, t=0):
        """The live view's status dot breathes while farming; still and grey when idle."""
        col = getattr(self, "_dot_col", MUTED)
        if col == MUTED:
            self.dot.itemconfigure(self.dot_id, fill=MUTED)
        else:
            self.dot.itemconfigure(self.dot_id, fill=mix(CARD, col, 0.45 + 0.55 * (0.5 + 0.5 * np.sin(t / 6))))
        self.after(50, self._pulse, t + 1)

    def count_to(self, lbl, v):
        """A stat changes: its number counts up to the new value (ease-out, ~0.4 s)."""
        try:
            old = int(str(lbl.cget("text")).replace(",", ""))
        except ValueError:
            old = v
        if old == v or not isinstance(v, int):
            return lbl.config(text=f"{v:,}" if isinstance(v, int) else v)
        if getattr(lbl, "_count", None):
            lbl.after_cancel(lbl._count)

        def step(i=1, n=12):
            lbl.config(text=f"{round(old + (v - old) * (1 - (1 - i / n) ** 3)):,}")
            lbl._count = lbl.after(30, step, i + 1) if i < n else None
        step()

    def _tab_changed(self, _e=None):
        """The planner tab is built the first time it's opened (50+ cards: no need to slow the start-up)."""
        tab = self.nb.nametowidget(self.nb.select())
        for page, item in self.nav.items():
            item.select(self.tabs[page] is tab)
            if self.tabs[page] is tab:
                self.page_title.config(text="Activity log" if page == "Log" else page)
        if tab is self.setup_tab and not hasattr(self, "btn_tree"):
            self._build_setup(tab)
            self.refresh_setup()
        if tab is self.settings_tab and not self.svars:
            self._build_settings(tab)
        if tab is self.planner_tab:
            if self.planner is None:
                self.planner = PlannerTab(self, tab)
                self.planner.pack(fill="both", expand=True)

    def pick_version(self):
        """List the published versions and install the chosen one (older or newer). Settings are kept."""
        self.log("Loading the version list from GitHub…")

        def work():
            try:
                vs = list_versions()
            except Exception as e:
                return self.log(f"Couldn't load the version list: {e}", "err")
            self.ui(lambda: self._version_window(vs))
        self.bg(work)

    def _version_window(self, vs):
        if not vs:
            return self.log("No published versions found.", "warn")
        w = tk.Toplevel(self)
        w.title("Switch version")
        w.configure(bg=BG)
        w.transient(self)
        f = ttk.Frame(w, padding=S(14))
        f.pack(fill="both", expand=True)
        ttk.Label(f, text=f"You have version {APP_VERSION}. Pick one to install - your settings, drop lines and "
                          "accounts are kept.", style="Sub.TLabel").pack(anchor="w", pady=S(0, 8))
        tree = self._tree(f, ("Version", "Published", "Notes"), (80, 110, 360), min(len(vs), 12))
        tree.pack(fill="both", expand=True)
        for v, d, m, sha in vs:
            tree.insert("", "end", iid=sha, values=(f"v{v}" + ("  (current)" if v == APP_VERSION else ""), d, m))

        def go():
            sel = tree.selection()
            if not sel:
                return
            v = next(x[0] for x in vs if x[3] == sel[0])
            if not messagebox.askyesno("Switch version", f"Install version {v} and restart Loot Farmer?"
                                       + ("\n\nFarming will be stopped." if self.thread else "")
                                       + "\n\nAn 'Update available' button will offer the newest again."
                                       + ("\n\nWARNING: this is your publishing folder - changes you haven't "
                                          "published yet will be overwritten."
                                          if os.path.isdir(os.path.join(BASE_DIR, ".git")) else ""), parent=w):
                return
            if self.thread:
                self.bot.stop_evt.set()
            w.destroy()

            def work():
                try:
                    n = install_version(sel[0])
                except Exception as e:
                    return self.log(f"Switching version failed: {e}", "err")
                self.log(f"Installed version {v} ({n} files) - restarting.", "ok")
                self.ui(lambda: self.after(800, self._restart_now))
            self.bg(work)
        ttk.Button(f, text="Install selected version", style="Accent.TButton", command=go).pack(anchor="e", pady=S(10, 0))

    def _restart_now(self):
        self._close()
        exe = sys.executable
        if os.name == "nt" and exe.lower().endswith("python.exe") and os.path.exists(exe[:-10] + "pythonw.exe"):
            exe = exe[:-10] + "pythonw.exe"  # no console window
        subprocess.Popen([exe, LAUNCHER], cwd=BASE_DIR, creationflags=0x00000008)

    def save_report(self):
        """bot.log, the debug screenshots, the live screen and the non-secret settings in logs\\debug_report.zip - then that folder opens with it selected, to send to whoever helps."""
        def work():
            files, hide = [], re.compile(r"k=[\w-]+")
            try:
                with open(LOG_FILE, encoding="utf-8", errors="replace") as f:
                    files.append(("bot.log", hide.sub("k=<hidden>", "".join(f.readlines()[-400:])).encode()))
            except OSError:
                pass
            try:  # what the Anywhere link's tunnel did (link problems)
                with open(Tunnel.LOG, encoding="utf-8", errors="replace") as f:
                    files.append(("cloudflared.log", hide.sub("k=<hidden>", "".join(f.readlines()[-80:])).encode()))
            except OSError:
                pass
            for name in ("debug_deploy.png", "debug_wall.png", "debug_boat.png", "debug_export.png", "debug_upgrade.png",
                         "debug_accounts.png", "debug_switch.png"):
                path = os.path.join(LOG_DIR, name)
                if os.path.exists(path) and time.time() - os.path.getmtime(path) < 6 * 3600:
                    img = cv2.imread(path)
                    if img is not None:
                        files.append((name.replace(".png", ".jpg"),
                                      cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])[1].tobytes()))
            try:
                files.append(("screen_now.jpg", cv2.imencode(".jpg", self.adb.screenshot(),
                                                             [cv2.IMWRITE_JPEG_QUALITY, 85])[1].tobytes()))
            except Exception:
                pass
            secret = ("groq_api_key", "phone_view_key")
            files.append(("settings.json", json.dumps({k: v for k, v in self.cfg.items() if k not in secret},
                                                      indent=1).encode()))
            out = os.path.join(LOG_DIR, "debug_report.zip")
            with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
                for name, data in files:
                    z.writestr(name, data)
            self.log(f"Debug report saved: {out} ({len(files)} files) - send that file to whoever is helping.", "ok")
            if os.name == "nt":
                subprocess.Popen(["explorer", "/select,", out])
        self.bg(work)

    def restart_app(self):
        """Close and reopen the app so it picks up code changes (stops any farming first)."""
        if self.thread and not messagebox.askyesno("Restart", "Farming is running - stop it and restart the app?"):
            return
        self.log("Restarting…")
        self._restart_now()

    def _close(self):
        if self.bot:
            self.bot.stop_evt.set()
            self.thread.join(timeout=3)
        self.adb.close_shell()
        if self.phone:
            self.phone.server.shutdown()
        # the Cloudflare tunnel is left running on purpose, so the next start reuses the same link
        self.destroy()
