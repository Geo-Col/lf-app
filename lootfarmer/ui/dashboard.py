"""App: the Dashboard page."""
import time
import tkinter as tk
from tkinter import ttk

from lootfarmer.ui.theme import CARD, DEEP, GOLD, MUTED, PINK, RED, S, TEXT


class Dashboard:
    """App: the Dashboard page."""

    def _build_dashboard(self, tab):
        tab.columnconfigure(0, weight=58, uniform="dash")  # uniform: the live view keeps its share whatever the
        tab.columnconfigure(1, weight=42, uniform="dash")  # numbers on the right need
        tab.rowconfigure(0, weight=1)
        left = ttk.Frame(tab)
        left.grid(row=0, column=0, sticky="nsew", padx=S(0, 6))
        left.rowconfigure(0, weight=1)
        left.columnconfigure(0, weight=1)
        live = self.card(left, None, row=0, column=0)
        top = tk.Frame(live, bg=CARD)
        top.pack(fill="x", pady=S(0, 8))
        self.dot = tk.Canvas(top, width=S(12), height=S(12), bg=CARD, highlightthickness=0)
        self.dot_id = self.dot.create_oval(S(2), S(2), S(10), S(10), fill=MUTED, width=0)
        self.dot.pack(side="left", padx=S(0, 7))
        self.state_label = ttk.Label(top, text="Idle", style="Big.TLabel", foreground=MUTED)
        self.state_label.pack(side="left")
        self.stat_labels = {"runtime": tk.Label(top, text="—", bg=CARD, fg=MUTED, font=("Segoe UI", 10, "bold"))}
        self.stat_labels["runtime"].pack(side="right")
        self._pulse()
        self.preview = tk.Canvas(live, bg=DEEP, highlightthickness=0, height=S(200), width=S(200))
        self.preview.pack(fill="both", expand=True)
        self._photo = None

        def hint(e):  # what an empty live view says, in the middle whatever its size
            if self.preview.find_withtag("hint") or not self.preview.find_all():
                self.preview.delete("hint")
                self.preview.create_image(e.width // 2, e.height // 2 - S(28), image=self.ui_icon("king", S(54)), tags="hint")
                self.preview.create_text(e.width // 2, e.height // 2 + S(22), text="Pick a mode and press Start",
                                         fill=TEXT, font=("Segoe UI", 11, "bold"), tags="hint")
                self.preview.create_text(e.width // 2, e.height // 2 + S(43), text="The game shows here while farming",
                                         fill=MUTED, font=("Segoe UI", 9), tags="hint")
        self.preview.bind("<Configure>", hint)

        stats = self.card(left, None, row=1, column=0, pady=S(10, 0))
        for i, (key, title) in enumerate((("attacks", "Attacks"), ("skipped", "Skipped"), ("walls", "Walls"),
                                          ("upgrades", "Upgrades"), ("switches", "Switches"),
                                          ("recoveries", "Restarts"), ("errors", "Errors"))):
            stats.columnconfigure(i, weight=1, uniform="s")
            self.stat_labels[key] = tk.Label(stats, text="0", bg=CARD, fg=TEXT, font=(self._font, 15, "bold"), pady=0)
            self.stat_labels[key].grid(row=0, column=i)
            tk.Label(stats, text=title, bg=CARD, fg=MUTED, font=("Segoe UI", 8), pady=0).grid(row=1, column=i)

        side = ttk.Frame(tab)
        side.grid(row=0, column=1, sticky="nsew", padx=S(6, 0))
        side.columnconfigure(0, weight=1)
        side.rowconfigure(2, weight=1)
        res = self.card(side, "Loot", row=0, column=0)
        self.res_card_title = res.winfo_children()[0]
        grid = tk.Frame(res, bg=CARD)
        grid.pack(fill="x")
        grid.columnconfigure(1, weight=1)
        self.res_labels, self.rate_labels, self.rate_icons, self.dark_cells, self.bb_view = {}, {}, {}, [], False
        for i, (key, col, icon) in enumerate((("gold", GOLD, "gold"), ("elixir", PINK, "elixir"),
                                              ("dark", "#b9a3ff", "dark"))):
            ic = self.rate_icons[key] = tk.Label(grid, image=self.ui_icon(icon, S(28)), bg=CARD, width=S(34))
            ic.grid(row=i, column=0, sticky="w", pady=S(5))
            have = tk.Frame(grid, bg=CARD)
            have.grid(row=i, column=1, sticky="w", padx=S(8, 0))
            if key == "dark":
                tk.Label(have, text="Dark Elixir", bg=CARD, fg=col, font=(self._font, 13, "bold"), pady=0).pack(anchor="w")
            else:
                self.res_labels["s_" + key] = tk.Label(have, text="—", bg=CARD, fg=col, font=(self._font, 15, "bold"),
                                                       pady=0)
                self.res_labels["s_" + key].pack(anchor="w")
                tk.Label(have, text="in storage", bg=CARD, fg=MUTED, font=("Segoe UI", 8), pady=0).pack(anchor="w")
            got = tk.Frame(grid, bg=CARD)
            got.grid(row=i, column=2, sticky="e")
            per = tk.Label(got, text="—", bg=CARD, fg=TEXT, font=(self._font, 11, "bold"), pady=0)
            per.pack(anchor="e")
            tot = tk.Label(got, text="per hour", bg=CARD, fg=MUTED, font=("Segoe UI", 8), pady=0)
            tot.pack(anchor="e")
            self.rate_labels[key] = (per, tot)
            if key == "dark":
                self.dark_cells = [ic, have, got]
        self.acc_box = tk.Frame(res, bg=CARD)  # one line per account
        self.acc_box.pack(fill="x")
        self.render_loot()
        lc = self.card(side, "Lifetime", row=1, column=0, pady=S(10, 0))
        self.life_box = tk.Frame(lc, bg=CARD)
        self.life_box.pack(fill="x")
        self.render_lifetime()
        act = self.card(side, "Activity", row=2, column=0, pady=S(10, 0))
        self.mini_log = self.text_widget(act, 3)
        self.mini_log.configure(bg=CARD, padx=0, pady=0, font=("Segoe UI", 9), width=20)
        self.mini_log.pack(fill="both", expand=True)

    def _tree(self, parent, cols, widths, height):
        t = ttk.Treeview(parent, columns=cols, show="headings", height=height, selectmode="browse")
        for c, w in zip(cols, widths):
            t.heading(c, text=c, anchor="w")
            t.column(c, width=S(w), anchor="w", stretch=c == cols[0])
        t.tag_configure("ok", foreground=TEXT)
        t.tag_configure("missing", foreground=RED)
        t.tag_configure("optional", foreground=MUTED)
        return t

    def res_icon(self, k):
        """'gold' -> 'bgold' etc. while the bot is on the Builder Base."""
        return {"gold": "bgold", "elixir": "belixir"}.get(k, k) if self.bb_view else k

    def set_bb_view(self, bb):
        """Builder Base: Builder Gold / Builder Elixir icons everywhere, no Dark Elixir. Home: the normal ones."""
        if bb == self.bb_view:
            return
        self.bb_view = bb
        self.res_card_title.config(text="BUILDER BASE LOOT" if bb else "LOOT")
        for k, lbl in self.rate_icons.items():
            lbl.config(image=self.ui_icon(self.res_icon(k), S(28)))
        for w in self.dark_cells:
            w.grid_remove() if bb else w.grid()
        self.render_loot()

    def render_loot(self):
        """Per-account session loot + per-hour rates (loot / time since Start), with an all-accounts total."""
        rows = getattr(self, "loot_rows", {})
        hrs = max((time.time() - self.started_at) / 3600, 1 / 60) if self.started_at else None
        short = lambda v: f"{v / 1e6:.2f}M" if v >= 1e6 else f"{v / 1e3:.0f}k" if v >= 1e3 else str(int(v))
        rate = lambda v: short(v / hrs) if hrs else "-"
        items = sorted(rows.items())
        if len(items) > 1:
            items.append(("All accounts", [sum(r[i] for _, r in items) for i in range(4)]))
        self.loot_view = [[acc, short(g), rate(g), short(e), rate(e), short(dk), rate(dk), n]
                          for acc, (g, e, dk, n) in items]
        tot = [sum(r[i] for r in rows.values()) for i in range(4)]
        for i, key in enumerate(("gold", "elixir", "dark")):
            per, total = self.rate_labels[key]
            per.config(text=f"{rate(tot[i])} / h" if hrs and rows else "—")
            total.config(text=f"{short(tot[i])} total" if rows else "per hour")
        for w in self.acc_box.winfo_children():
            w.destroy()
        # one account: that's the totals. Many: the five that got the most (the phone view lists them all)
        top = sorted(sorted(rows, key=lambda a: -sum(rows[a][:2]))[:5]) if len(rows) > 1 else ()
        for acc, (g, e, dk, n) in ((a, rows[a]) for a in top):
            row = tk.Frame(self.acc_box, bg=CARD, pady=S(2))
            row.pack(fill="x")
            tk.Label(row, text=acc, bg=CARD, fg=TEXT, font=("Segoe UI", 9, "bold"), width=11, anchor="w").pack(
                side="left")
            for v, icon, col in ((g, "gold", GOLD), (e, "elixir", PINK), (dk, "dark", "#b9a3ff"), (n, "king", TEXT)):
                if icon == "dark" and self.bb_view:
                    continue
                tk.Label(row, image=self.ui_icon(self.res_icon(icon), S(15)), bg=CARD).pack(side="left", padx=S(7, 2))
                tk.Label(row, text=str(v) if icon == "king" else short(v), bg=CARD, fg=col,
                         font=("Segoe UI", 9, "bold")).pack(side="left")

    def lifetime_view(self):
        """[(icon, colour, total text)] + 'N attacks since ...' - the Lifetime loot card (and the phone's)."""
        lt = self.cfg.get("lifetime_loot") or {}
        big = lambda v: f"{v / 1e9:.2f}B" if v >= 1e9 else f"{v / 1e6:.1f}M" if v >= 1e6 else f"{v:,}"
        cells = [(i, c, big(lt.get(k, 0))) for k, i, c in (("gold", "gold", GOLD), ("elixir", "elixir", PINK),
                                                            ("dark", "dark", "#b9a3ff"))]
        if lt.get("bgold") or lt.get("belixir"):
            cells += [(i, c, big(lt.get(k, 0))) for k, i, c in (("bgold", "bgold", GOLD), ("belixir", "belixir", PINK))]
        n = lt.get("attacks", 0) + lt.get("bb_attacks", 0)
        return cells, (f"{n:,} attacks since {lt['since']}" if lt.get("since") else
                       "Counts every attack from now on - it never resets.")

    def render_lifetime(self):
        for w in self.life_box.winfo_children():
            w.destroy()
        cells, note = self.lifetime_view()
        grid = tk.Frame(self.life_box, bg=CARD)
        grid.pack(fill="x")
        for i, (icon, col, txt) in enumerate(cells):
            cell = tk.Frame(grid, bg=CARD)
            cell.grid(row=i // 3, column=i % 3, sticky="w", padx=S(0, 14), pady=S(1))
            tk.Label(cell, image=self.ui_icon(icon, S(18)), bg=CARD).pack(side="left", padx=S(0, 5))
            tk.Label(cell, text=txt, bg=CARD, fg=col, font=(self._font, 12, "bold")).pack(side="left")
        tk.Label(self.life_box, text=note, bg=CARD, fg=MUTED, font=("Segoe UI", 9), anchor="w").pack(
            fill="x", pady=S(3, 0))

    def reset_dashboard(self):
        for k, lbl in self.stat_labels.items():
            lbl.config(text="0" if k != "runtime" else "0h 00m")
        for lbl in self.res_labels.values():
            lbl.config(text="—")
        self.loot_rows, self.loot_view = {}, []
        self.render_loot()
