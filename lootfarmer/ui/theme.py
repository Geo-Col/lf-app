"""Look and feel: modes, colours, scaling, animation, the Pill toggle."""
import ctypes
import os
import tempfile
import tkinter as tk
from tkinter import ttk
import tkinter.font as tkfont

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageTk
import sv_ttk

from lootfarmer.config import APP_VERSION


# ---------------------------------------------------------------------------
# UI
# ---------------------------------------------------------------------------
BG, CARD, MUTED, TEXT = "#0d0f16", "#161a25", "#8a93a8", "#f2f4f9"  # page, card, secondary text, text
SIDE, NAV_ON = "#0a0c11", "#1c2130"  # sidebar, selected page
CARD2, CARD_HI, DEEP, LINE = "#1f2534", "#2b3347", "#0a0c12", "#222838"  # tile in a card, hover, wells, borders
# what the mode picker shows: mode -> (name, what it does, icon in wiki/ui), grouped by village
MODES = {"farm": ("Farm & Upgrade", "Attacks and keeps every builder, the lab and pets busy.", "king"),
         "loot": ("Attack Only", "Just attacks on this account - no upgrades, walls or switching.", "gold"),
         "loot_rotate": ("Fill & Switch", "Attacks until storages are full, then switches account.", "builder_icon"),
         "walls": ("Walls", "Farms and spends the storages on walls.", "wall"),
         "bb_farm": ("Farm & Upgrade", "Builder Base attacks and upgrades.",
                     "builderhall"),
         "bb_loot": ("Attack Only", "Builder Base attacks only - daily stars and loot.", "bgold"),
         "bb_elixir": ("Elixir Farm", "Quick surrenders, with the Elixir Cart claimed every 10 attacks.", "belixir"),
         "bb_walls": ("Walls", "Builder Base walls: farms and buys them.", "wall")}
VILLAGES = (("Home Village", ("farm", "loot", "loot_rotate", "walls")), ("Builder Base", ("bb_farm", "bb_loot", "bb_elixir", "bb_walls")))
mode_name = lambda m: f"{MODES[m][0]} · {'Builder Base' if m.startswith('bb_') else 'Home Village'}"
GREEN, AMBER, RED, BLUE, GOLD, PINK = "#3ddc97", "#f2b84b", "#ff6b6b", "#5aa9ff", "#f5b942", "#e07bff"


def mix(a, b, t):
    """Colour between a and b ('#rrggbb'), t 0..1."""
    a, b = [int(a[i:i + 2], 16) for i in (1, 3, 5)], [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(a, b))


