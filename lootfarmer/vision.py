"""Seeing the game: template matching, OCR, digit reading, panels, troop bar, Groq."""
import base64
import glob
import json
import os
import re

import cv2
import numpy as np

from lootfarmer.config import HAVE_TESS, TEMPLATE_DIR, log_file, pytesseract, tpath


# ---------------------------------------------------------------------------
# Vision + OCR
# ---------------------------------------------------------------------------
SCALE = 0.5  # match at half resolution: ~4x faster, still precise to a couple of px
cv2.setNumThreads(min(4, os.cpu_count() or 4))  # one match is a small job: spread over all 20 threads of a laptop
# it takes 2.5x as long as on 4 (measured)


class Vision:
    def __init__(self, tdir=TEMPLATE_DIR):
        self.tdir = tdir
        self._t, self._alts = {}, {}
        self._frame = self._small = self._tiny = None

    def template(self, name):
        p = os.path.join(self.tdir, f"{name}.png")
        try:
            m = os.path.getmtime(p)
        except OSError:
            return None
        c = self._t.get(name)
        if c is None or c[0] != m:
            img = cv2.imread(p, cv2.IMREAD_COLOR)
            if img is None:
                return None
            half = cv2.resize(img, None, fx=SCALE, fy=SCALE, interpolation=cv2.INTER_AREA)
            c = (m, img.shape[:2], half, cv2.resize(half, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA))
            self._t[name] = c
        return c

    def score(self, frame, name):
        """(score, cx, cy) of the best match in full-res coords, or None if no template. '<name>_alt*' templates
        are other looks of the same button (Attack! with an event chest on it, Claim Reward for Return Home...)."""
        alts = [n[:-4] for n in self._alts.setdefault(name, sorted(
            os.path.basename(f) for f in glob.glob(os.path.join(self.tdir, name + "_alt*.png"))))]
        found = [r for r in [self._score(frame, name)] + [self._score(frame, n) for n in alts] if r]
        return max(found) if found else None

    def _score(self, frame, name):
        t = self.template(name)
        if t is None:
            return None
        if self._frame is not frame:
            small = cv2.resize(frame, None, fx=SCALE, fy=SCALE, interpolation=cv2.INTER_AREA)
            self._frame, self._small, self._tiny = frame, small, cv2.resize(small, None, fx=0.5, fy=0.5,
                                                                            interpolation=cv2.INTER_AREA)
        s, (h, w), tt, tiny = self._small, *t[1:]
        th, tw = tt.shape[:2]
        if th > s.shape[0] or tw > s.shape[1]:
            return None
        if min(tiny.shape[:2]) < 8:  # too small to find at quarter size: the whole screen at half size
            _, v, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(s, tt, cv2.TM_CCOEFF_NORMED))
        else:  # the 3 likeliest spots at quarter size, each then matched properly at half size
            res = cv2.matchTemplate(self._tiny, tiny, cv2.TM_CCOEFF_NORMED)
            v, x, y = -1.0, 0, 0
            for _ in range(3):
                _, _, _, (qx, qy) = cv2.minMaxLoc(res)
                x0, y0 = max(0, 2 * qx - 4), max(0, 2 * qy - 4)
                roi = s[y0:2 * qy + 5 + th, x0:2 * qx + 5 + tw]
                if roi.shape[0] >= th and roi.shape[1] >= tw:
                    _, c, _, (dx, dy) = cv2.minMaxLoc(cv2.matchTemplate(roi, tt, cv2.TM_CCOEFF_NORMED))
                    v, x, y = max((v, x, y), (c, x0 + dx, y0 + dy))
                res[max(0, qy - 5):qy + 6, max(0, qx - 5):qx + 6] = -1  # the next spot: somewhere else
        return v, int(x / SCALE + w / 2), int(y / SCALE + h / 2)

    def find(self, frame, name, conf):
        r = self.score(frame, name)
        return (r[1], r[2]) if r and r[0] >= conf else None

    def undimmed(self, frame, name, hit):
        """Template matching ignores brightness, so a button under a popup's dark overlay still 'matches'.
        Clean screens measure 0.97-1.0 of the template's brightness, overlaid ones 0.3-0.5."""
        t = self.template(name)
        h, w = t[1]
        x, y = hit[0] - w // 2, hit[1] - h // 2
        patch = frame[max(0, y):y + h, max(0, x):x + w]
        return patch.size > 0 and patch.mean() >= 0.8 * t[2].mean()


