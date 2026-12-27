"""Pop-up windows: drop line picker and the capture window."""
import time
import tkinter as tk
from tkinter import messagebox, ttk

import cv2
from PIL import Image, ImageTk

from lootfarmer.config import save_config
from lootfarmer.device import PAN_DIRS, pan_view, touch_release, zoom_out
from lootfarmer.gamedata import LINE_KEYS, fixed_path
from lootfarmer.ui.theme import BG, BLUE, GOLD, GREEN, S


class DropLinePicker(tk.Toplevel):
    """Draw a drop line on a live screenshot: every click adds the next point - as many as you like, so the line
    can follow the base's edge round a corner. Drag a point to move it, right-click one to delete it. Refresh grabs
    a new screenshot (e.g. once you're on the scouting screen)."""

    def __init__(self, app, frame, line="deploy_line", what="Troop"):
        super().__init__(app)
        self.app, self.line, self.what = app, line, what
        self.title(f"{what} drop line")
        self.configure(bg=BG)
        self.pts, self.grab = fixed_path(app.cfg["fixed_points"], line), None
        if len(self.pts) == 2 and self.pts[0] == self.pts[1]:
            self.pts = self.pts[:1]  # one spot
        bar = ttk.Frame(self, padding=S(12, 10))
        bar.pack(fill="x")
        ttk.Label(bar, text="On the scouting screen: 'Zoom out + pan', then click along the grass outside the base.",
                  style="Muted.TLabel").pack(side="left")
        ttk.Button(bar, text="Save", style="Accent.TButton", command=self.save).pack(side="right")
        ttk.Button(bar, text="Refresh screenshot", command=self.refresh).pack(side="right", padx=S(8))
        ttk.Button(bar, text="Zoom out + pan + refresh", command=self.pan).pack(side="right")
        ttk.Button(bar, text="Clear", command=self.clear).pack(side="right", padx=S(8))
        ttk.Button(bar, text="Undo point", command=self.undo).pack(side="right")
        self.info = ttk.Label(self, style="Muted.TLabel", padding=S(12, 0, 12, 6))
        self.info.pack(anchor="w")
        self.cv = tk.Canvas(self, highlightthickness=0, bg=BG, cursor="crosshair")
        self.cv.pack(padx=S(12), pady=S(0, 12))
        self.cv.bind("<ButtonPress-1>", self.press)
        self.cv.bind("<B1-Motion>", self.move)
        self.cv.bind("<ButtonRelease-1>", lambda e: setattr(self, "grab", None))
        self.cv.bind("<Button-3>", self.remove)
        self.bind("<Escape>", lambda e: self.destroy())
        self.bind("<Control-z>", lambda e: self.undo())
        self.show(frame)
        self.transient(app)
        self.focus_set()

    def show(self, frame):
        h, w = frame.shape[:2]
        self.scale = min(S(1200) / w, S(680) / h, 1.0)
        img = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)).resize(
            (int(w * self.scale), int(h * self.scale)), Image.LANCZOS)
        self.photo = ImageTk.PhotoImage(img)
        self.cv.config(width=img.width, height=img.height)
        self.draw()

    def draw(self):
        self.cv.delete("all")
        self.cv.create_image(0, 0, anchor="nw", image=self.photo)
        k = self.scale
        fp = self.app.cfg["fixed_points"]
        for other in ("deploy_line", "deploy_line_2"):  # the other troop line, for reference (same view)
            op = fixed_path(fp, other) if other != self.line else []
            if len(op) > 1:
                self.cv.create_line(*[v * k for q in op for v in q], fill="white", width=S(3), dash=(6, 4))
        if len(self.pts) > 1:
            for w, col in ((S(8), "black"), (S(4), "#ffd21f")):  # dark outline so it shows on grass
                self.cv.create_line(*[v * k for q in self.pts for v in q], fill=col, width=w, capstyle="round",
                                    joinstyle="round")
        r = S(10)
        for i, q in enumerate(self.pts):
            x, y = q[0] * k, q[1] * k
            col = GREEN if i == 0 else BLUE if i == len(self.pts) - 1 else GOLD
            self.cv.create_oval(x - r, y - r, x + r, y + r, outline="white", width=S(2), fill=col)
            label = "START" if i == 0 else "END" if i == len(self.pts) - 1 else str(i + 1)
            for dx, dy, c in ((2, 2, "black"), (0, 0, "white")):
                self.cv.create_text(x + r + 5 + dx, y - r - 5 + dy, text=label, fill=c, anchor="w",
                                    font=("Segoe UI", 11, "bold"))
        n = len(self.pts)
        self.info.config(text=("No points yet - click where the line starts." if not n else
                               "1 point: every troop goes on that one spot - click on to make a line." if n == 1 else
                               f"{n} points - troops are spread evenly along the whole line.")
                         + "   Each click adds the next point · drag a point to move it · right-click removes it.")

    def near(self, e):
        """Index of the point under the mouse, or None."""
        r = S(14)
        hits = [(abs(q[0] * self.scale - e.x) + abs(q[1] * self.scale - e.y), i) for i, q in enumerate(self.pts)]
        d, i = min(hits, default=(r * 9, None))
        return i if d <= r * 1.5 else None

    def press(self, e):
        i = self.near(e)
        if i is None:  # empty ground: the next point of the line
            self.pts.append([int(e.x / self.scale), int(e.y / self.scale)])
            i = len(self.pts) - 1
        self.grab = i
        self.draw()

    def move(self, e):
        if self.grab is not None:
            self.pts[self.grab] = [int(e.x / self.scale), int(e.y / self.scale)]
            self.draw()

    def remove(self, e):
        i = self.near(e)
        if i is not None:
            self.pts.pop(i)
            self.draw()

    def undo(self):
        if self.pts:
            self.pts.pop()
            self.draw()

    def clear(self):
        self.pts = []
        self.draw()

    def refresh(self):
        self.app.with_screenshot(lambda f: self.winfo_exists() and self.show(f))

    def pan(self):
        """Pan exactly like the bot does before deploying, so the points are picked on the same view."""
        where = self.app.cfg.get("deploy_pan", "off")
        if where not in PAN_DIRS:
            return messagebox.showinfo("Pan", "Set 'Pan view before deploying' in Settings > Battle first.", parent=self)
        self.app.bg(lambda: (zoom_out(self.app.adb), touch_release(self.app.adb), pan_view(self.app.adb, where), time.sleep(0.6),
                             self.app.ui(self.refresh)))

    def save(self):
        fp = self.app.cfg["fixed_points"]
        start, end = LINE_KEYS[self.line]
        if not self.pts and self.line == "deploy_line":
            return messagebox.showinfo("Drop line", "Click at least one point.", parent=self)
        for key in (self.line, start, end):
            fp.pop(key, None)
        if self.pts:
            fp[self.line] = self.pts
            fp[start] = self.pts[0]  # (the Setup points list + older versions)
            if len(self.pts) > 1:
                fp[end] = self.pts[-1]
            self.app.cfg["line_view"] = 2  # picked on the zoomed-out view the bot deploys on (v17+)
        save_config(self.app.cfg)
        self.app.log(f"{self.what} line saved: {len(self.pts)} point{'s' if len(self.pts) != 1 else ''}." if self.pts
                     else f"{self.what} line removed" + (" - every troop goes on the first line." if
                                                         self.line == "deploy_line_2" else "."), "ok")
        self.app.refresh_setup()
        self.destroy()