def retheme(root):
    """Sun Valley's dark sprites (buttons, inputs, switches...) recoloured to the app's palette: neutral greys get
    the navy tint of BG/CARD, the blue accent becomes Clash gold. Then flat rounded cards and matching colours."""
    try:  # (Tk hands sprites back without their alpha: recolour the sheet's PNG, then cut every sprite again)
        sheet = os.path.join(os.path.dirname(sv_ttk.__file__), "theme", "spritesheet_dark.png")
        path = os.path.join(tempfile.gettempdir(), f"lootfarmer_sprites_{APP_VERSION}_{int(os.path.getmtime(sheet))}.png")
        im = None if os.path.exists(path) else Image.open(sheet).convert("RGBA")  # recoloured once per version
    except OSError:
        path = im = None
    if im is not None:
        a = np.asarray(im).astype(np.float32)
        rgb = a[:, :, :3]
        hsv0 = cv2.cvtColor(rgb.astype(np.uint8), cv2.COLOR_RGB2HSV)  # the accent, found before any tinting
        blue = (hsv0[:, :, 0] >= 90) & (hsv0[:, :, 0] <= 115) & (hsv0[:, :, 1] > 70)  # #57c8ff, #2f60d8
        sat = rgb.max(axis=2) - rgb.min(axis=2)
        v = rgb.mean(axis=2)
        t = np.clip((v - 70) / 110, 0, 1)[:, :, None]  # dark greys tinted fully, light ones (ticks) kept
        tint = np.stack([v * 0.78, v * 0.86, v * 1.06 + 6], axis=2)
        rgb = np.where((sat < 20)[:, :, None], tint * (1 - t) + rgb * t, rgb)
        u8 = np.clip(rgb, 0, 255).astype(np.uint8)
        hsv = cv2.cvtColor(u8, cv2.COLOR_RGB2HSV)
        hsv[:, :, 0] = np.where(blue, 20, hsv[:, :, 0])  # -> gold (OpenCV hue 20 = 40 degrees)
        hsv[:, :, 1] = np.where(blue, np.minimum(hsv[:, :, 1], 190), hsv[:, :, 1])
        u8 = np.where(blue[:, :, None], cv2.cvtColor(hsv, cv2.COLOR_HSV2RGB), u8)
        Image.fromarray(np.dstack([u8, a[:, :, 3].astype(np.uint8)]), "RGBA").save(path + ".tmp", "PNG")
        os.replace(path + ".tmp", path)
    if path:
        root.tk.call("spritesheet", "configure", "-file", path)
        root.tk.eval("""foreach {n x y w h} $::spriteinfo {
            $::ttk::theme::sv_dark::I($n) copy spritesheet -from $x $y [expr {$x+$w}] [expr {$y+$h}] -compositingrule set
        }""")
    # the theme re-applies its base colours on every <<ThemeChanged>>: give it ours, so they stick
    root.tk.eval(f"set ttk::theme::sv_dark::colors(-bg) {CARD}; set ttk::theme::sv_dark::colors(-selbg) {GOLD}; "
                 f"set ttk::theme::sv_dark::colors(-selfg) #1b1405")
    root.tk.eval("configure_colors")
    s = ttk.Style(root)
    imgs = root._theme_imgs = []  # (Tk drops an image nobody holds)

    def sprite(w, h, radius, fill, outline=None, dot=None):
        """A rounded shape at this screen's scale, drawn 3x and scaled down: smooth corners. dot: a switch's knob
        ('left' / 'right', colour)."""
        k, (w, h, radius) = 3, S(w, h, radius)
        im = Image.new("RGBA", (w * k, h * k), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        d.rounded_rectangle((0, 0, w * k - 1, h * k - 1), radius=radius * k, fill=fill, outline=outline,
                            width=max(1, S(1)) * k if outline else 0)
        if dot:
            m, r = S(3) * k, h * k - 2 * S(3) * k
            x = m if dot[0] == "left" else w * k - m - r
            d.ellipse((x, m, x + r, m + r), fill=dot[1])
        imgs.append(ImageTk.PhotoImage(im.resize((w, h), Image.LANCZOS), master=root))
        return imgs[-1]

    def nine(name, radius, rest, *states, padding=0):
        """A stretchable rounded background: its look at rest, then (state, fill, outline) for the others."""
        size = 2 * radius + 4
        make = lambda look: sprite(size, size, radius, *look)
        s.element_create(name, "image", make(rest), *[(st, make(look)) for st, *look in states],
                         border=S(radius), padding=padding, sticky="nsew")

    nine("LF.Card.field", 14, (CARD, LINE), padding=S(4))
    nine("LF.Tile.field", 10, (CARD2,), padding=S(2))
    nine("LF.Button.bg", 9, (CARD2, LINE), ("disabled", CARD, LINE), ("pressed", LINE, LINE), ("active", CARD_HI, CARD_HI))
    nine("LF.Accent.bg", 9, (GOLD,), ("disabled", CARD_HI), ("pressed", "#d99f2c"), ("active", "#ffcf6e"))
    nine("LF.Field.bg", 8, (DEEP, LINE), ("disabled", CARD, LINE), ("focus", DEEP, GOLD), ("active", DEEP, CARD_HI))
    s.element_create("LF.Switch.ind", "image", sprite(38, 22, 11, CARD_HI, None, ("left", "#aab2c5")),
                     ("selected", sprite(38, 22, 11, GOLD, None, ("right", "#1b1405"))), sticky="w")
    s.element_create("LF.trough", "image", sprite(12, 24, 0, (0, 0, 0, 0)), sticky="ns")
    s.element_create("LF.thumb", "image", sprite(8, 24, 4, CARD_HI),
                     ("disabled", sprite(8, 24, 4, (0, 0, 0, 0))), ("pressed", sprite(8, 24, 4, MUTED)),
                     ("active", sprite(8, 24, 4, "#3a445e")), border=S(4), sticky="ns")
    s.layout("Card.TFrame", [("LF.Card.field", {"sticky": "nsew", "children": [
        ("Card.padding", {"expand": 1, "sticky": "nsew"})]})])
    s.layout("Tile.TFrame", [("LF.Tile.field", {"sticky": "nsew", "children": [
        ("Tile.padding", {"expand": 1, "sticky": "nsew"})]})])
    for st, bg in (("TButton", "LF.Button.bg"), ("Accent.TButton", "LF.Accent.bg")):
        s.layout(st, [(bg, {"sticky": "nsew", "children": [("Button.padding", {"sticky": "nsew", "children": [
            ("Button.label", {"expand": 1})]})]})])
        s.configure(st, padding=S(14, 6, 14, 7), font=("Segoe UI", 10, "bold"))
    s.layout("TMenubutton", [("LF.Button.bg", {"sticky": "nsew", "children": [("Menubutton.padding", {
        "sticky": "nsew", "children": [("Menubutton.indicator", {"side": "right", "sticky": "e"}),
                                       ("Menubutton.label", {"side": "left"})]})]})])
    s.configure("TMenubutton", padding=S(12, 6, 10, 7), font=("Segoe UI", 10))
    s.layout("TEntry", [("LF.Field.bg", {"sticky": "nsew", "children": [("Entry.padding", {
        "sticky": "nsew", "children": [("Entry.textarea", {"sticky": "nsew"})]})]})])
    s.layout("TCombobox", [("LF.Field.bg", {"sticky": "nsew", "children": [("Combobox.padding", {
        "sticky": "nsew", "children": [("Combobox.arrow", {"side": "right", "sticky": "e"}),
                                       ("Combobox.textarea", {"sticky": "nsew"})]})]})])
    for st in ("TEntry", "TCombobox"):
        s.configure(st, padding=S(9, 5, 8, 6))
    for st in ("Switch.TCheckbutton", "Bg.Switch.TCheckbutton"):
        s.layout(st, [("Checkbutton.padding", {"sticky": "nsew", "children": [
            ("LF.Switch.ind", {"side": "left", "sticky": ""}), ("Checkbutton.label", {"side": "left"})]})])
        s.configure(st, padding=S(0, 3), font=("Segoe UI", 10))
    s.layout("Vertical.TScrollbar", [("LF.trough", {"sticky": "ns", "children": [
        ("LF.thumb", {"expand": 1, "sticky": "nsew"})]})])
    s.configure(".", background=CARD, foreground=TEXT, selectbackground=GOLD, selectforeground="#1b1405")
    s.configure("Flat.TFrame", background=CARD)
    s.configure("Vertical.TScrollbar", background=BG)
    s.configure("Card.Vertical.TScrollbar", background=CARD)
    s.configure("BgMuted.TLabel", background=BG, foreground=MUTED)
    for st in ("TLabel", "TCheckbutton", "Switch.TCheckbutton", "TRadiobutton", "Big.TLabel", "Muted.TLabel",
               "CardTitle.TLabel", "Title.TLabel", "Sub.TLabel", "Res.TLabel", "CardValue.TLabel", "Pill.TLabel"):
        s.configure(st, background=CARD, foreground=TEXT)
    for st in ("TFrame", "TNotebook", "Bg.TLabel", "Bg.Switch.TCheckbutton"):
        s.configure(st, background=BG)
    s.configure("Bg.Switch.TCheckbutton", foreground=TEXT)
    s.layout("Treeheading", [("Treeheading.cell", {"sticky": "nsew"}), ("Treeheading.padding", {"sticky": "nsew", "children": [
        ("Treeheading.text", {"sticky": "we"})]})])
    s.layout("Treeview", [("Treeview.treearea", {"sticky": "nsew"})])
    s.configure("Treeview", background=CARD, fieldbackground=CARD, foreground=TEXT, borderwidth=0)
    s.configure("Treeview.Heading", background=CARD, foreground=MUTED, font=("Segoe UI", 9, "bold"))
    s.map("Treeview", background=[("selected", CARD_HI)], foreground=[("selected", TEXT)])


def dark_title(win):
    """Windows' white title bar, dark and in the app's own colour (Windows 11; just dark on 10)."""
    try:
        dwm, h = ctypes.windll.dwmapi, ctypes.c_void_p(int(win.wm_frame(), 16))
        r, g, b = (int(SIDE[i:i + 2], 16) for i in (1, 3, 5))
        for attr, val in ((20, 1), (35, b << 16 | g << 8 | r)):  # immersive dark mode, caption colour
            dwm.DwmSetWindowAttribute(h, attr, ctypes.byref(ctypes.c_int(val)), 4)
    except Exception:
        pass  # only looks


LEVEL_COLORS = {"info": "#c3cad9", "ok": GREEN, "warn": AMBER, "err": RED}
UI_SCALE = 1.0  # set from the real DPI at startup so the layout isn't tiny on 150-200% displays


def S(*v):
    r = tuple(int(round(x * UI_SCALE)) for x in v)
    return r if len(r) > 1 else r[0]


def fade(w, key, opt, to, ms=160, item=None):
    """Animate a colour option (bg / fg / a canvas item's fill or outline) to `to` over `ms`. One animation per
    (widget, key) at a time: a new one takes over from wherever the last one got to."""
    jobs = w.__dict__.setdefault("_fades", {})
    if key in jobs:
        w.after_cancel(jobs.pop(key))
    get = (lambda: w.itemcget(item, opt)) if item else (lambda: w.cget(opt))
    put = (lambda c: w.itemconfigure(item, **{opt: c})) if item else (lambda c: w.config(**{opt: c}))
    start = get() or to
    if not start.startswith("#") or len(start) != 7:
        return put(to)
    steps = max(1, ms // 16)

    def step(i=1):
        put(mix(start, to, 1 - (1 - i / steps) ** 3))  # ease-out
        if i < steps:
            jobs[key] = w.after(16, step, i + 1)
        else:
            jobs.pop(key, None)
    step()


def rounded(x0, y0, x1, y1, r):
    """Points of a rounded rectangle for a smooth canvas polygon (doubled points keep the sides straight)."""
    r = min(r * 1.7, (x1 - x0) / 2, (y1 - y0) / 2)  # (the curve only reaches about half way into the corner)
    return [v for x, y in ((x0 + r, y0), (x1 - r, y0), (x1, y0), (x1, y0 + r), (x1, y1 - r), (x1, y1), (x1 - r, y1),
                           (x0 + r, y1), (x0, y1), (x0, y1 - r), (x0, y0 + r), (x0, y0))
            for _ in range(1 if (x, y) in ((x1, y0), (x1, y1), (x0, y1), (x0, y0)) else 2) for v in (x, y)]


class Pill(tk.Canvas):
    """A rounded button: optional icon + text, a smooth hover fade, and a gold ring when selected."""

    def __init__(self, parent, text, command=None, icon=None, bg=BG, fill=CARD2, hover=CARD_HI, fg=TEXT,
                 font=("Segoe UI", 9, "bold"), padx=10, pady=6, radius=10, ring=GOLD):
        self.f = tkfont.Font(parent, font=font)
        self.icon, self.padx, self.pady, self.radius, self.ring = icon, S(padx), S(pady), S(radius), ring
        self.fill, self.hover, self.fg, self.command, self.selected, self.enabled = fill, hover, fg, command, False, True
        super().__init__(parent, bg=bg, highlightthickness=0, cursor="hand2")
        self.shape = self.create_polygon(0, 0, 0, 0, smooth=True, fill=fill, outline=fill, width=S(2))
        self.img = self.create_image(0, 0, anchor="w", image=icon) if icon else None
        self.txt = self.create_text(0, 0, anchor="w", text=text, fill=fg, font=self.f)
        self.layout()
        self.bind("<Enter>", lambda e: self.enabled and fade(self, "fill", "fill", self.hover, item=self.shape))
        self.bind("<Leave>", lambda e: fade(self, "fill", "fill", self.fill, item=self.shape))
        self.bind("<ButtonRelease-1>", lambda e: self.enabled and self.command and self.command())

    def layout(self):
        iw = self.icon.width() + S(7) if self.icon else 0
        ih = self.icon.height() if self.icon else 0
        w = self.padx * 2 + iw + self.f.measure(self.itemcget(self.txt, "text"))
        h = self.pady * 2 + max(ih, self.f.metrics("linespace"))
        self.config(width=w, height=h)
        self.coords(self.shape, *rounded(1, 1, w - 2, h - 2, self.radius))
        if self.img:
            self.coords(self.img, self.padx, h // 2)
        self.coords(self.txt, self.padx + iw, h // 2)

    def set(self, text=None, fill=None, hover=None, fg=None, enabled=None):
        if text is not None:
            self.itemconfigure(self.txt, text=text)
            self.layout()
        if fill:
            self.fill = fill
            fade(self, "fill", "fill", fill, item=self.shape)
            if not self.selected:
                self.itemconfigure(self.shape, outline=fill)
        if hover:
            self.hover = hover
        if fg:
            self.itemconfigure(self.txt, fill=fg)
        if enabled is not None:
            self.enabled = enabled
            self.config(cursor="hand2" if enabled else "arrow")

    def select(self, on):
        self.selected = on
        fade(self, "ring", "outline", self.ring if on else self.fill, ms=220, item=self.shape)


class Segmented(tk.Frame):
    """A row of pills, one chosen: [(value, text)]. Tells `command` when a click changes `var`."""

    def __init__(self, parent, var, options, command=None, bg=BG, fill=BG, size=9, padx=12):
        super().__init__(parent, bg=bg)
        self.var, self.pills = var, {}
        for v, text in options:
            p = self.pills[v] = Pill(self, text, lambda v=v: (var.set(v), command and command()), bg=bg, fill=fill,
                                     hover=CARD_HI, fg=MUTED, font=("Segoe UI", size, "bold"), padx=padx, pady=6, radius=9)
            p.off = fill
            p.pack(side="left", padx=S(0, 3))
        trace = var.trace_add("write", lambda *_: self.show())
        self.bind("<Destroy>", lambda e: e.widget is self and var.trace_remove("write", trace))
        self.show()

    def show(self):
        for v, p in self.pills.items():
            on = v == self.var.get()
            p.ring = CARD_HI
            p.set(fill=CARD_HI if on else p.off, fg=TEXT if on else MUTED)
            p.select(on)


class ModeTile(tk.Canvas):
    """A mode to pick: icon, name and what it does, on a rounded tile as wide as it's given. Gold when chosen."""

    def __init__(self, parent, title, text, icon, command):
        super().__init__(parent, bg=BG, highlightthickness=0, cursor="hand2", height=S(76), width=S(120))
        self.on, self.command = False, command
        self.shape = self.create_polygon(0, 0, 0, 0, smooth=True, fill=CARD, outline=LINE, width=max(1, S(1)))
        self.ic = self.create_image(S(14), S(38), anchor="w", image=icon) if icon else None
        x = S(14) + (icon.width() + S(11) if icon else 0)
        self.t1 = self.create_text(x, S(13), anchor="nw", text=title, fill=TEXT, font=("Segoe UI", 11, "bold"))
        self.t2 = self.create_text(x, S(35), anchor="nw", text=text, fill=MUTED, font=("Segoe UI", 8))
        self.bind("<Configure>", self._fit)
        self.bind("<Enter>", lambda e: self.on or fade(self, "fill", "fill", CARD2, item=self.shape))
        self.bind("<Leave>", lambda e: self.on or fade(self, "fill", "fill", CARD, item=self.shape))
        self.bind("<ButtonRelease-1>", lambda e: self.command())

    def _fit(self, e):
        self.coords(self.shape, *rounded(1, 1, e.width - 2, e.height - 2, S(12)))
        self.itemconfigure(self.t2, width=max(S(40), e.width - self.coords(self.t2)[0] - S(10)))

    def select(self, on):
        self.on = on
        fade(self, "fill", "fill", "#2a2415" if on else CARD, item=self.shape)
        fade(self, "ring", "outline", GOLD if on else LINE, item=self.shape)


class NavItem(tk.Canvas):
    """A page in the sidebar: icon + name on a rounded strip, lit when it's the page showing."""

    def __init__(self, parent, text, icon, command):
        super().__init__(parent, bg=SIDE, highlightthickness=0, cursor="hand2", height=S(38), width=S(100))
        self.on = False
        self.shape = self.create_polygon(0, 0, 0, 0, smooth=True, fill=SIDE)
        self.mark = self.create_line(S(2), S(13), S(2), S(26), width=S(3), capstyle="round", fill=SIDE)
        if icon:
            self.create_image(S(26), S(19), image=icon)
        self.txt = self.create_text(S(46), S(19), anchor="w", text=text, fill="#aab2c5", font=("Segoe UI", 10))
        self.bind("<Configure>", lambda e: self.coords(self.shape, *rounded(0, 0, e.width - 1, e.height - 1, S(9))))
        self.bind("<Enter>", lambda e: self.on or fade(self, "fill", "fill", "#141823", item=self.shape))
        self.bind("<Leave>", lambda e: self.on or fade(self, "fill", "fill", SIDE, item=self.shape))
        self.bind("<ButtonRelease-1>", lambda e: command())

    def select(self, on):
        self.on = on
        fade(self, "fill", "fill", NAV_ON if on else SIDE, item=self.shape)
        fade(self, "mark", "fill", GOLD if on else SIDE, item=self.mark)
        self.itemconfigure(self.txt, fill=TEXT if on else "#aab2c5", font=("Segoe UI", 10, "bold" if on else "normal"))