def crop(frame, bbox, pad=0):
    x0, y0, x1, y1 = bbox
    h, w = frame.shape[:2]
    x0, y0, x1, y1 = max(0, x0 - pad), max(0, y0 - pad), min(w, x1 + pad), min(h, y1 + pad)
    return frame[y0:y1, x0:x1] if x1 > x0 and y1 > y0 else None


def ocr_number(frame, bbox, pad=4, min_digits=1, thorough=True):
    """Digits-only OCR. One cheap Tesseract pass; if that fails, a 12-pass vote
    (thorough) or just one inverted pass (fast polling, e.g. damage %)."""
    c = crop(frame, bbox, pad)
    if not HAVE_TESS or c is None:
        return None
    gray = cv2.cvtColor(cv2.resize(c, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC), cv2.COLOR_BGR2GRAY)
    gray = cv2.bilateralFilter(gray, 5, 40, 40)
    otsu = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1]

    def read(img, psm):
        try:
            txt = pytesseract.image_to_string(
                img, config=f"--psm {psm} -c tessedit_char_whitelist=0123456789", timeout=5)
        except Exception:
            return None
        d = re.sub(r"\D", "", txt)
        return int(d) if len(d) >= min_digits else None

    v = read(otsu, 7)
    if v is not None or not thorough:
        return v if v is not None else read(cv2.bitwise_not(otsu), 7)
    variants = [otsu, cv2.bitwise_not(otsu),
                cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 5),
                cv2.dilate(otsu, np.ones((2, 2), np.uint8))]
    results = [r for img in variants for psm in (7, 8, 6) if (r := read(img, psm)) is not None]
    if not results:
        return None
    counts = {r: results.count(r) for r in results}
    best = max(counts.values())
    return max((r for r, n in counts.items() if n == best), key=lambda r: len(str(r)))


