"""App: the Setup, Settings and Log pages and their capture/test tools."""
import os
import time
import tkinter as tk
from tkinter import messagebox, ttk

import cv2
from PIL import Image, ImageTk

from lootfarmer.bot.core import Bot
from lootfarmer.config import (
    ADVANCED, BUTTONS, DEFAULTS, HAVE_TESS, LOG_FILE, OCR_REGIONS, POINTS, REQUIRED_BUTTONS, SETTINGS, STATE_LABELS,
    STATES, pytesseract, save_config, tpath)
from lootfarmer.errors import Abort, ADBError
from lootfarmer.gamedata import LINE_KEYS
from lootfarmer.ui.theme import BG, CARD, CARD2, CARD_HI, MUTED, S, TEXT
from lootfarmer.ui.widgets import CaptureWindow, DropLinePicker
from lootfarmer.vision import RESCUE_PROMPT, groq_ask, ocr_number, troop_bar


GROUP_ICONS = {"Loot": "gold", "Battle": "king", "Upgrades": "hammer", "Builder Base": "builderhall",
               "Accounts": "builder_icon", "Recovery": "clock", "Engine": "lab"}


class SetupPages:
    """App: the Setup, Settings and Log pages and their capture/test tools."""

    def _build_setup(self, tab):
        tab.columnconfigure(0, weight=1)
        tab.columnconfigure(1, weight=1)
        tab.rowconfigure(1, weight=1)
        bar = ttk.Frame(tab)
        bar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=S(0, 12))
        ttk.Label(bar, text="Put the game on the right screen, select a row, then Capture.",
                  style="BgMuted.TLabel").pack(side="left")
        ttk.Button(bar, text="Run setup check", style="Accent.TButton",
                   command=lambda: self.bg(self.setup_check)).pack(side="right")
        tools = ttk.Menubutton(bar, text="Tools    ")
        menu = tk.Menu(tools, tearoff=False, bg=CARD2, fg=TEXT, activebackground=CARD_HI, activeforeground=TEXT, bd=0)
        for label, cmd in (("Preview the emulator screen", self.preview_screen),
                           ("Read the troop bar (start a search first)", self.read_bar),
                           ("Test: builder upgrade", lambda: self.test_upgrade("builder")),
                           ("Test: lab research", lambda: self.test_upgrade("lab")),
                           ("Test: buy a wall with gold", lambda: self.test_wall("gold")),
                           ("Test: buy a wall with elixir", lambda: self.test_wall("elixir")),
                           ("Test: switch account", self.test_switch),
                           ("Ask Groq what's on screen", self.ask_groq)):
            menu.add_command(label=label, command=cmd)
        tools["menu"] = menu
        tools.pack(side="right", padx=S(8))

        body = ttk.Frame(tab)
        body.grid(row=1, column=0, columnspan=2, sticky="nsew")
        area = self._scroll_area(body)
        area.columnconfigure(0, weight=1, uniform="c")
        area.columnconfigure(1, weight=1, uniform="c")
        lcol = ttk.Frame(area)
        lcol.grid(row=0, column=0, sticky="new", padx=S(0, 6))
        rcol = ttk.Frame(area)
        rcol.grid(row=0, column=1, sticky="new", padx=S(6, 12))
        for col in (lcol, rcol):
            col.columnconfigure(0, weight=1)

        c = self.card(lcol, "Buttons", row=0, column=0, pady=S(0, 12))
        self.btn_tree = self._tree(c, ("Button", "Status", "Match"), (250, 95, 60), len(BUTTONS))
        self.btn_tree.pack(fill="x")
        row = ttk.Frame(c, style="Flat.TFrame")
        row.pack(fill="x", pady=S(10, 0))
        ttk.Button(row, text="Capture", style="Accent.TButton", command=self.capture_button).pack(side="left")
        ttk.Button(row, text="Test match", command=self.test_button).pack(side="left", padx=S(8))

        c = self.card(rcol, "Text regions (OCR)", row=0, column=0, pady=S(0, 12))
        self.ocr_tree = self._tree(c, ("Region", "Status", "Last read"), (210, 100, 110), len(OCR_REGIONS))
        self.ocr_tree.pack(fill="x")
        row = ttk.Frame(c, style="Flat.TFrame")
        row.pack(fill="x", pady=S(10, 0))
        ttk.Button(row, text="Capture", style="Accent.TButton", command=self.capture_region).pack(side="left")
        ttk.Button(row, text="Test read", command=self.test_region).pack(side="left", padx=S(8))

        c = self.card(rcol, "Screen points", row=1, column=0, pady=S(0, 12))
        self.pt_tree = self._tree(c, ("Point", "Position"), (230, 170), len(POINTS))
        self.pt_tree.pack(fill="x")
        row = ttk.Frame(c, style="Flat.TFrame")
        row.pack(fill="x", pady=S(10, 0))
        ttk.Button(row, text="Capture", style="Accent.TButton", command=self.capture_point).pack(side="left")
        ttk.Button(row, text="Set troop line",
                   command=lambda: self.with_screenshot(lambda f: DropLinePicker(self, f))).pack(side="left", padx=S(8))
        ttk.Button(row, text="Set troop line 2", command=lambda: self.with_screenshot(lambda f: DropLinePicker(
            self, f, "deploy_line_2", "Second troop"))).pack(side="left")
        ttk.Button(row, text="Set spell line", command=lambda: self.with_screenshot(lambda f: DropLinePicker(
            self, f, "spell_line", "Spell"))).pack(side="left", padx=S(8))


    def _scroll_area(self, parent):
        canvas = tk.Canvas(parent, highlightthickness=0, bg=BG)
        sb = ttk.Scrollbar(parent, orient="vertical", command=canvas.yview)
        inner = ttk.Frame(canvas)
        inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        win = canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win, width=e.width))
        canvas.configure(yscrollcommand=sb.set)
        wheel = lambda e: canvas.yview_scroll(-int(e.delta / 120), "units")
        canvas.bind("<Enter>", lambda e: canvas.bind_all("<MouseWheel>", wheel))
        canvas.bind("<Leave>", lambda e: canvas.unbind_all("<MouseWheel>"))
        sb.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        return inner

    def _build_settings(self, tab):
        foot = ttk.Frame(tab)
        foot.pack(side="bottom", fill="x", pady=S(10, 0))
        ttk.Button(foot, text="Save settings", style="Accent.TButton", command=self.save_settings).pack(side="right")
        ttk.Button(foot, text="Discard changes", command=self.load_settings_vars).pack(side="right", padx=S(8))
        ttk.Label(foot, text="Saved changes apply straight away, even while farming.", style="BgMuted.TLabel").pack(
            side="left")
        area = self._scroll_area(tab)
        area.columnconfigure(0, weight=1)
        self.svars = {}
        self._settings_cards(area, [(g, b, [f for f in fs if f[0] not in ADVANCED]) for g, b, fs in SETTINGS], 0)
        more = ttk.Button(area, text="Show advanced settings")
        more.grid(row=1, column=0, sticky="w", padx=S(6), pady=S(10))

        def advanced():  # built on demand: ~40 rarely-touched fields made the tab slow to open
            more.destroy()
            groups = [(f"{g} - advanced", "", [f for f in fs if f[0] in ADVANCED]) for g, _, fs in SETTINGS]
            self.load_settings_vars(self._settings_cards(area, [x for x in groups if x[2]], 2))
        more.config(command=advanced)
        self.load_settings_vars()

    def _settings_cards(self, area, groups, row):
        """Settings cards in two balanced columns; returns the keys added."""
        holder = ttk.Frame(area)
        holder.grid(row=row, column=0, sticky="new")
        cols = [ttk.Frame(holder), ttk.Frame(holder)]
        for i, col in enumerate(cols):
            holder.columnconfigure(i, weight=1, uniform="g")
            col.grid(row=0, column=i, sticky="new")
        heights, added = [0, 0], []
        for group, blurb, fields in groups:
            if not fields:
                continue
            col = heights.index(min(heights))
            heights[col] += len(fields) + 2
            c = ttk.Frame(cols[col], style="Card.TFrame", padding=S(16, 12, 16, 12))
            c.pack(fill="x", padx=S(0 if col is cols[0] else 6, 6 if col is cols[0] else 8), pady=S(0, 12))
            c.columnconfigure(0, weight=1)
            head = tk.Frame(c, bg=CARD)
            head.grid(row=0, column=0, columnspan=2, sticky="w", pady=S(0, 4))
            ic = self.ui_icon(GROUP_ICONS.get(group.split(" - ")[0]), S(24))
            if ic:
                tk.Label(head, image=ic, bg=CARD).pack(side="left", padx=S(0, 8))
            tk.Label(head, text=group, bg=CARD, fg=TEXT, font=(self._font, 13, "bold")).pack(side="left")
            if blurb:
                bl = tk.Label(c, text=blurb, bg=CARD, fg=MUTED, font=("Segoe UI", 9), wraplength=S(300), justify="left")
                bl.grid(row=1, column=0, columnspan=2, sticky="w", pady=S(0, 6))
                c.bind("<Configure>", lambda e, bl=bl: bl.config(wraplength=max(S(200), e.width - S(40))), add="+")
            for r, (key, label, kind) in enumerate(fields, start=2):
                if kind is bool:
                    v = tk.BooleanVar()
                    lb = tk.Label(c, text=label, bg=CARD, fg=TEXT, font=("Segoe UI", 10), cursor="hand2", anchor="w")
                    lb.grid(row=r, column=0, sticky="ew", pady=S(4))
                    lb.bind("<Button-1>", lambda e, v=v: v.set(not v.get()))
                    ttk.Checkbutton(c, variable=v, style="Switch.TCheckbutton").grid(row=r, column=1, sticky="e")
                else:
                    v = tk.StringVar()
                    tk.Label(c, text=label, bg=CARD, fg=TEXT, font=("Segoe UI", 10), anchor="w").grid(
                        row=r, column=0, sticky="w", pady=S(4), padx=S(0, 12))
                    (ttk.Combobox(c, textvariable=v, values=kind, state="readonly", width=11) if isinstance(kind, tuple)
                     else ttk.Entry(c, textvariable=v, show="•" if kind == "secret" else "",
                                    width=12 if kind in (int, float) else 24,
                                    justify="right" if kind in (int, float) else "left")).grid(
                        row=r, column=1, sticky="e", pady=S(3))
                self.svars[key] = (v, kind)
                added.append(key)
        return added

    def _build_log(self, tab):
        bar = ttk.Frame(tab)
        bar.pack(fill="x", pady=S(0, 10))
        ttk.Label(bar, text=f"Also saved to {LOG_FILE}", style="BgMuted.TLabel").pack(side="left")
        ttk.Button(bar, text="Open log file", command=lambda: os.startfile(LOG_FILE)).pack(side="right")
        ttk.Button(bar, text="Clear", command=self._clear_log).pack(side="right", padx=S(8))
        self.full_log = self.text_widget(tab, 20)
        sb = ttk.Scrollbar(tab, command=self.full_log.yview)
        self.full_log.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y", padx=S(6, 0))
        self.full_log.configure(bg=CARD, padx=S(14), pady=S(12), spacing1=S(2))
        self.full_log.pack(fill="both", expand=True)

    # --- settings ---
    def load_settings_vars(self, keys=None):
        for key, (v, kind) in self.svars.items():
            if keys is not None and key not in keys:
                continue
            val = self.cfg.get(key, DEFAULTS.get(key))
            if kind is bool:
                v.set(bool(val))
            elif kind is int:
                v.set(str(int(float(val or 0))))
            else:
                v.set("" if val is None else str(val))

    def save_settings(self):
        new = {}
        for key, (v, kind) in self.svars.items():
            try:
                raw = v.get()
                new[key] = (bool(raw) if kind is bool else int(float(raw)) if kind is int
                            else float(raw) if kind is float else raw.strip())
            except (ValueError, tk.TclError):
                label = next(lbl for _, _, fs in SETTINGS for k, lbl, _ in fs if k == key)
                messagebox.showerror("Invalid value", f"'{label}' needs a number.")
                return
        self.cfg.update(new)
        for key, v in getattr(self, "opt_vars", {}).items():
            v.set(bool(self.cfg[key]))
        self.adb.path = self.cfg["adb_path"]
        self.show_tune()
        if HAVE_TESS:
            pytesseract.pytesseract.tesseract_cmd = self.cfg["tesseract_path"]
        save_config(self.cfg)
        self.log("Settings saved.", "ok")

    # --- setup tab ---
    def refresh_setup(self):
        if not hasattr(self, "btn_tree"):  # Setup isn't built yet: it fills itself when first opened
            return
        for t in (self.btn_tree, self.ocr_tree, self.pt_tree):
            keep = {i: t.set(i) for i in t.get_children()}
            t.delete(*t.get_children())
            t.keep = keep
        for n, d in BUTTONS:
            ok = os.path.exists(tpath(n))
            tag = "ok" if ok else "missing" if n in REQUIRED_BUTTONS else "optional"
            self.btn_tree.insert("", "end", iid=n, tags=(tag,),
                                 values=(d.split("  - ")[0], "✓ Ready" if ok else "✗ Missing" if tag == "missing" else "—  Not set",
                                         self.btn_tree.keep.get(n, {}).get("Match", "")))
        for n, d in OCR_REGIONS:
            ok = n in self.cfg["ocr_regions"]
            self.ocr_tree.insert("", "end", iid=n, tags=("ok" if ok else "optional",),
                                 values=(d, "✓ Set" if ok else "—  Not set",
                                         self.ocr_tree.keep.get(n, {}).get("Last read", "")))
        for n, d in POINTS:
            p = self.cfg["fixed_points"].get(n)
            self.pt_tree.insert("", "end", iid=n, tags=("ok" if p else "optional",),
                                values=(d, f"({p[0]}, {p[1]})" if p else "—  Not set"))

    def selected(self, tree, what):
        sel = tree.selection()
        if not sel:
            messagebox.showinfo("Select a row", f"Select a {what} in the list first.")
        return sel[0] if sel else None

    def with_screenshot(self, fn):
        """Screenshot off the UI thread, then fn(frame) back on it."""
        def work():
            try:
                frame = self.adb.screenshot()
            except ADBError as e:
                self.log(f"Screenshot failed: {e}", "err")
                return
            self.ui(lambda: fn(frame))
        self.bg(work)

    def capture_button(self):
        n = self.selected(self.btn_tree, "button")
        if n:
            self.with_screenshot(lambda f: CaptureWindow(
                self, f, f"Drag a tight box around: {dict(BUTTONS)[n]}", lambda c, ctr, b: self._save_button(n, c, ctr)))

    def _save_button(self, n, img, center):
        cv2.imwrite(tpath(n), img)
        self.cfg["coords"][n] = list(center)
        save_config(self.cfg)
        self.log(f"Saved button '{n}'.", "ok")
        self.refresh_setup()

    def test_button(self):
        n = self.selected(self.btn_tree, "button")
        if not n:
            return

        def done(frame):
            r = self.vision.score(frame, n)
            if r is None:
                return self.log(f"'{n}' has no image yet.", "warn")
            ok = r[0] >= self.cfg["match_confidence"]
            self.btn_tree.set(n, "Match", f"{r[0]:.2f}")
            self.log(f"'{n}': best match {r[0]:.2f} at ({r[1]}, {r[2]}) - "
                     + ("would be tapped." if ok else "below confidence, not on this screen?"),
                     "ok" if ok else "warn")
        self.with_screenshot(done)

    def capture_region(self):
        n = self.selected(self.ocr_tree, "region")
        if n:
            self.with_screenshot(lambda f: CaptureWindow(
                self, f, f"Drag a box around just the digits: {dict(OCR_REGIONS)[n]}",
                lambda c, ctr, b: self._save_region(n, b, f)))

    def _save_region(self, n, box, frame):
        self.cfg["ocr_regions"][n] = box
        save_config(self.cfg)
        self.refresh_setup()
        self._read_region(n, frame)

    def _read_region(self, n, frame):
        md = 1 if n == "damage_percent_region" else self.cfg["ocr_min_digits"]
        v = ocr_number(frame, self.cfg["ocr_regions"][n], self.cfg["ocr_region_padding_px"], md)
        self.ocr_tree.set(n, "Last read", "unreadable" if v is None else f"{v:,}")
        self.log(f"'{n}' reads: {'unreadable' if v is None else f'{v:,}'}", "warn" if v is None else "ok")

    def test_region(self):
        n = self.selected(self.ocr_tree, "region")
        if n and n not in self.cfg["ocr_regions"]:
            return self.log(f"Capture '{n}' first.", "warn")
        if n:
            self.with_screenshot(lambda f: self._read_region(n, f))

    def capture_point(self):
        n = self.selected(self.pt_tree, "point")
        if n:
            self.with_screenshot(lambda f: CaptureWindow(
                self, f, f"Drag a small box centred on: {dict(POINTS)[n]}",
                lambda c, ctr, b: self._save_point(n, ctr)))

    def _save_point(self, n, center):
        self.cfg["fixed_points"][n] = list(center)
        for line, keys in LINE_KEYS.items():  # a start / end set by hand: that line is start -> end again
            if n in keys:
                self.cfg["fixed_points"].pop(line, None)
        save_config(self.cfg)
        self.log(f"Saved point '{n}' at {center}.", "ok")
        self.refresh_setup()

    def preview_screen(self):
        def show(frame):
            win = tk.Toplevel(self)
            win.title("Emulator screen")
            win.configure(bg=BG)
            h, w = frame.shape[:2]
            s = min(S(1100) / w, S(640) / h, 1.0)
            win.photo = ImageTk.PhotoImage(Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)).resize(
                (int(w * s), int(h * s)), Image.LANCZOS))
            ttk.Label(win, image=win.photo).pack(padx=S(12), pady=S(12))
            ttk.Label(win, text=f"{w} x {h}", style="Muted.TLabel").pack(pady=S(0, 10))
        self.with_screenshot(show)

    def read_bar(self):
        """Log what auto-deploy would do with the troop bar on screen (start a search first)."""
        def work():
            cards = troop_bar(self.adb.screenshot())
            if not cards:
                return self.log("No troop bar on screen - start a search (scouting screen) first.", "warn")
            for x, y, kind, n in cards:
                self.log(f"  card at x={x}: {kind}" + (f" x{n}" if n is not None else ""))
        self.bg(work)

    def test_switch(self):
        if self.thread:
            return messagebox.showinfo("Farming is running", "Stop farming first, then test.")
        if not messagebox.askyesno("Test account switch", "Switch to the next account now?\n\nStart from the "
                                   "home village."):
            return

        def work():
            b = Bot(self.cfg, self.adb, self.emit)
            b._acc_idx = self.cfg.get("_last_account_idx", -1)
            try:
                ok = b.switch_account()
            except (Abort, ADBError) as e:
                return self.log(f"Switch test stopped: {e}", "warn")
            self.cfg["_last_account_idx"] = b._acc_idx
            self.log("Switch test: done." if ok else "Switch test: failed (see above).", "ok" if ok else "warn")
        self.bg(work)

    def test_upgrade(self, kind):
        """Start one builder/lab upgrade now (most expensive affordable), ignoring the on/off switches."""
        if self.thread:
            return messagebox.showinfo("Farming is running", "Stop farming first, then test.")
        if not messagebox.askyesno("Test upgrade", f"Start the most expensive {kind} upgrade you can afford "
                                   "now?\n\nStart from the home village. Gems and magic items are never used."):
            return

        def work():
            self.log(f"Testing a {kind} upgrade…")
            try:
                Bot(self.cfg, self.adb, self.emit).upgrade_from_list(kind)
            except (Abort, ADBError) as e:
                self.log(f"Upgrade test stopped: {e}", "warn")
        self.bg(work)

    def test_wall(self, cur):
        """Buy exactly one wall upgrade now, ignoring the storage threshold."""
        if self.thread:
            return messagebox.showinfo("Farming is running", "Stop farming first, then test the wall upgrade.")
        if not messagebox.askyesno("Test wall upgrade", f"Buy ONE wall upgrade with {cur} now?\n\n"
                                   "Start from the home village. Gems are never spent."):
            return

        def work():
            self.log(f"Testing a {cur} wall upgrade…")
            try:
                Bot(self.cfg, self.adb, self.emit).buy_wall(cur)
            except (Abort, ADBError) as e:
                self.log(f"Wall test stopped: {e}", "warn")
        self.bg(work)

    def ask_groq(self):
        """Shows what the AI supervisor would decide on the current screen (it doesn't tap)."""
        def work():
            if not self.cfg.get("groq_api_key"):
                return self.log("Add your Groq API key in Settings > Engine first.", "warn")
            self.log("Asking Groq about the current screen…")
            t = time.time()
            r = groq_ask(self.cfg, self.adb.screenshot(), RESCUE_PROMPT)
            if r is None:
                return self.log("Groq didn't answer - check the key/model in Settings and bot.log.", "err")
            self.log(f"Groq ({time.time() - t:.1f}s): screen={r.get('screen')}, action={r.get('action')} "
                     f"{r.get('target')!r}, button={r.get('button')} - {r.get('reason')}", "ok")
        self.bg(work)

    def setup_check(self):
        self.log("Setup check…")
        for m in self.missing_setup():
            self.log(f"Missing - {m}", "warn")
        frame = self.adb.screenshot()
        h, w = frame.shape[:2]
        bad = [f"{n} {tuple(b)}" for n, b in self.cfg["ocr_regions"].items() if b[2] > w or b[3] > h]
        bad += [f"{n} {tuple(p)}" for n, p in self.cfg["fixed_points"].items() if p[0] > w or p[1] > h]
        for b in bad:
            self.log(f"Outside the current {w}x{h} screen (resolution changed?): {b}", "warn")
        state = next((s for n, s in STATES if self.vision.find(frame, n, self.cfg["match_confidence"])), None)
        self.log(f"Screen is {w}x{h}; the bot thinks it's on: {STATE_LABELS[state]}.", "ok")
        if not HAVE_TESS or not os.path.exists(self.cfg["tesseract_path"]):
            self.log("Tesseract not found - install it or fix its path in Settings > Engine.", "err")
        if not self.missing_setup() and not bad:
            self.log("Everything required is set up.", "ok")
