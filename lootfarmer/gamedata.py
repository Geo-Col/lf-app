"""Game knowledge: upgrade categories, wiki data, data export, attack log, drop lines."""
import difflib
import json
import os
import re
import struct
import subprocess

import cv2
import numpy as np

from lootfarmer.config import ATTACK_LOG, BASE_DIR, HAVE_TESS, NO_WINDOW, pytesseract
from lootfarmer.vision import LIST_TABS, face_in, panel_box, read_counter, read_digit_blobs


# Built-in categories (lower-case, matched fuzzily). Anything not here is 'other'.
UPGRADE_CATEGORIES = {
    "heroes": ["barbarian king", "archer queen", "grand warden", "royal champion", "minion prince", "dragon duke", "hero hall",
               "battle machine", "battle copter"],
    "guardians": ["longshot", "smasher", "logger"],
    "army": ["laboratory", "army camp", "barracks", "dark barracks", "spell factory", "dark spell factory",
             "clan castle", "workshop", "pet house", "blacksmith", "builder barracks", "star laboratory",
             "reinforcement camp", "healing hut", "clock tower", "ottos outpost"],
    "defences": ["cannon", "archer tower", "mortar", "air defense", "wizard tower", "air sweeper", "hidden tesla",
                 "bomb tower", "x bow", "inferno tower", "eagle artillery", "scattershot", "builders hut",
                 "spell tower", "monolith", "multi archer tower", "ricochet cannon", "firespitter",
                 "multi gear tower", "double cannon", "firecrackers", "crusher", "guard post", "multi mortar",
                 "roaster", "giant cannon", "mega tesla", "lava launcher", "air bombs"],
    "traps": ["bomb", "spring trap", "giant bomb", "giga bomb", "air bomb", "seeking air mine", "skeleton trap", "tornado trap",
              "push trap", "mine", "mega mine"],
    "resources": ["gold mine", "elixir collector", "dark elixir drill", "gold storage", "elixir storage",
                  "dark elixir storage", "gem mine"],
    "town hall": ["town hall", "builder hall"],
}
# Builder Base without a plan of your own: these key buildings first (then the priciest affordable)
BB_DEFAULT_ROWS = [{"name": n, "base": "builder", "th": ""} for n in
                   ("builder hall", "ottos outpost", "battle machine", "battle copter", "builder barracks",
                    "star laboratory", "clock tower")]


def norm_name(s):
    """'Archer Tower x3' / 'Lonashot&' / 'Builder's Hut (lvl 5)' -> 'archer tower' / 'lonashot' / 'builders hut'."""
    s = re.sub(r"\(.*?\)", " ", str(s).lower())
    s = re.sub(r"(?<=[a-z.])0|0(?=[a-z.'])", "o", s)  # OCR reads O as 0 inside words: '0.T.T.0's' = O.T.T.O's
    s = re.sub(r"\b(x\s*\d+|lvl\s*\d+|level\s*\d+|to\s*\d+|\d+)\b", " ", s)
    s = re.sub(r"[^a-z ]", "", s.replace("-", " ").replace(".", ""))
    return re.sub(r"\s+", " ", s).strip()


def name_match(a, b):
    """Fuzzy: OCR turns Longshot into 'Lonashot&' and Storage into 'Storaae'."""
    a, b = (re.sub(r"^new ", "", norm_name(x)) for x in (a, b))  # the lab list tags fresh items 'New'
    if not a or not b:
        return False
    if a == b:
        return True
    if len(a.split()) != len(b.split()):  # 'dark elixir storage' is not 'elixir storage'
        return False
    if [w[0] for w in a.split()] != [w[0] for w in b.split()]:  # OCR keeps first letters; 'hog rider' != 'hog glider'
        return False
    # short names need a closer match ('miner' is not 'mine'); longer ones survive OCR slips ('scabbershot')
    return difflib.SequenceMatcher(None, a, b).ratio() >= (0.9 if min(len(a), len(b)) <= 6 else 0.8)


def category_of(name):
    exact = next((c for c, ns in UPGRADE_CATEGORIES.items() if norm_name(name) in ns), None)
    if exact:
        return exact
    best = ("other", 0)
    for cat, names in UPGRADE_CATEGORIES.items():
        for n in names:
            if name_match(name, n) and len(n) > best[1]:  # longest match: 'dark elixir storage' over 'elixir storage'
                best = (cat, len(n))
    return best[0]