def screen_text(frame):
    """White text on the screen: [(text in lower case, x, y, (blue, green, red) behind it)] - each piece on its own
    ('cancel' and 'okay' side by side are two). Slow (~1 s): only for screens nothing else recognises."""
    if not HAVE_TESS:
        return []
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    ink = ((hsv[:, :, 2] > 215) & (hsv[:, :, 1] < 50)).astype(np.uint8) * 255
    n, lab, st, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    big = (st[:, 3] > 60) | (st[:, 2] > 90) | (st[:, 4] < 12)  # letters only: no clouds, windows, specks
    big[0] = True
    ink[big[lab]] = 0
    try:
        d = pytesseract.image_to_data(255 - ink, config="--psm 11", timeout=8, output_type=pytesseract.Output.DICT)
    except Exception:
        return []
    out = []
    for i, w in enumerate(d["text"]):
        w = re.sub(r"[^a-z0-9$\u00a3\u20ac']", "", w.lower())
        if not w or float(d["conf"][i]) < 20:
            continue
        x, y, ww, h = (d[k][i] for k in ("left", "top", "width", "height"))
        line = (d["block_num"][i], d["par_num"][i], d["line_num"][i])
        if out and out[-1][0] == line and x - out[-1][4] < 1.2 * max(h, 20):  # the same phrase goes on
            out[-1][1] += " " + w
            out[-1][4], out[-1][5] = x + ww, max(out[-1][5], y + h)
        else:
            out.append([line, w, x, y, x + ww, y + h])
    res = []
    for _, t, x0, y0, x1, y1 in out:
        edge = np.concatenate([frame[y0:y1, max(0, x0 - 16):max(1, x0 - 6)].reshape(-1, 3),
                               frame[y0:y1, x1 + 6:x1 + 16].reshape(-1, 3)])
        res.append((t, (x0 + x1) // 2, (y0 + y1) // 2, tuple(np.median(edge, axis=0)) if len(edge) else (0, 0, 0)))
    return res


def small_print(frame):
    """Everything written on the screen as one string, the dark text in windows too ('a few extra Gems')."""
    try:
        return pytesseract.image_to_string(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), config="--psm 11", timeout=8).lower()
    except Exception:
        return "$1"  # couldn't check: treat it as costing something


# Buttons that only ever close, continue or collect something - best first. Never here: Confirm, Yes, Upgrade, Buy,
# Attack, Train... An event the bot has never seen is worked through with these.
SAFE_BUTTONS = ("claim all", "claim reward", "claim", "collect all", "collect", "continue", "okay", "ok", "got it",
                "close", "later", "maybe later", "not now", "no thanks", "try again", "tap to continue",
                "tap to open", "tap here", "tap", "skip")
WAYS_OUT = ("close", "later", "maybe later", "not now", "no thanks")
MONEY = re.compile(r"[$\u00a3\u20ac]\s?\d|\b(gems?|buy|purchase|offers?|treasure|terms|privacy)\b")


def like(a, b):
    """Same words, allowing one OCR slip in the longer ones ('contlnue')."""
    return a == b or (len(b) >= 5 and len(a) == len(b) and sum(x != y for x, y in zip(a, b)) == 1)


def safe_button(texts):
    """The button that moves an unknown screen on: (text, (x, y)) or None. With a Cancel beside it, 'Okay' confirms
    something (quit, surrender, buy): then nothing is tapped - Back cancels. Where money or gems are mentioned only
    the ways out count."""
    said = " ".join(t for t, *_ in texts)
    if any(like(t, "cancel") for t, *_ in texts):
        return None
    for want in WAYS_OUT if MONEY.search(said) else SAFE_BUTTONS:
        for t, x, y, bg in texts:
            # a real button is coloured; only the 'Tap!' hints and Skip float over the scenery
            if like(t, want) and (want.startswith("tap") or want == "skip" or max(bg) - min(bg) > 60):
                return want, (int(x), int(y))
    return None


# The main buttons by their words, for when an update redraws them: (words, screen, where: x0, y0, x1, y1 as parts
# of the screen). Not the army screen's Attack!, Next or Surrender: a mix-up there could start a battle, so they need
# their real picture.
TEXT_STATES = (("return home", "return_home_button", "END", (0.0, 0.6, 1.0, 1.0)),
               ("find a match", "find_match_button", "MENU", (0.0, 0.3, 1.0, 1.0)),
               ("battle", "attack_button", "HOME", (0.0, 0.8, 0.15, 1.0)),
               ("attack", "attack_button", "HOME", (0.0, 0.8, 0.15, 1.0)))


def gem_gap(frame):
    """How far down the green gems are compared with the elixir, top right: about 2.1x at home (dark elixir sits in
    between), 1.6x on the Builder Base - in the old layout and the new one. None if they aren't both showing."""
    k = frame.shape[1] / 1920
    p = cv2.cvtColor(frame[:int(430 * k), int(1825 * k):int(1885 * k)], cv2.COLOR_BGR2HSV)
    h, bright = p[:, :, 0], (p[:, :, 1] > 110) & (p[:, :, 2] > 120)
    mid = lambda m: float(np.median(np.nonzero(m)[0])) if m.sum() > 500 * k * k else None
    elixir, gems = mid(bright & (h > 128) & (h < 168)), mid(bright & (h > 32) & (h < 55))
    return gems / elixir if elixir and gems else None


def text_state(texts, frame):
    """(button name, state, (x, y)) of a main screen told by its button's words, or None."""
    H, W = frame.shape[:2]
    for want, name, state, (x0, y0, x1, y1) in TEXT_STATES:
        for t, x, y, _ in texts:
            if not like(t, want) or not (x0 * W <= x <= x1 * W and y0 * H <= y <= y1 * H):
                continue
            if state == "HOME":
                gap = gem_gap(frame)
                if gap is None:
                    return None
                if gap < 1.85:
                    name, state = "bb_attack_button", "BBHOME"
            return name, state, (int(x), int(y))
    return None


_groq = {}
GROQ_W = 960  # screenshots go to Groq at 960px wide: fast upload, still readable

GROQ_SCREENS = {"home": "HOME", "attack_menu": "MENU", "army": "ARMY", "scouting": "SCOUT",
                "battle": "BATTLE", "battle_end": "END"}  # dialogs are never auto-confirmed
# Never let the AI tap anything that could spend gems/money.
GROQ_BLOCKED = ("gem", "buy", "purchase", "shop", "offer", "boost", "upgrade", "train", "pass", "spend",
                "$", "\u00a3", "\u20ac", "pay", "store")

RESCUE_PROMPT = """This is a WxH screenshot of Clash of Clans running in an emulator, sent by a bot that \
farms loot. The bot doesn't recognise this screen. Reply with ONLY this JSON:
{"screen": "home|attack_menu|army|scouting|battle|surrender_dialog|battle_end|loading|popup|other",
 "button": [x, y] or null, "action": "tap|back|wait|relaunch", "target": "text on what to tap", "reason": "few words"}
"button" is in this image's pixels. For these screens give the centre of the key button: home = orange \
"Attack!" (bottom-left); attack_menu = "Find a Match"; army = green "Attack!"; scouting = "Next"; \
battle = "Surrender" or "End Battle"; surrender_dialog = "Okay"; battle_end = "Return Home".
Loading / connecting / clouds: action "wait". Any popup, news, reward, event, offer or dialog: action "tap" \
on its close "X", "Okay", "Close", "Later", "Continue", "Reload" or "Try Again". Exit-game dialog: tap "Cancel".
NEVER tap anything that spends gems or money or says Buy, Purchase, Shop, Boost, Upgrade or Train.
Black, frozen, Android home screen, crash dialog or not Clash of Clans: action "relaunch"."""
LOOT_PROMPT = """Clash of Clans scouting screen. Read the "Available Loot" numbers at the top-left: first row \
is gold (yellow coin), second row is elixir (pink drop). Reply with ONLY JSON \
{"gold": integer or null, "elixir": integer or null} - digits only, no separators."""
STORAGE_PROMPT = """Clash of Clans home village. Read the player's own storage totals at the top-right: \
gold (yellow coin) and elixir (pink drop). Reply with ONLY JSON {"gold": integer or null, "elixir": integer or null}."""
def groq_ask(cfg, frame, prompt, max_tokens=250):
    """Send a downscaled screenshot + prompt to a Groq vision model; returns the JSON dict or None."""
    key, model = cfg.get("groq_api_key"), cfg.get("groq_model")
    if not key or not model:
        return None
    try:
        from groq import Groq
    except ImportError:
        return None
    h = int(frame.shape[0] * GROQ_W / frame.shape[1])
    img = cv2.resize(frame, (GROQ_W, h), interpolation=cv2.INTER_AREA)
    try:
        client = _groq.get(key) or _groq.setdefault(key, Groq(api_key=key, timeout=15, max_retries=1))
        b64 = base64.b64encode(cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])[1].tobytes()).decode()
        r = client.chat.completions.create(
            model=model, temperature=0, max_completion_tokens=max_tokens, response_format={"type": "json_object"},
            messages=[{"role": "user", "content": [
                {"type": "text", "text": prompt.replace("WxH", f"{GROQ_W}x{h}")},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}}]}])
        out = json.loads(r.choices[0].message.content)
        return out if isinstance(out, dict) else None
    except Exception as e:
        log_file.warning(f"Groq request failed: {e}")
        _groq["last_error"] = str(e)
        return None


