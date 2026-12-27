"""The Upgrade planner page."""
import os
import tkinter as tk
from tkinter import messagebox, ttk

from PIL import Image, ImageTk

from lootfarmer.bot.core import Bot
from lootfarmer.config import save_config
from lootfarmer.gamedata import WIKI_DIR, category_of, max_level, time_to_max, wiki_data
from lootfarmer.ui.theme import BG, CARD, CARD_HI, GOLD, LINE, MUTED, S, Segmented, TEXT, rounded


PLAN_CATS = ("All", "Heroes", "Army", "Defences", "Guardians", "Traps", "Resources", "Other")


class PlannerTab(ttk.Frame):
    """Per-account upgrade planner: every upgrade the account has left (from its last scan) as a card with its picture,
    current level and the max for its Town Hall; click a level to queue it. The queue is this account's order."""

    def __init__(self, app, parent):
        super().__init__(parent)
        self.app, self.cfg = app, app.cfg
        self._img = {}
        top = tk.Frame(self, bg=BG)
        top.pack(fill="x", pady=S(0, 4))
        self.acc = ttk.Combobox(top, state="readonly", width=14)
        self.acc.pack(side="left", padx=S(0, 12))
        self.acc.bind("<<ComboboxSelected>>", lambda e: self.refresh())
        self.base = tk.StringVar(value="home")
        Segmented(top, self.base, (("home", "Home Village"), ("builder", "Builder Base")), self.refresh).pack(side="left")
        tk.Label(top, text="Hall", bg=BG, fg=MUTED, font=("Segoe UI", 10)).pack(side="left", padx=S(14, 6))
        # every hall level there's data for (it used to stop at 18)
        self.hall = ttk.Combobox(top, width=4, state="readonly")
        self.hall.pack(side="left")
        self.hall.bind("<<ComboboxSelected>>", lambda e: self.set_hall())
        ttk.Button(top, text="Scan this account", style="Accent.TButton", command=self.scan).pack(side="right")
        self.info = tk.Label(self, bg=BG, fg=MUTED, font=("Segoe UI", 9), anchor="w", justify="left")
        self.info.pack(fill="x", pady=S(2, 8))
        self.info.bind("<Configure>", lambda e: self.info.config(wraplength=e.width - S(4)))

        body = ttk.Frame(self)
        body.pack(fill="both", expand=True)
        # left: this account's queue
        q = ttk.Frame(body, style="Card.TFrame", padding=S(14, 12))
        q.pack(side="left", fill="y")
        self.qtitle = tk.Label(q, bg=CARD, fg=TEXT, font=("Segoe UI", 11, "bold"))
        self.qtitle.pack(anchor="w")
        tk.Label(q, text="The top one is upgraded first.", bg=CARD, fg=MUTED, font=("Segoe UI", 9)).pack(
            anchor="w", pady=S(0, 6))
        self.qbox = self._scroller(q, S(232))
        ttk.Button(q, text="Clear plan", command=self.clear).pack(anchor="w", pady=S(8, 0))
        # right: cards
        r = ttk.Frame(body)
        r.pack(side="left", fill="both", expand=True, padx=S(12, 0))
        bar = tk.Frame(r, bg=BG)
        bar.pack(fill="x", pady=S(0, 6))
        self.cat = tk.StringVar(value="All")
        Segmented(bar, self.cat, [(c, c) for c in PLAN_CATS], self.draw_cards, padx=8).pack(side="left")
        self.search = ttk.Entry(bar, width=12)
        self.search.pack(side="right", padx=S(6, 0))
        tk.Label(bar, text="Search", bg=BG, fg=MUTED, font=("Segoe UI", 9)).pack(side="right", padx=S(8, 0))
        self.search.bind("<KeyRelease>", lambda e: self.draw_cards())
        self.cards = self._scroller(r, None)
        self._rz = None
        self.cards.canvas.bind("<Configure>", self._resized, add="+")
        self.accounts()
        self.refresh()

    # --- helpers ---
    def _scroller(self, parent, width):
        wrap = tk.Frame(parent, bg=CARD if width else BG)
        wrap.pack(fill="both", expand=True)
        cv = tk.Canvas(wrap, bg=CARD if width else BG, highlightthickness=0, **({"width": width} if width else {}))
        sb = ttk.Scrollbar(wrap, command=cv.yview, style=("Card." if width else "") + "Vertical.TScrollbar")
        inner = ttk.Frame(cv, style="Flat.TFrame" if width else "TFrame")
        inner.bind("<Configure>", lambda e: cv.configure(scrollregion=cv.bbox("all")))
        win = cv.create_window(0, 0, anchor="nw", window=inner)
        cv.bind("<Configure>", lambda e: cv.itemconfigure(win, width=e.width))
        cv.configure(yscrollcommand=sb.set)
        cv.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        wheel = lambda e: cv.yview_scroll(int(-e.delta / 120), "units")
        cv.bind("<Enter>", lambda e: cv.bind_all("<MouseWheel>", wheel))
        cv.bind("<Leave>", lambda e: cv.unbind_all("<MouseWheel>"))
        inner.canvas = cv
        return inner

    def icon(self, key, size):
        if (key, size) not in self._img:
            e = wiki_data().get(key) or {}
            try:
                im = Image.open(os.path.join(WIKI_DIR, e["icon"])).convert("RGBA")
                im.thumbnail((size, size))
                self._img[(key, size)] = ImageTk.PhotoImage(im)
            except Exception:
                self._img[(key, size)] = None
        return self._img[(key, size)]

    def accounts(self):
        names = sorted(set((self.cfg.get("scans") or {})) | set((self.cfg.get("plans") or {})) - {"?"})
        cur = getattr(getattr(self.app, "bot", None), "_last_name", None)
        self.acc["values"] = names
        pick = cur if cur in names else self.acc.get() if self.acc.get() in names else (names[0] if names else "")
        self.acc.set(pick)

    def scan_data(self):
        return ((self.cfg.get("scans") or {}).get(self.acc.get()) or {}).get(self.base.get()) or {}

    def plan(self):
        p = self.cfg.setdefault("plans", {}).setdefault(self.acc.get(), {})
        return p.setdefault(self.base.get(), [])

    def hall_level(self):
        sd = self.scan_data()
        if sd.get("hall"):
            return sd["hall"]
        # not on the list (maxed, or upgrading): at least what the list's next levels need
        reqs = [wiki_data()[r["key"]]["levels"][r["level"]]["req"] for r in sd.get("items", [])
                if r.get("key") and r.get("level") is not None and not r.get("upgrading")
                and r["level"] < len(wiki_data()[r["key"]]["levels"])
                and wiki_data()[r["key"]]["levels"][-1].get("hall") in ("town hall", "builder hall")]
        return max(reqs) if reqs else None

    def set_hall(self):
        try:
            v = int(self.hall.get())
        except ValueError:
            return
        sd = self.cfg.setdefault("scans", {}).setdefault(self.acc.get(), {}).setdefault(self.base.get(), {})
        sd["hall"] = v
        save_config(self.cfg)
        self.refresh()

    def groups(self):
        """{key: [(level, count), ...]} of what's left, from the scan (several levels per building possible)."""
        g = {}
        for r in self.scan_data().get("items", []):
            if r.get("key"):
                g.setdefault(r["key"], []).append((r.get("level"), r.get("count", 1), r.get("upgrading", False)))
        return g

    # --- drawing ---
    def refresh(self):
        if not self.winfo_exists():
            return
        self.accounts()
        sd, acc = self.scan_data(), self.acc.get()
        hall = self.hall_level()
        top = max((lv["req"] for e in wiki_data().values() if e["base"] == self.base.get() for lv in e["levels"]), default=19)
        self.hall["values"] = list(range(1, max(top, hall or 0) + 1))
        self.hall.set(hall or "")
        what = "Town Hall" if self.base.get() == "home" else "Builder Hall"
        if not acc:
            self.info.config(text="No account scanned yet - open the game on an account and click 'Scan this account'"
                                  " (farming also scans each account automatically).")
        elif not sd:
            self.info.config(text=f"{acc}: no {'Builder Base' if self.base.get() == 'builder' else 'home'} scan yet"
                                  " - click Scan while that village is showing in the game.")
        else:
            d = sd.get("discount", 1)
            secs, n, builders = time_to_max(sd, self.base.get())
            left = (f" · {n} upgrades to max this hall: {secs / 86400:,.0f} builder-days ≈ "
                    f"{secs / 86400 / builders:,.0f} days with {builders} builders" if n else " · ✓ everything max")
            self.info.config(text=f"{acc} · {what} {hall or '?'}{left} · scanned {sd.get('time', '?')}"
                                  + (" · exact levels from the game's data export" if sd.get("source") == "export"
                                     else "")
                                  + (f" · prices were {round((1 - d) * 100)}% off (Hammer Jam / Gold Pass) - "
                                     "levels worked out with that" if d < 1 else ""))
        self.qtitle.config(text="Upgrade order")
        self.build_cards()
        self.draw_queue()

    # plain tk widgets inside the lists: themed ttk ones made each redraw take seconds
    def _lbl(self, parent, text="", bold=False, muted=False, size=10, **kw):
        return tk.Label(parent, text=text, bg=kw.pop("bg", CARD), fg=MUTED if muted else TEXT, anchor="w",
                        font=("Segoe UI", size, "bold" if bold else "normal"), justify="left", **kw)

    def _chip(self, parent, text, cmd):
        c = tk.Label(parent, text=text, bg=CARD_HI, fg=TEXT, font=("Segoe UI", 9, "bold"), padx=S(7), pady=S(3),
                     cursor="hand2")
        c.bind("<Button-1>", lambda e: cmd())
        return c

    def draw_queue(self):
        for w in self.qbox.winfo_children():
            w.destroy()
        plan, g = self.plan(), self.groups()
        if not plan:
            self._lbl(self.qbox, "Nothing queued yet.\nClick a level on a building →", muted=True).pack(
                anchor="w", pady=S(6))
        for i, it in enumerate(plan):
            e = wiki_data().get(it["key"], {})
            left = sum(c for lv, c, up in g.get(it["key"], []) if lv is not None and lv < it["to"] and not up)
            row = tk.Frame(self.qbox, bg=CARD, pady=S(3))
            row.pack(fill="x")
            self._lbl(row, f"{i + 1}.", muted=True, width=3).pack(side="left")
            ic = self.icon(it["key"], S(34))
            if ic:
                tk.Label(row, image=ic, bg=CARD).pack(side="left")
            txt = tk.Frame(row, bg=CARD)
            txt.pack(side="left", fill="x", expand=True, padx=S(6, 0))
            self._lbl(txt, f"{e.get('name', it['key'])} → {it['to']}", bold=True).pack(anchor="w")
            self._lbl(txt, f"{left} to upgrade" if left else "✓ reached (or upgrading)", muted=True,
                      size=9).pack(anchor="w")
            for sym, cmd in (("✕", lambda i=i: self.remove(i)), ("▼", lambda i=i: self.move(i, 1)),
                             ("▲", lambda i=i: self.move(i, -1))):
                self._chip(row, sym, cmd).pack(side="right", padx=S(1))

    def build_cards(self):
        """One card per building this account can still upgrade - built once per account / village / scan."""
        if self.cards.canvas.winfo_width() <= 100:
            return  # not laid out yet: _resized builds them as soon as the page has its width
        g, hall = self.groups(), self.hall_level()
        hero_hall = self.scan_data().get("hero_hall")
        sig = (self.acc.get(), self.base.get(), self.scan_data().get("time"), hall, hero_hall,
               tuple(sorted((k, tuple(v)) for k, v in g.items())))
        if sig == getattr(self, "_sig", None):
            return self.draw_cards()
        self._sig = sig
        for w in self.cards.winfo_children():
            w.destroy()
        self._cards = {}
        self._empty = self._lbl(self.cards, "Nothing to show - scan the account first (or change the filter).",
                                muted=True, bg=BG)
        self.update_idletasks()
        avail = self.cards.canvas.winfo_width()
        self._ncols = self._cols(avail)  # 2 columns when the window is narrower
        for c in range(3):
            self.cards.columnconfigure(c, weight=1 if c < self._ncols else 0, uniform="card" if c < self._ncols else "")
        self._card_w = self._col_width(avail)  # chips wrap inside it
        for k in g:
            if k == "home:wall":
                continue  # bought with gold/elixir, not builders: the dashboard's Walls card
            e = wiki_data()[k]
            levels = sorted(((lv, c, up) for lv, c, up in g[k] if lv is not None), key=lambda x: x[0])
            cur = min((lv for lv, c, up in levels), default=None)
            mx = max_level(k, hall, hero_hall)
            have = ", ".join(("not built yet" if lv == 0 else f"lvl {lv}") + (f" ×{c}" if c > 1 else "")
                             + (" ⏳" if up else "") for lv, c, up in levels) or "level unknown"
            self._cards[k] = self._card(k, e, have, cur, mx)
        self.draw_cards()

    def draw_cards(self):
        """Filter / search: just show or hide the cards already built."""
        cards = getattr(self, "_cards", {})
        for c in cards.values():
            c["frame"].grid_remove()
        self._empty.grid_remove()
        cat, q = self.cat.get().lower(), self.search.get().strip().lower()
        order = [c.lower() for c in PLAN_CATS[1:]]
        keys = sorted((k for k, c in cards.items() if (cat == "all" or c["cat"] == cat) and (not q or q in c["name"])),
                      key=lambda k: (order.index(cards[k]["cat"]) if cards[k]["cat"] in order else 99,
                                     cards[k]["name"]))
        for n, k in enumerate(keys):
            cards[k]["frame"].grid(row=n // self._ncols, column=n % self._ncols, sticky="nsew", padx=S(0, 8), pady=S(0, 8))
        if not keys:
            self._empty.grid(row=0, column=0, columnspan=3, sticky="w", pady=S(10))
        self.update_chips()
        self.cards.canvas.yview_moveto(0)

    def _col_width(self, avail):
        return max(S(190), avail // self._cols(avail) - S(8)) if avail > 100 else S(300)

    @staticmethod
    def _cols(avail):
        return 3 if avail >= S(720) or avail <= 100 else 2

    def _resized(self, e):
        """Window resized (or first laid out): rebuild the cards at the new column width, once it settles."""
        if self._cols(e.width) != getattr(self, "_ncols", 0) or abs(self._col_width(e.width) - getattr(self, "_card_w", 0)) > S(4):
            if self._rz:
                self.after_cancel(self._rz)
            self._rz = self.after(200 if getattr(self, "_card_w", 0) else 1, lambda: (setattr(self, "_sig", None), self.build_cards()))

    def _card(self, k, e, have, cur, mx):
        """One card = ONE canvas (icon, text and level chips are canvas items): a widget per label made the
        window take seconds to show 50 cards."""
        cv = tk.Canvas(self.cards, bg=BG, highlightthickness=0, width=self._card_w, height=S(10))
        bg = cv.create_polygon(0, 0, 0, 0, smooth=True, fill=CARD, outline=LINE)
        # (rows are as tall as their tallest card: the background follows)
        cv.bind("<Configure>", lambda e: cv.coords(bg, *rounded(1, 1, e.width - 2, e.height - 2, S(12))))
        pad, right = S(12), self._card_w - S(12)
        ic = self.icon(k, S(44))
        if ic:
            cv.create_image(pad, pad, image=ic, anchor="nw")
        tx = pad + S(54)
        y = cv.bbox(cv.create_text(tx, pad, text=e["name"], anchor="nw", fill=TEXT,
                                   font=("Segoe UI", 10, "bold"), width=right - tx))[3]
        y = cv.bbox(cv.create_text(tx, y + S(2), text=have, anchor="nw", fill=MUTED, font=("Segoe UI", 9),
                                   width=right - tx))[3]
        if mx:
            y = cv.bbox(cv.create_text(tx, y + S(2), text=f"max {mx}", anchor="nw", fill=MUTED,
                                       font=("Segoe UI", 9)))[3]
        y = max(y, pad + S(44)) + S(8)
        info = {"frame": cv, "chips": [], "x": None, "name": e["name"].lower(), "cat": category_of(k.split(":", 1)[1])}
        if cur is None or mx is None or cur >= mx:
            y = cv.bbox(cv.create_text(pad, y, anchor="nw", fill=MUTED, font=("Segoe UI", 9), text=(
                "✓ Maxed" if cur is not None and mx and cur >= mx else "(level couldn't be read)")))[3]
            cv.configure(height=y + pad)
            return info
        x, row = [pad], [0]

        def chip(text, cmd, line):
            line = max(line, row[0])  # stay on the row an earlier chip wrapped to
            t = cv.create_text(x[0] + S(7), line + S(3), text=text, anchor="nw", fill=TEXT,
                               font=("Segoe UI", 9, "bold"))
            x0, y0, x1, y1 = cv.bbox(t)
            if x1 + S(7) > right and x[0] > pad + S(60):  # no room left on this row: wrap under it
                cv.move(t, pad - x[0], y1 - y0 + S(12))
                row[0] = line + y1 - y0 + S(12)
                x0, y0, x1, y1 = cv.bbox(t)
            r = cv.create_polygon(*rounded(x0 - S(7), y0 - S(3), x1 + S(7), y1 + S(3), S(6)), smooth=True, fill=CARD_HI)
            cv.tag_lower(r, t)
            for item in (t, r):
                cv.tag_bind(item, "<Button-1>", lambda ev: cmd())
                cv.tag_bind(item, "<Enter>", lambda ev: cv.configure(cursor="hand2"))
                cv.tag_bind(item, "<Leave>", lambda ev: cv.configure(cursor=""))
            x[0] = x1 + S(11)
            return r, t
        line = y
        x[0] = cv.bbox(cv.create_text(pad, line + S(3), text="Up to:", anchor="nw", fill=MUTED,
                                      font=("Segoe UI", 9)))[2] + S(6)
        targets = list(range(cur + 1, mx + 1))
        many = len(targets) > 6  # heroes have dozens of levels: next few + max, plus a picker for any level
        if many:
            targets = targets[:4] + [mx]
        for lv in targets:
            info["chips"].append((lv, chip(("MAX " if lv == mx else "") + str(lv), lambda lv=lv: self.add(k, lv),
                                           line)))
        gone = cv.create_text(right, pad, text="✕", anchor="ne", fill=GOLD, font=("Segoe UI", 11, "bold"))  # top right
        cv.tag_bind(gone, "<Button-1>", lambda ev: self.remove_key(k))
        cv.tag_bind(gone, "<Enter>", lambda ev: cv.configure(cursor="hand2"))
        cv.tag_bind(gone, "<Leave>", lambda ev: cv.configure(cursor=""))
        info["x"] = (gone,)
        y = max(cv.bbox(i)[3] for i in cv.find_all() if i != bg) + S(8)
        if many:
            x[0] = cv.bbox(cv.create_text(pad, y + S(3), text="or level", anchor="nw", fill=MUTED,
                                          font=("Segoe UI", 9)))[2] + S(6)
            sp = tk.Spinbox(cv, from_=cur + 1, to=mx, width=5, bg=CARD_HI, fg=TEXT, buttonbackground=CARD,
                            relief="flat", insertbackground=TEXT)
            x[0] = cv.bbox(cv.create_window(x[0], y, window=sp, anchor="nw"))[2] + S(6)
            chip("Set", lambda: self.add(k, min(mx, max(cur + 1, int(sp.get())))) if sp.get().isdigit() else None, y)
            y = max(cv.bbox(i)[3] for i in cv.find_all() if i != bg) + S(4)
        cv.configure(height=y + pad)
        return info

    def update_chips(self, keys=None):
        """Highlight the chosen target levels (only the cards that changed)."""
        want = {it["key"]: it["to"] for it in self.plan()}
        cards = getattr(self, "_cards", {})
        for k in (keys if keys is not None else cards):
            c = cards.get(k)
            if not c:
                continue
            for lv, (r, t) in c["chips"]:
                on = want.get(k, 0) >= lv
                c["frame"].itemconfigure(r, fill=GOLD if on else CARD_HI)
                c["frame"].itemconfigure(t, fill="#1b1405" if on else TEXT)
            if c["x"] is not None:
                for item in c["x"]:
                    c["frame"].itemconfigure(item, state="normal" if k in want else "hidden")

    # --- editing (saved straight away; the bot reads it on its next builder check) ---
    def add(self, key, to):
        plan = self.plan()
        it = next((x for x in plan if x["key"] == key), None)
        if it:
            it["to"] = to
        else:
            plan.append({"key": key, "to": to})
        self.save([key])

    def remove(self, i):
        plan = self.plan()
        if 0 <= i < len(plan):
            key = plan.pop(i)["key"]
            self.save([key])

    def remove_key(self, key):
        plan = self.plan()
        plan[:] = [x for x in plan if x["key"] != key]
        self.save([key])

    def move(self, i, d):
        plan = self.plan()
        if 0 <= i + d < len(plan):
            plan[i], plan[i + d] = plan[i + d], plan[i]
            self.save([])

    def clear(self):
        if self.plan() and messagebox.askyesno("Clear", f"Remove every target for {self.acc.get()} "
                                                        f"({'Builder Base' if self.base.get() == 'builder' else 'home'})?",
                                               parent=self):
            self.plan().clear()
            self.save(None)

    def save(self, keys=None):
        save_config(self.cfg)
        self.draw_queue()
        self.update_chips(keys)

    def scan(self):
        if self.app.thread:
            return messagebox.showinfo("Scan", "Farming is running - the bot scans each account by itself whenever "
                                               "it checks the builders. Stop farming to scan right now.", parent=self)
        self.info.config(text="Scanning - reading the builder list in the game…")

        def work():
            try:
                acc, kind = Bot(self.cfg, self.app.adb, self.app.emit).scan_now()
            except Exception as e:
                msg = f"Scan failed: {e}"
                return self.app.ui(lambda: self.info.config(text=msg))

            def done():
                if self.winfo_exists():
                    self.accounts()
                    self.acc.set(acc)
                    self.base.set("builder" if kind.startswith("bb_") else "home")
                    self.refresh()
            self.app.ui(done)
        self.app.bg(work)