WIKI_DIR = os.path.join(BASE_DIR, "wiki")
_WIKI = {}
# Hammer Jam (50% off), Gold Pass (up to 20% off), both at once...: every price on one list has the same discount
DISCOUNTS = (1.0, 0.95, 0.9, 0.85, 0.8, 0.75, 0.7, 0.65, 0.6, 0.55, 0.5, 0.45, 0.4, 0.35, 0.3)


def wiki_data():
    """wiki/buildings.json (made by build_wiki_data.py): per building its levels with cost + required hall level."""
    if "d" not in _WIKI:
        try:
            with open(os.path.join(WIKI_DIR, "buildings.json"), encoding="utf-8") as f:
                _WIKI["d"] = json.load(f)
        except (OSError, ValueError):
            _WIKI["d"] = {}
    return _WIKI["d"]


def wiki_key(name, base):
    """'home:cannon' for an OCR'd list name like 'Cannon x4' (fuzzy), or None."""
    k = (norm_name(name), base)
    if k not in _WIKI:
        hits = [key for key, v in wiki_data().items() if v["base"] == base and name_match(k[0], key.split(":", 1)[1])]
        # several fuzzy hits ('Giaa Bomb': Giga Bomb / Giant Bomb): the closest one
        _WIKI[k] = max(hits, key=lambda key: difflib.SequenceMatcher(None, k[0], key.split(":", 1)[1]).ratio(),
                       default=None)
    return _WIKI[k]


def level_for_price(key, price, factor=1.0):
    """Current level of a building whose next upgrade costs `price` (after `factor` discount), or None."""
    e = wiki_data().get(key)
    if not e or not price:
        return None
    full = price / factor
    hits = [lv["level"] - 1 for lv in e["levels"]
            if lv["cost"] and abs(lv["cost"] - full) <= max(lv["cost"] * 0.012, 600)]
    return hits[0] if len(hits) == 1 else None  # two levels with that price: unknown (the scan then reads it)


def infer_discount(rows, base):
    """The discount that makes the most list prices line up with real wiki prices (smallest discount on a tie)."""
    best = (0, 1.0)
    for f in DISCOUNTS:
        n = sum(1 for nm, p in rows if (k := wiki_key(nm, base)) and level_for_price(k, p, f) is not None)
        if n > best[0]:
            best = (n, f)
    return best[1]


def max_level(key, hall_level, hero_hall=None):
    """Highest level of this building allowed at that Town Hall / Builder Hall (heroes: by Hero Hall level)."""
    e = wiki_data().get(key)
    if not e:
        return None
    hall = e["levels"][-1].get("hall", "town hall")
    if hall == "hero hall":
        if hero_hall is None and hall_level is not None:  # not scanned: the most the Hero Hall can be at this TH
            hero_hall = max_level("home:hero hall", hall_level)
        hall_level = hero_hall
    if hall == "none" or hall_level is None:
        return e["levels"][-1]["level"]
    ok = [lv["level"] for lv in e["levels"] if lv["req"] <= hall_level]
    return max(ok) if ok else 0


NO_WIKI = ("blacksmith", "reinforcement camp")  # real buildings without wiki data: level read from the game


def is_wall(name):
    """'Wall', 'Wall x28', "': Wall x2" - never bought from the builder list (walls have their own routine)."""
    # 'Wall x 55' - the count is often OCR'd as letters ('Wall x SS', 'Wall x I50'); never 'Wall Wrecker'
    return bool(re.fullmatch(r"\W*walls?\W*(x\s*\S{1,4})?\W*", (name or "").lower()))  # ('Wall x $4')


def count_of(name):
    """'Wall x 19' -> 19 ('x S' -> 5: the game's 5 / 0 / 1 / 8 read as S / O / I / B); no count -> 1."""
    m = re.search(r"x\s*([\dSOIlB]{1,4})\s*$", name.strip(), re.I)
    if not m:
        return 1
    d = m.group(1).translate(str.maketrans("SsOoIlB", "5500118"))
    return int(d) if d.isdigit() else 1