def as_int(v):
    try:
        return int(str(v).replace(",", "").replace(" ", "")) if v is not None else None
    except ValueError:
        return None


_DIGITS = {}


def digit_glyphs():
    """templates/digits.png: the game's own 0-9, 20x28 each, averaged from real screenshots."""
    if "t" not in _DIGITS:
        strip = cv2.imread(tpath("digits"), cv2.IMREAD_GRAYSCALE)
        _DIGITS["t"] = None if strip is None else [strip[:, i * 20:(i + 1) * 20].astype(np.float32) / 255
                                                    for i in range(10)]
    return _DIGITS["t"]


def read_digit_blobs(mask, suffix_ok=False):
    """Keep only digit-shaped blobs sitting in one row (drops icons, bar shine, stray highlights), then
    recognise each blob against the game's own digit shapes. No Tesseract: exact on every storage bar,
    list price and Confirm button tested (25/25, cross-validated), and ~100x faster."""
    n, lab, st, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8), 8)
    H, W = mask.shape
    comps = [i for i in range(1, n) if st[i, 3] >= H * 0.15 and st[i, 2] <= st[i, 3] * 1.3  # digit-shaped
             and st[i, 0] > 0 and st[i, 1] > 0 and st[i, 0] + st[i, 2] < W and st[i, 1] + st[i, 3] < H]
    glyphs = digit_glyphs()
    if not comps or glyphs is None:
        return None
    h = np.median([st[i, 3] for i in comps])
    comps = [i for i in comps if 0.6 * h <= st[i, 3] <= 1.4 * h]
    if not comps:
        return None
    cy = np.median([st[i, 1] + st[i, 3] / 2 for i in comps])  # one text line: drop shapes above/below it
    comps = sorted((i for i in comps if abs(st[i, 1] + st[i, 3] / 2 - cy) <= 0.5 * h), key=lambda i: st[i, 0])
    if not comps:  # nothing on one line (e.g. the loot numbers not drawn yet)
        return None
    runs, cur = [], [comps[0]]
    for a, b in zip(comps, comps[1:]):  # split where the gap is wider than a digit (e.g. before the icon)
        if st[b, 0] - (st[a, 0] + st[a, 2]) <= h:
            cur.append(b)
        else:
            runs.append(cur)
            cur = [b]
    runs.append(cur)
    out = ""
    for i in max(runs, key=len):
        x, y, w, hh = st[i, :4]
        g = cv2.resize((lab[y:y + hh, x:x + w] == i).astype(np.float32), (20, 28), interpolation=cv2.INTER_AREA)
        dist = [float(np.abs(g - glyphs[k]).mean()) for k in range(10)]
        if min(dist) > 0.15:  # not a digit (e.g. the 'd'/'H' of a timer): real digits match within ~0.06
            if suffix_ok and out:
                break  # a trailing '%' after the number
            return None
        out += str(dist.index(min(dist)))
    return int(out)