class CaptureWindow(tk.Toplevel):
    """Shows a screenshot; drag a box. Calls on_done(crop, center, bbox) in full-res coords."""

    def __init__(self, parent, frame, prompt, on_done):
        super().__init__(parent)
        self.title("Capture")
        self.configure(bg=BG)
        self.frame, self.on_done = frame, on_done
        h, w = frame.shape[:2]
        self.scale = min(S(1200) / w, S(680) / h, 1.0)
        ttk.Label(self, text=prompt + "   (Esc to cancel)", padding=S(12, 10)).pack(anchor="w")
        img = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)).resize(
            (int(w * self.scale), int(h * self.scale)), Image.LANCZOS)
        self.photo = ImageTk.PhotoImage(img)
        self.cv = tk.Canvas(self, width=img.width, height=img.height, cursor="crosshair",
                            highlightthickness=0, bg=BG)
        self.cv.pack(padx=S(12), pady=S(0, 12))
        self.cv.create_image(0, 0, anchor="nw", image=self.photo)
        self.start, self.rect = None, None
        self.cv.bind("<ButtonPress-1>", self._press)
        self.cv.bind("<B1-Motion>", self._drag)
        self.cv.bind("<ButtonRelease-1>", self._release)
        self.bind("<Escape>", lambda e: self.destroy())
        self.transient(parent)
        self.grab_set()
        self.focus_set()

    def _press(self, e):
        self.start = (e.x, e.y)
        if self.rect:
            self.cv.delete(self.rect)
        self.rect = self.cv.create_rectangle(e.x, e.y, e.x, e.y, outline=GREEN, width=2)

    def _drag(self, e):
        if self.start:
            self.cv.coords(self.rect, *self.start, e.x, e.y)

    def _release(self, e):
        if not self.start:
            return
        (x0, x1), (y0, y1) = sorted((self.start[0], e.x)), sorted((self.start[1], e.y))
        self.destroy()
        if x1 - x0 < 4 or y1 - y0 < 4:
            return
        b = [int(v / self.scale) for v in (x0, y0, x1, y1)]
        self.on_done(self.frame[b[1]:b[3], b[0]:b[2]].copy(), ((b[0] + b[2]) // 2, (b[1] + b[3]) // 2), b)