def time_to_max(sd, base):
    """(builder-seconds of upgrades left until everything is max for this hall, upgrades left, builders) from a
    planner scan. Upgrade times from the wiki data; walls aren't counted, nor what's upgrading right now."""
    hall, hero = sd.get("hall"), sd.get("hero_hall")
    total = n = 0
    for r in sd.get("items", []):
        e = wiki_data().get(r.get("key")) if r.get("key") != "home:wall" else None  # walls: their own card
        mx = max_level(r["key"], hall, hero) if e else None
        if mx is None or r.get("level") is None:
            continue
        for lv in e["levels"]:
            if r["level"] < lv["level"] <= mx:
                total += lv.get("time", 0) * r.get("count", 1)
                n += r.get("count", 1)
    huts = sum(r.get("count", 1) for r in sd.get("items", []) if r.get("key") == "home:builders hut")
    return total, n, (huts or 5) if base == "home" else 3  # Builder Base: its top bar shows x/3


def walls_left(sd):
    """Home walls from a planner scan: ({level: count}, max level at this Town Hall, walls below it, gold/elixir
    needed to bring every one of them to max - each wall priced level by level from where it is now)."""
    e = wiki_data().get("home:wall")
    mx = max_level("home:wall", sd.get("hall")) if e else None
    counts, todo, cost = {}, 0, 0
    for r in sd.get("items", []):
        if r.get("key") == "home:wall" and r.get("level") is not None:
            counts[r["level"]] = counts.get(r["level"], 0) + r.get("count", 1)
            if mx and r["level"] < mx:
                todo += r.get("count", 1)
                cost += r.get("count", 1) * sum(x["cost"] for x in e["levels"] if r["level"] < x["level"] <= mx)
    return counts, mx, todo, cost


def clipboard_usable():
    """False while Windows can't hand out its clipboard - e.g. the PC is locked (then the export can't arrive)."""
    try:
        return subprocess.run(["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"], capture_output=True,
                              text=True, timeout=15, creationflags=NO_WINDOW).returncode == 0
    except Exception:
        return False


def read_clipboard():
    """Windows clipboard text ('' if none). BlueStacks copies Android's clipboard here."""
    try:
        return subprocess.run(["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"], capture_output=True,
                              text=True, timeout=15, creationflags=NO_WINDOW).stdout or ""
    except Exception:
        return ""


def parcel_json(out):
    """The JSON object in a 'service call clipboard' reply (a hex dump of UTF-16 text), '' if none."""
    raw = b"".join(struct.pack("<I", int(w, 16)) for w in re.findall(r"\b([0-9a-f]{8})\b", out or ""))
    txt = raw.decode("utf-16-le", "ignore")
    i = txt.find('{"')
    try:
        return json.dumps(json.JSONDecoder().raw_decode(txt[i:])[0]) if i >= 0 else ""
    except ValueError:
        return ""