def damage_percent(frame, bbox):
    """'Overall Damage' number: white digits followed by '%'."""
    c = crop(frame, bbox, 0)
    if c is None:
        return None
    hsv = cv2.cvtColor(c, cv2.COLOR_BGR2HSV)
    v = read_digit_blobs((hsv[:, :, 2] > hsv[:, :, 2].max() * 0.8) & (hsv[:, :, 1] < 70), suffix_ok=True)
    return v if v is not None and v <= 100 else None


def button_price(frame, bbox):
    """The price on a green Confirm button: yellow when a discount applies (the old price is then printed under it,
    struck out, in white - that one must never be taken for the price), else white."""
    c = crop(frame, bbox, 0)
    if c is None:
        return None
    hsv = cv2.cvtColor(c, cv2.COLOR_BGR2HSV)
    yellow = read_digit_blobs((hsv[:, :, 0] >= 18) & (hsv[:, :, 0] <= 35) & (hsv[:, :, 1] > 120) & (hsv[:, :, 2] > 200))
    return yellow or white_number(frame, bbox)


def white_number(frame, bbox):
    """The game's white counter digits (storage bars). Near-white is relative to the brightest pixel, so
    dimmed screens work too. 10/10 on real screenshots."""
    c = crop(frame, bbox, 0)
    if c is None:
        return None
    hsv = cv2.cvtColor(c, cv2.COLOR_BGR2HSV)
    v = read_digit_blobs((hsv[:, :, 2] > hsv[:, :, 2].max() * 0.8) & (hsv[:, :, 1] < 70))
    if v is None:  # a bar's pale fill behind the digits (a fuller storage) merges with them: only near-pure white
        v = read_digit_blobs((hsv[:, :, 2] > 235) & (hsv[:, :, 1] < 35))
    return v


_PANEL = None


def panel_box(frame):
    """The upgrade panel (Build button: builders / lab / pets tabs) on the right: (x0, x1, y0, y1) of its list
    area, or None. Told by its red X at the top-right - and only when nothing covers it (an upgrade window on
    top dims it to half brightness)."""
    global _PANEL
    _PANEL = _PANEL or Vision()
    hit = _PANEL.find(frame, "panel_close", 0.85)
    k = frame.shape[1] / 1920
    if not hit or hit[0] < 1840 * k or hit[1] > 70 * k or not _PANEL.undimmed(frame, "panel_close", hit):
        return None
    return int(1412 * k), int(1912 * k), int(60 * k), int(945 * k)


# Top bar counters sit in fixed places (1920x1080 layout) whatever icon/skin shows (builder, goblin, ...).
# (redesign: both counters sit above the Build button, which opens one panel with a tab per kind)
TOP_BAR = {"lab": ((1794, 960), (1793, 812, 1877, 856), (1805, 762, 1865, 814)),
           "builder": ((1794, 960), (1700, 812, 1782, 856), (1712, 762, 1772, 814)),  # tap point, counter, icon
           "bb_lab": ((1794, 960), (1793, 812, 1877, 856), (1805, 762, 1865, 814)),
           "bb_builder": ((1794, 960), (1700, 812, 1782, 856), (1712, 762, 1772, 814))}
KIND_NAMES = {"builder": "Builder", "lab": "Lab", "pets": "Pet House", "bb_builder": "Builder Base builder",
              "bb_lab": "Star Lab"}
BB_STARS = (85, 806, 225, 848)  # the 'x/y' daily star counter above the Builder Base Battle button


# The panel's tabs (1920x1080): home has builders / lab / blacksmith / pets, the Builder Base builders / Star Lab
LIST_TABS = {"builder": (1466, 1010), "lab": (1596, 1010), "pets": (1846, 1010),
             "bb_builder": (1532, 1010), "bb_lab": (1790, 1010)}


def top_bar(frame, kind):
    """(the list, counter box) of the lab or builder counter, scaled to this screen. The list is ('list', kind):
    Bot.tap() opens the panel on that kind's tab, or closes the panel if it's open."""
    k = frame.shape[1] / 1920
    box = TOP_BAR[kind][1] if kind in TOP_BAR else (0, 0, 1, 1)
    return ("list", kind), tuple(int(v * k) for v in box)


def face_in(frame, box, name, conf=0.75):
    """A small face template (goblin) inside a box of the screen."""
    x0, y0, x1, y1 = box
    c = crop(frame, (x0 - 15, y0 - 15, x1 + 15, y1 + 15), 0)
    t = _GOBLIN.template(name)
    if c is None or t is None or c.shape[0] < t[2].shape[0] * 2 or c.shape[1] < t[2].shape[1] * 2:
        return False
    return float(cv2.matchTemplate(cv2.resize(c, None, fx=SCALE, fy=SCALE, interpolation=cv2.INTER_AREA), t[2],
                                   cv2.TM_CCOEFF_NORMED).max()) >= conf


_GOBLIN = Vision()


def goblin_icon(frame, kind):
    """The game shows the green goblin face on a counter only when the normal builders / researcher are all
    busy and just the goblin (costs gems) is free. The counters sit on see-through backing (grass shows
    through), so it's matched by its face, not by colour."""
    if kind not in TOP_BAR:
        return False
    k = frame.shape[1] / 1920
    return face_in(frame, tuple(int(v * k) for v in TOP_BAR[kind][2]), "goblin_face")