def settings_drag_start(f):
    """y of a grey section-header band low in More Settings' list (rows are blue), or None."""
    k = f.shape[1] / 1920
    y0 = int(240 * k)
    col = f[y0:int(900 * k), int(500 * k)].astype(int)
    grey = (np.abs(col[:, 0] - col[:, 2]) < 25) & (col.mean(axis=1) > 170)
    runs, start = [], None
    for i, g in enumerate(list(grey) + [False]):
        if g and start is None:
            start = i
        elif not g and start is not None:
            if i - start >= 20 * k:
                runs.append(y0 + (start + i) // 2)
            start = None
    low = [y for y in runs if y >= 300 * k]  # room to drag at least ~280px up
    return max(low) if low else None


def settings_tag(frame):
    """Player tag under the name in the Settings window ('#V9GJCRCL'), or None. Q and 0 look alike: compare tags
    with same_tag()."""
    if not HAVE_TESS:
        return None
    k = frame.shape[1] / 1920
    g = cv2.cvtColor(frame[int(209 * k):int(241 * k), int(870 * k):int(1060 * k)], cv2.COLOR_BGR2GRAY)
    try:
        t = pytesseract.image_to_string(cv2.resize(g, None, fx=3, fy=3), timeout=5,
                                        config="--psm 7 -c tessedit_char_whitelist=#0289PYLQGRJCUV").strip()
    except Exception:
        return None
    return t if re.fullmatch(r"#[0289PYLQGRJCUV]{6,10}", t) else None


same_tag = lambda a, b: bool(a and b) and a.replace("Q", "0") == b.replace("Q", "0")


def settings_name(frame):
    """Player name beside the avatar in the Settings window (white on blue), or None."""
    if not HAVE_TESS:
        return None
    k = frame.shape[1] / 1920
    g = cv2.cvtColor(frame[int(166 * k):int(206 * k), int(870 * k):int(1100 * k)], cv2.COLOR_BGR2GRAY)
    try:  # plain greyscale reads this chunky font best (binarising it made 'GeoCol2' into 'GeaCol2d')
        words = pytesseract.image_to_string(cv2.resize(g, None, fx=3, fy=3), config="--psm 7", timeout=5).split()
    except Exception:
        return None
    return words[0] if words and len(words[0]) >= 2 else None


def export_items(data):
    """The game's 'Export Village data' JSON -> {'home': items, 'builder': items} in the planner's scan format.
    Exact levels of everything built (an upgrading one counts as its next level, like plan_progress does)."""
    ids = {i: k for k, e in wiki_data().items() for i in e.get("ids", [])}
    out = {}
    for base, parts in (("home", ("buildings", "traps", "heroes", "guardians")),
                        ("builder", ("buildings2", "traps2", "heroes2"))):
        items = {}
        for part in parts:
            for x in data.get(part) or []:
                k = ids.get(x.get("data"))
                if k and isinstance(x.get("lvl"), int):
                    up = "timer" in x
                    r = items.setdefault((k, x["lvl"] + up, up), {"key": k, "name": wiki_data()[k]["name"],
                                                                  "level": x["lvl"] + up, "count": 0, "upgrading": up})
                    r["count"] += x.get("cnt", 1)  # supercharged copies come as separate rows
        out[base] = list(items.values())
    return out


def load_attacks():
    """attack_log.jsonl's records (unreadable lines skipped)."""
    out = []
    try:
        with open(ATTACK_LOG, encoding="utf-8") as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
    except OSError:
        pass
    return out


def battle_loot(rec):
    """(gold, elixir) taken off the base in a recorded battle: what it offered less what was still on it at the end.
    (Not the storage's rise: a full storage doesn't rise, and that says nothing about the battle.) None if unread."""
    for q in reversed(rec.get("curve") or []):
        if q[2] is not None and q[3] is not None and q[2] <= rec["offered"][0] and q[3] <= rec["offered"][1]:
            return rec["offered"][0] - q[2], rec["offered"][1] - q[3]
    return None


def farm_model(recs, full=(False, False), now=()):
    """How to farm the most loot an hour, worked out from the last 100 attacks (40: the minimum jumped about). Only
    a storage with room counts (full: gold / elixir is full). now: the bases seen in the search going on - 'min' goes by
    the last 25 bases seen, so it comes down at once when there's little loot about. {'min': the least useful loot a base must offer, 'rate': the loot a second that
    plan brings over the whole cycle - searching, the battle, home again, 'bonus': the league's win bonus (50%
    damage), 'share': how much of a base's loot an attack takes, 'n'}. None with under 3 attacks."""
    recs = [r for r in recs if r.get("gain") and r.get("offered") and None not in r["offered"] and r.get("time")
            and r.get("home") and 0 < r["home"] - r["time"] < 400][-100:]
    got = [(r, battle_loot(r)) for r in recs]
    got = [(r, x) for r, x in got if x]
    if len(got) < 3:
        return None
    med = lambda xs, d: sorted(xs)[len(xs) // 2] if xs else d
    use = [i for i in (0, 1) if not full[i]] or [0, 1]
    offers = sum(r["offered"][i] for r, _ in got for i in use)
    share = min(1.0, max(0.2, sum(x[i] for _, x in got for i in use) / offers)) if offers else 0.6
    won = [r["gain"][i] - x[i] for r, x in got for i in (0, 1) if r["curve"][-1][1] >= 50 and r["gain"][i] > 0]
    bonus = max(0, med(won, 0)) * len(use)  # the same for gold and for elixir, on every win
    wins = sum(r["curve"][-1][1] >= 50 for r, _ in got) / len(got)
    battle = med([r["home"] - r["time"] for r in recs], 60)
    search = [(len(r.get("bases") or [0]), r["search_s"]) for r in recs if r.get("search_s")]
    first = med([s for n, s in search if n == 1], 13)
    skip = max(3, med([(s - first) / (n - 1) for n, s in search if n > 1], 9))  # one more base
    seen = [b for r in recs for b in r.get("bases") or [r["offered"]]] + list(now)
    seen = sorted(sum(b[i] for i in use) for b in seen[-25:] if None not in b)
    best = (0, 0)
    for k in range(int(len(seen) * 0.75) + 1):  # 'attack from seen[k] up' (never pickier than 1 base in 4)
        good = seen[k:]
        t = first + skip * (len(seen) / len(good) - 1) + battle
        best = max(best, ((share * sum(good) / len(good) + bonus * wins) / t, seen[k] if k else 0))
    return {"rate": best[0], "min": best[1], "bonus": bonus, "share": share, "n": len(got), "use": use}


def smart_text(m):
    if not m:
        return "ON · learning: it decides by itself after 3 attacks (your own settings until then)"
    what = {(0,): " gold", (1,): " elixir"}.get(tuple(m["use"]), "")
    return (f"ON · attacks bases worth {m['min'] / 1e6:.2f}M+{what} · leaves after 50% once loot slows · "
            f"~{m['rate'] * 3600 / 1e6:.0f}M/h expected ({m['n']} attacks)")


def smart_leave(m, curve):
    """Time to surrender? curve: [[seconds, damage %, gold left, elixir left], ...]. Not before 50% damage (seen
    twice: the win bonus is worth more than any other few seconds) - then as soon as the last ~3 s brought less
    than a new attack would. No win bonus to wait for: the same from 15 s in."""
    if len(curve) < 2 or not (min(curve[-1][1], curve[-2][1]) >= 50
                              or curve[-1][0] >= 15 and m["bonus"] < m["rate"] * 8):
        return False
    pts = [q for q in curve if q[2] is not None and q[3] is not None]
    if not pts or curve[-1][0] - pts[-1][0] > 4:
        return curve[-1][1] >= 50  # the loot can't be read: the win is in, go
    then = next((q for q in reversed(pts) if pts[-1][0] - q[0] >= 2.5), None)
    return bool(then) and (sum(then[2 + i] - pts[-1][2 + i] for i in m["use"])
                           / (pts[-1][0] - then[0]) < m["rate"])


def available_slots(frame, kind):
    """(normal, goblin) free slots, from the open panel's tab for this kind: its 'free/total' counter, and its
    icon - the green goblin face when only the (gem-costing) goblin builder / researcher is free."""
    if not panel_box(frame):
        return 0, 0
    k = frame.shape[1] / 1920
    x, y = LIST_TABS[kind]
    c = read_counter(frame, tuple(int(v * k) for v in (x - 55, y + 2, x + 55, y + 42)))
    free = c[0] if c else 0
    if face_in(frame, tuple(int(v * k) for v in (x - 32, y - 42, x + 32, y)), "goblin_tab"):
        return 0, free
    return free, 0


def list_rows(frame, keep=None):
    """Rows of the open upgrade panel: [(name, price, affordable, (x, y))]. Each row is a card: name (white;
    green = a new building to place, returned as 'New ...'), timer, and the price under it - white when you can
    afford it, red when you can't. Upgrades in progress (green bars) and section headers have no price.
    keep(price) False: that row's name isn't read (Tesseract is the slow part) - it comes back as None."""
    box = panel_box(frame)
    if not box or not HAVE_TESS:
        return []
    x0, x1, py0, py1 = box
    k = frame.shape[1] / 1920
    c = frame[py0:py1, x0:x1]
    hsv = cv2.cvtColor(c, cv2.COLOR_BGR2HSV)
    b, g, r = (c[:, :, i].astype(int) for i in range(3))
    white = (hsv[:, :, 2] > 190) & (hsv[:, :, 1] < 60)
    red = (r > 170) & (r - g > 90) & (r - b > 60)
    green = (g > 150) & (g - r > 30) & (g - b > 60)
    pc0, pc1, nx0, nx1 = (int(v * k) for v in (288, 466, 80, 330))  # price column / name column, in the panel
    prof = (white | red)[:, pc0:pc1].sum(axis=1)
    out, y, H = [], 0, c.shape[0]
    while y < H:
        if prof[y] <= 3:
            y += 1
            continue
        ya = y
        while y < H and prof[y] > 3:
            y += 1
        yb = y
        if not 16 * k <= yb - ya <= 40 * k:
            continue
        a, bb = max(0, ya - 4), min(H, yb + 4)
        pw, pr = white[a:bb, pc0:pc1], red[a:bb, pc0:pc1]
        is_red = pr.sum() > pw.sum()
        price = read_digit_blobs(pr if is_red else pw)  # a timer ('4d', '7h 29m') isn't a number: None
        if not price or price < 100:
            continue
        na, nb = max(0, ya - int(52 * k)), max(0, ya - int(6 * k))  # the name line sits just above the price
        if nb - na < 20 * k:
            continue  # name cut off at the top edge
        if keep and not keep(price):
            out.append((None, price, not is_red, (x0 + int(200 * k), py0 + (na + nb) // 2)))
            continue
        nm = (white | green)[na:nb, nx0:nx1].astype(np.uint8) * 255
        s = 48 / nm.shape[0]
        nm = cv2.resize(nm, None, fx=s, fy=s, interpolation=cv2.INTER_LINEAR)
        try:
            name = pytesseract.image_to_string(cv2.copyMakeBorder(255 - nm, 30, 30, 30, 30, cv2.BORDER_CONSTANT,
                                                                  value=255), config="--psm 7", timeout=5).strip()
        except Exception:
            name = ""
        name = re.sub(r"^[^A-Za-z0-9]+|^[A-Za-z]{1,2}\s+(?=[A-Z])", "", name)  # pet-row icons read as 'fl '
        if green[na:nb, nx0:nx1].sum() > white[na:nb, nx0:nx1].sum():
            name = "New " + name
        if name:
            out.append((name, price, not is_red, (x0 + int(200 * k), py0 + (na + nb) // 2)))
    return out


def card_deployed(frame, x):
    """A hero / siege machine / Clan Castle card whose unit is on the field: its health bar sits just above the
    card - bright green, as wide as the health left. Measured: 0.5-1.0 of the width on the field (a
    hurt Grand Warden 0.53), exactly 0 before it's placed (grass behind the bar never reaches this strip)."""
    H, W = frame.shape[:2]
    k = W / 1920
    band = cv2.cvtColor(frame[int(H * 0.785):int(H * 0.82), max(0, x - int(45 * k)):x + int(45 * k)],
                        cv2.COLOR_BGR2HSV)
    m = (band[:, :, 0] >= 40) & (band[:, :, 0] <= 80) & (band[:, :, 1] > 150) & (band[:, :, 2] > 170)
    return m.size > 0 and float(m.mean(axis=1).max()) >= 0.15


# drop lines saved as a clicked path, and the start / end keys older versions (and the Setup points list) use
LINE_KEYS = {"deploy_line": ("deploy_point", "deploy_line_end"), "deploy_line_2": ("deploy_point_2", "deploy_line_end_2"),
             "spell_line": ("spell_point", "spell_line_end")}


def fixed_path(fp, line):
    """A saved drop line as its points: the clicked path, else its old start -> end (or one spot); [] if not set."""
    if fp.get(line):
        return [list(q) for q in fp[line]]
    a, b = (fp.get(k) for k in LINE_KEYS[line])
    return [list(a), list(b or a)] if a else []


def path_point(path, f):
    """The point a fraction f (0..1) of the way along a drop line through any number of points (by length)."""
    if len(path) == 1:
        return int(path[0][0]), int(path[0][1])
    segs = [((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2) ** 0.5 for a, b in zip(path, path[1:])]
    d = max(0.0, min(1.0, f)) * sum(segs)
    for i, n in enumerate(segs):
        if d <= n or i == len(segs) - 1:
            a, b = path[i], path[i + 1]
            t = min(1.0, d / n) if n else 0.0
            return int(a[0] + (b[0] - a[0]) * t), int(a[1] + (b[1] - a[1]) * t)
        d -= n


def icon_empty(frame, x, y, half=14):
    """A used-up troop slot turns grey: low saturation at its centre."""
    p = frame[max(0, y - half):y + half, max(0, x - half):x + half]
    return p.size > 0 and float(cv2.cvtColor(p, cv2.COLOR_BGR2HSV)[:, :, 1].mean()) < 35