def read_counter(frame, box):
    """'3/5' -> (3, 5). Anything that isn't a digit (the icon, the '/') splits the groups."""
    glyphs = digit_glyphs()
    c = crop(frame, box, 0)
    if c is None or glyphs is None:
        return None
    hsv = cv2.cvtColor(c, cv2.COLOR_BGR2HSV)
    m = ((hsv[:, :, 2] > hsv[:, :, 2].max() * 0.8) & (hsv[:, :, 1] < 70)).astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(m, 8)
    groups, cur = [], ""
    for i in sorted((i for i in range(1, n) if st[i, 3] >= m.shape[0] * 0.3), key=lambda i: st[i, 0]):
        x, y, w, h = st[i, :4]
        g = cv2.resize((lab[y:y + h, x:x + w] == i).astype(np.float32), (20, 28), interpolation=cv2.INTER_AREA)
        dist = [float(np.abs(g - glyphs[k]).mean()) for k in range(10)]
        if min(dist) <= 0.15:
            cur += str(dist.index(min(dist)))
        elif cur:
            groups.append(cur)
            cur = ""
    if cur:
        groups.append(cur)
    return (int(groups[0]), int(groups[1])) if len(groups) == 2 else None


def troop_bar(frame):
    """Cards on the battle bar, left to right: [(x, y, kind, count)]. Each card is found by its dark
    outline (two tall vertical edges one card-width apart). kind: 'troop' (blue card with a count),
    'spell' (purple card with a count), 'hero' (purple card, no count), 'single' (Clan Castle / siege machine:
    light blue, no count), 'used' (greyed x0),
    'empty' (dashed slot)."""
    glyphs = digit_glyphs()
    if glyphs is None:
        return []  # templates/digits.png missing
    H, W = frame.shape[:2]
    ya, yb = int(H * 0.833), int(H * 0.972)
    g = cv2.cvtColor(frame[ya:yb], cv2.COLOR_BGR2GRAY).astype(np.float32)
    col = (np.abs(cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3)) > 60).mean(axis=0)
    peaks = []
    for x in range(1, W - 1):
        if col[x] > 0.55 and col[x] >= col[x - 1] and col[x] >= col[x + 1] and (not peaks or x - peaks[-1] >= 8):
            peaks.append(x)
    cw = int(W * 0.0685)  # card width, ~131px at 1920
    cards, end = [], -1
    bar_hsv = cv2.cvtColor(frame[ya:yb], cv2.COLOR_BGR2HSV)
    # a card's outline runs the bar's full height; busy card art (Lightning's bolts, icons) makes shorter edges
    # inside a card - starting a card there shifted every card after it (Lightning read as 'empty', the next lost)
    strong = []
    for x in range(1, W - 1):
        if col[x] > 0.9 and col[x] >= col[x - 1] and col[x] >= col[x + 1] and (not strong or x - strong[-1] >= 8):
            strong.append(x)
    for a in (strong if len(strong) >= 4 else peaks):
        if a <= end + 8:  # (the last card's own right edge, a pixel or two on; the gap to the next card is ~13)
            continue
        inside = bar_hsv[:, a + 5:a + 12]
        if inside[:, :, 1].mean() > 100 and inside[:, :, 2].mean() < 95:  # (the gap between cards ~84; a dark card's own edge ~107)
            continue  # dark blue bar background, not a card (e.g. a selected card's thick border)
        b = min((p for p in peaks if cw - 6 <= p - a <= cw + 16), key=lambda p: abs(p - a - int(W * 0.069)),
                default=None)  # the edge nearest one card-width on (+16: a selected card's white border)
        if b:
            cards.append((a, b))
            end = b
    top = int(H * 0.826)

    def number(y0, y1, x0, x1, min_h):
        """White digits in this box (e.g. the 'x16' count, or the level badge), or None."""
        cc = cv2.cvtColor(frame[y0:y1, x0:x1], cv2.COLOR_BGR2HSV)
        cm = ((cc[:, :, 2] > 200) & (cc[:, :, 1] < 60)).astype(np.uint8)
        n, lab, st, _ = cv2.connectedComponentsWithStats(cm, 8)
        digits = ""
        for i in sorted((i for i in range(1, n) if st[i, 3] >= min_h), key=lambda i: st[i, 0]):
            x, y, w, h = st[i, :4]
            gl = cv2.resize((lab[y:y + h, x:x + w] == i).astype(np.float32), (20, 28), interpolation=cv2.INTER_AREA)
            dist = [float(np.abs(gl - glyphs[k]).mean()) for k in range(10)]
            if min(dist) <= 0.15:
                digits += str(dist.index(min(dist)))
            elif digits:
                break
        return int(digits) if digits else None

    def level_badge(a, b):
        """Every real card has a dark level badge bottom-left with white digits (a smaller font than the
        count, so just look for a digit-sized white blob on dark). A dashed empty slot showing the base doesn't."""
        x0, y0 = a + 2, int(H * 0.91)
        cc = cv2.cvtColor(frame[y0:int(H * 0.985), x0:a + (b - a) // 2], cv2.COLOR_BGR2HSV)
        white = ((cc[:, :, 2] > 200) & (cc[:, :, 1] < 60)).astype(np.uint8)
        n, _, st, _ = cv2.connectedComponentsWithStats(white, 8)
        for i in range(1, n):
            x, y, w, h = st[i, :4]
            if 0.013 * H <= h <= 0.02 * H and 3 <= w <= 0.016 * W:
                around = cc[max(0, y - 4):y + h + 4, max(0, x - 4):x + w + 4]
                dark = around[:, :, 2][around[:, :, 2] <= 200]
                if dark.size and float(dark.mean()) < 110:
                    return True
        return False

    out = []
    for a, b in cards:
        hsv = cv2.cvtColor(frame[ya:yb, a + 4:b - 4], cv2.COLOR_BGR2HSV)
        hue, sat, val = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
        colored = (sat > 90) & (val > 90) & ~((hue >= 30) & (hue <= 85))  # any card colour, not grass
        grey = (sat < 40) & (val > 60)
        cnt = number(top, top + 50, a + (b - a) // 3, b - 4, 18)  # 'x16' at the top-right, after the 'x'
        if cnt is None:  # a selected card sits ~15px higher
            cnt = number(top - int(H * 0.017), top + 35, a + (b - a) // 3, b - 4, 18)
        if cnt is None:  # busy card art (Lightning's bolts) can put an 'edge' inside the card, cutting the count
            cnt = number(top, top + 50, a + (b - a) // 3, min(W, b + int(W * 0.007)), 18)  # off: a spell without a
            # count would pass for a hero (tapped once as an 'ability' instead of cast)
        if grey.mean() > 0.4:
            kind = "used"
        elif cnt is None and (colored.mean() < 0.2 or not level_badge(a, b)):  # a count = a real card (event
            # troops have a grey card + an orange level badge)
            kind = "empty"
        elif cnt is None:  # no count: a hero (purple card) or the Clan Castle / siege machine (light blue card)
            edge = cv2.cvtColor(frame[int(H * 0.85):int(H * 0.95), a + 5:a + 14], cv2.COLOR_BGR2HSV)
            e = edge[:, :, 0][(edge[:, :, 1] > 90) & (edge[:, :, 2] > 90)]
            kind = "hero" if len(e) and 112 <= np.median(e) <= 160 else "single"  # CC ~94, heroes ~122-146
        else:
            hh = cv2.cvtColor(frame[top:top + 45, a + 6:a + (b - a) // 3], cv2.COLOR_BGR2HSV)
            hdr = hh[:, :, 0][(hh[:, :, 1] > 90) & (hh[:, :, 2] > 90)]
            hue = np.median(hdr) if len(hdr) else 0  # blue troop ~104, purple spell ~126, red SUPER troop ~179
            kind = "spell" if 115 <= hue <= 150 and cnt <= 15 else "troop"  # (no spell card holds more: a selected
            # troop card's glow can look purple)
        out.append(((a + b) // 2, (ya + yb) // 2, kind, cnt))
    return out
