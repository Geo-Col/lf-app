"""Bot: buying walls (home + Builder Base)."""
import os
import re
import time

import cv2

from lootfarmer.config import LOG_DIR, pytesseract, save_config
from lootfarmer.gamedata import DISCOUNTS, count_of, is_wall, list_rows, walls_left, wiki_data, wiki_key
from lootfarmer.vision import SCALE, crop, panel_box, read_digit_blobs, top_bar, white_number


class Walls:
    """Bot: buying walls (home + Builder Base)."""

    # --- walls ---
    def walls_progress(self, paid):
        """Walls just bought: move them up a level in this account's scan, so the dashboard's Walls card is current
        without waiting for the next export. Which level: the one whose upgrade costs what one wall cost."""
        sd = ((self.cfg.get("scans") or {}).get(self._last_name) or {}).get("home") or {}
        counts, mx, todo, _ = walls_left(sd)
        levels = [lv for lv in counts if mx and lv < mx]
        if not counts:  # this account's scan has no walls (an old builder-list scan): the export has them all
            self._need_wall_scan = True
        if not levels or not paid:
            return
        unit = getattr(self, "_wall_unit_paid", None)
        unit = unit and unit / getattr(self, "_wall_factor", 1)  # (the usual price of what was bought at a discount)
        cost = lambda lv: wiki_data()["home:wall"]["levels"][lv]["cost"] if lv < len(wiki_data()["home:wall"]["levels"]) else 0
        low = min(levels, key=lambda lv: abs(cost(lv) - unit)) if unit else min(levels)
        n = min(counts[low], getattr(self, "_wall_n", None) or max(1, round(paid / (cost(low) or paid))))
        rows = [r for r in sd["items"] if r.get("key") == "home:wall"]
        for r in rows:
            if r["level"] == low:
                r["count"] -= n
                break
        up = next((r for r in rows if r["level"] == low + 1), None)
        if up:
            up["count"] += n
        else:
            sd["items"].append({"key": "home:wall", "name": "Wall", "level": low + 1, "count": n, "upgrading": False})
        sd["items"] = [r for r in sd["items"] if r.get("count", 1) > 0]
        save_config(self.cfg)
        self.emit("scan", self._last_name)

    def wall_price(self):
        """Usual cost of the next wall upgrade (the lowest wall that isn't max), 0 if every wall is max, None if it's
        not known: walls not scanned, or a Town Hall newer than the wiki data (the builder list then tells)."""
        if self.ambiguous():
            return None  # not sure whose walls these are
        sd = ((self.cfg.get("scans") or {}).get(self._last_name) or {}).get("home") or {}
        counts, mx, todo, _ = walls_left(sd)
        if not counts or not mx:
            return None
        if not todo:
            return 0 if (sd.get("hall") or 0) <= wiki_data()["home:wall"]["levels"][-1]["req"] else None
        return wiki_data()["home:wall"]["levels"][min(lv for lv in counts if lv < mx)]["cost"]

    def spend_bank(self, storage, threshold=None):
        """Walls from the storage above the threshold (one amount, or {'gold': .., 'elixir': ..})."""
        thr = lambda c: (threshold.get(c) if isinstance(threshold, dict) else threshold) \
            or self.cfg["bank_spend_threshold"]
        if not any((storage.get(c) or 0) >= thr(c) for c in ("gold", "elixir")):
            return False
        if time.time() < self._bank_backoff.get("builder", 0):
            return False
        if self.free_slots(self.shot(), "builder") == 0:  # walls are instant but still need a free builder
            self._bank_backoff["builder"] = time.time() + 600
            self.log("Walls: every builder is busy (the game needs a free one even for walls) - farming on, "
                     "checking again in 10 min.")
            return False
        did = False
        for cur in ("gold", "elixir"):
            val = storage.get(cur)
            if val is None or val < thr(cur):
                continue
            if time.time() < self._bank_backoff.get(cur, 0):
                continue
            sv = self._saving_home
            if sv and sv[0] == self._last_name and sv[2] == cur and time.time() < sv[3] and self.mode != "walls":
                continue  # the upgrade plan is saving this resource for its next target: walls don't spend it
            self.sleep(0.5)
            region = self.cfg["ocr_regions"].get(f"bank_{cur}_region") or (0, 0, 1, 1)
            again = white_number(self.shot(), region)
            if again is None:  # the counter mid-animation (just after a battle): one more look
                self.sleep(1.0)
                again = white_number(self.shot(), region)
            if again != val:  # a one-off misread (e.g. 1.7M read as 17M) must never trigger a purchase
                self.log(f"{cur.title()} read {val:,} then {again} - not sure, skipping this time.", "warn")
                continue
            did = True
            bought = self.buy_wall(cur, val)
            self.reset_home_view()  # the wall selection zoomed the camera in: back out before the next battle
            if bought:
                break  # (both storages may have paid: the next look at the village reads them again)
            elif getattr(self, "_no_wall_rows", False):  # no 'Wall' row on the list: they're all max here
                self._bank_backoff.update(gold=time.time() + 6 * 3600, elixir=time.time() + 6 * 3600)
                self.log("Walls: every wall on this account is max - not looking again for 6 h.", "ok")
                break
            else:
                self._bank_backoff[cur] = time.time() + 300
                self.log(f"Couldn't buy a {cur} wall - trying again in 5 min.", "warn")
        return did

    def list_settled(self, timeout=4.0):
        """A screenshot once the upgrade panel's list has stopped gliding (two frames alike)."""
        prev, end = None, time.time() + timeout
        while True:
            f = self.shot()
            box = panel_box(f)
            roi = cv2.cvtColor(f[box[2]:box[3], box[0]:box[1]], cv2.COLOR_BGR2GRAY) if box else None
            if roi is None or (prev is not None and prev.shape == roi.shape and cv2.absdiff(roi, prev).mean() < 1.5)                     or time.time() > end:
                return f
            prev = roi
            self.sleep(0.3)

    def wall_fail(self, why, frame):
        cv2.imwrite(os.path.join(LOG_DIR, "debug_wall.png"), frame)
        self.log(f"Wall upgrade: {why}. Screen saved as debug_wall.png.", "warn")
        self.close_popups()
        return False

    def bar_price(self, frame, btn):
        """Price printed above an Upgrade button: white when affordable, red when not."""
        k = frame.shape[1] / 1920
        c = crop(frame, (btn[0] - int(100 * k), btn[1] - int(78 * k), btn[0] + int(60 * k), btn[1] - int(33 * k)), 0)
        if c is None:
            return None
        hsv = cv2.cvtColor(c, cv2.COLOR_BGR2HSV)
        b, g, r = (c[:, :, i].astype(int) for i in range(3))
        white = (hsv[:, :, 2] > hsv[:, :, 2].max() * 0.8) & (hsv[:, :, 1] < 70)
        red = (r > 170) & (r - g > 70) & (r - b > 50)
        return read_digit_blobs(white | red)

    def upgrade_pair(self, frame, name="wall_upgrade_hammers"):
        """The Upgrade More bar's two double-hammer Upgrade buttons as (gold, elixir) - gold is always the left one.
        Matched on the hammers only, so the price (1,500,000 / 5,000,000 ...) doesn't matter. None if not showing."""
        hits = self.wall_hammers(frame, name)
        if len(hits) != 2 or abs(hits[0][0] - hits[1][0]) < 80 * frame.shape[1] / 1920:
            return None
        return tuple(hits)

    def wall_hammers(self, frame, name="wall_upgrade_hammers"):
        """The Upgrade More bar's double-hammer Upgrade buttons, left to right: home has gold + elixir, the Builder
        Base just Builder Gold (until its walls take Builder Elixir too)."""
        t = self.v.template(name)
        if t is None:
            return []
        small = cv2.resize(frame, None, fx=SCALE, fy=SCALE, interpolation=cv2.INTER_AREA)
        res = cv2.matchTemplate(small, t[2], cv2.TM_CCOEFF_NORMED)
        th, tw = t[1]
        hits = []
        for _ in range(2):
            _, v, _, loc = cv2.minMaxLoc(res)
            if v < 0.8:
                break
            hits.append((int(loc[0] / SCALE + tw / 2), int(loc[1] / SCALE + th / 2)))
            x0, y0 = loc
            res[max(0, y0 - th // 4):y0 + th // 4, max(0, x0 - tw // 2):x0 + tw // 2] = -1  # next peak elsewhere
        return sorted(h for h in hits if abs(h[1] - hits[0][1]) < 40)  # same bar row

    def select_wall(self, kind="builder"):
        """Open the builder list (kind 'bb_builder': the Builder Base's), tap a 'Wall' row once the list has stopped
        sliding, close the list. Returns the Upgrade More button if a wall really is selected, else None."""
        icon = top_bar(self.shot(), kind)[0]
        # 1) the whole list once: every 'Wall xN' level and its price (the list's order changes between openings -
        #    a 'Suggested' section moves rows around - so the first Wall row seen isn't necessarily the one to buy)
        #    Faster when this account's walls are known (planner scan): the lowest level's row - its price at any
        #    discount - is tapped the moment it shows, and only rows priced like a wall get their name read
        wl = (wiki_data().get("home:wall") or {}).get("levels") or []
        near = lambda p, c: abs(p - c) <= max(c * 0.012, 600)
        target, keep = [], None
        if kind == "builder" and wl:
            counts, mx, _, _ = walls_left(((self.cfg.get("scans") or {}).get(self._last_name) or {}).get("home") or {})
            low = min((lv for lv in counts if mx and lv < mx), default=None)
            target = [wl[low]["cost"] * f for f in DISCOUNTS] if low is not None and low < len(wl) else []
            costs = [lv["cost"] * f for lv in wl for f in DISCOUNTS]
            keep = lambda p: any(near(p, c) for c in costs)
        budget = getattr(self, "_wall_budget", None)
        if panel_box(self.shot()):
            self.tap(icon, 1.0)  # close + reopen: from the top
        self.tap(icon, 1.3)
        prices, prev, opened, hit = set(), None, False, None
        for _ in range(16):
            f = self.list_settled()
            box = panel_box(f)
            if not box:
                if self.v.find(f, "all_upgrades_complete", 0.75):  # a fully maxed village: no list at all
                    opened = True
                    break
                self.sleep(0.6)
                continue
            opened = True
            rows = list_rows(f, keep)
            walls = [r for r in rows if is_wall(r[0])]
            prices |= {r[1] for r in walls}
            hit = next((r for r in walls if any(near(r[1], t) for t in target) and box[2] + 40 < r[3][1] < box[3] - 40),
                       None)
            if hit:
                break
            sig = [r[:2] for r in rows]
            if sig == prev:
                break  # didn't move: the bottom
            prev = sig
            self.scroll_panel(box)
        if hit and (budget is None or hit[1] <= budget):  # the lowest level, on screen now: tap it right away
            prices = {hit[1]}
        self._no_wall_rows = opened and not prices  # the list opened, read to the end: no 'Wall' row = all max
        if not prices:
            if panel_box(self.shot()):
                self.tap(icon, 1.0)
            return None
        budget = getattr(self, "_wall_budget", None)
        fits = [p for p in prices if budget is None or p <= budget]
        self._wall_too_dear = None if fits else min(prices)
        if not fits:  # not even one wall of the cheapest level: nothing to select
            self.tap(icon, 1.0)
            return None
        want = min(fits)  # the cheapest level we can pay
        rows = [hit[3]] if hit and hit[1] == want else []
        # 2) (not known which level is the lowest) back to the top, then down until that level's row is on screen -
        #    tapped where it is NOW
        if not rows:
            self.tap(icon, 1.0)
            self.tap(icon, 1.3)
        for _ in range(0 if rows else 16):
            f = self.list_settled()
            box = panel_box(f)
            if not box:
                break
            rows = [r[3] for r in list_rows(f, keep) if is_wall(r[0]) and r[1] == want
                    and box[2] + 40 < r[3][1] < box[3] - 40]
            if rows:
                break
            self.scroll_panel(box)
        if not rows:
            if panel_box(self.shot()):
                self.tap(icon, 1.0)
            return None
        self._wall_unit = want  # one wall of that row (list price)
        self.tap(rows[0], 1.2)
        f = self.shot()
        if panel_box(f):  # the list sometimes stays open over the buttons: its icon closes it
            self.tap(icon, 1.2)
        name = self.selected_label(self.shot())[0]
        other = (wiki_key(name, "home") if kind == "builder" else None if is_wall(name) else name) if name else None
        if other and other != "home:wall":  # only walls have Upgrade More - this catches a clearly different
            # building ('Cannon (Level 21)')
            self.log(f"Wall upgrade: the tap selected '{name}', not a wall.", "warn")
            return None
        end = time.time() + 3  # only walls have 'Upgrade More' (greyed/red when it's the only wall of its level)
        while True:
            f = self.shot()
            if (self.upgrade_pair(f) if kind == "builder" else self.wall_hammers(f)):  # Upgrade More bar already
                # open: its greyed 'Remove Wall' isn't Upgrade More
                return "open"
            hit = self.find(f, "upgrade_more_button") or self.find(f, "upgrade_more_disabled")
            if hit or time.time() > end:
                return hit
            self.sleep(0.5)

    def wall_rows(self, icon):
        rows = self._wall_rows(icon)
        acc = self._last_name or "?"
        if not rows and not getattr(self, "_no_list", False) and self.__dict__.get("_wall_page", {}).get(acc):
            self._wall_page[acc] = 0  # the list changed since (rows bought / finished): from the top this time
            rows = self._wall_rows(icon)
        if not rows and not getattr(self, "_no_list", False):  # new prices (an update, a discount never seen) hide
            self.__dict__.setdefault("_wall_page", {})[acc] = 0  # them from the quick look: read every name
            rows = self._wall_rows(icon, every_name=True)
            if rows:
                self.log(f"Walls: found by reading every name - prices from {min(r[0] for r in rows):,}, noted.", "ok")
        self.__dict__.setdefault("_wall_seen", set()).update(r[0] for r in rows)
        low = self.wall_price()  # today's price against the usual one: Gold Pass, Hammer Jam, a price cut
        f = min(r[0] for r in rows) / low if rows and low else 1
        self._wall_factor = f if f < 1 else 1  # (above 1: the scan is behind - its lowest walls are bought already)
        return rows

    def _wall_rows(self, icon, every_name=False):
        """Open the builder list and read its 'Wall xN' rows: [(price, count, (x, y) now)], the list left on the page
        that shows them. This account's wall rows started on page N last time: dragged straight there (no reading on
        the way), and only rows priced like a wall get their name read (the slow part)."""
        wl = (wiki_data().get("home:wall") or {}).get("levels") or []
        costs = [lv["cost"] * f for lv in wl for f in DISCOUNTS] + list(getattr(self, "_wall_seen", ()))
        keep = (lambda p: any(abs(p - c) <= max(c * 0.012, 600) for c in costs)) if wl and not every_name else None
        acc = self._last_name or "?"
        skip = self.__dict__.setdefault("_wall_page", {}).get(acc, 0)
        if panel_box(self.shot()):
            self.tap(icon, 1.0)  # close + reopen: from the top
        self.tap(icon, 1.3)
        f = self.list_settled()
        for _ in range(max(0, skip - 1)):  # straight to just above where the walls were (rows move a little)
            box = panel_box(f)
            if not box:
                break
            self.scroll_panel(box)
            f = self.shot()
        page, prev, seen = max(0, skip - 1), None, {}
        for _ in range(16):
            f = self.list_settled()
            box = panel_box(f)
            if not box:
                self._no_list = bool(self.v.find(f, "all_upgrades_complete", 0.75))
                return []
            rows = list_rows(f, keep)
            walls = [(r[1], count_of(r[0]), r[3]) for r in rows if is_wall(r[0]) and box[2] + 40 < r[3][1] < box[3] - 40]
            if walls and acc not in self._wall_page or (walls and not seen):
                self._wall_page[acc] = page
            for pr, n, _ in seen.values():  # rows from earlier pages: their spot is gone (scrolled off)
                seen[pr] = (pr, n, None)
            for w in walls:
                seen[w[0]] = w
            sig = [r[:2] for r in rows]
            # every wall row seen: some on this page and the rows under the last of them aren't walls (or the end)
            below = [r for r in rows if walls and r[3][1] > max(w[2][1] for w in walls)]
            if walls and (below and not is_wall(below[0][0]) or sig == prev):
                return [(pr, n, xy) for pr, n, xy in walls] + [v for k, v in seen.items() if k not in {w[0] for w in walls}]
            if sig == prev:  # the end of the list
                break
            prev = sig
            self.scroll_panel(box)
            page += 1
        return list(seen.values())

    def buy_home_walls(self, cur, balance, region, _other_pass=True):
        """Home walls, in as few trips into the builder list as possible: the 'Wall xN' row whose walls spend the
        most of `balance` in one go (count x price - a lone cheap wall would waste the trip), all of them bought
        together (Upgrade More, Add Wall up to what's affordable), then - with the bar still open - the same walls'
        next level too if the storage still pays for it. True if anything was bought."""
        icon = top_bar(self.shot(), "builder")[0]
        self._no_list = False
        rows = self.wall_rows(icon)
        self._no_wall_rows = not rows and not self._no_list or self._no_list  # (a maxed village has no list)
        if not rows and self._no_wall_rows and self.wall_price():  # the export says walls are left: a misread list
            self._no_wall_rows = False
            self.wall_fail("no Wall row found in the builder list (walls are left on this account)", self.shot())
        if not rows:
            if panel_box(self.shot()):
                self.tap(icon, 1.0)
            return False
        if balance is None:
            balance = max(pr for pr, _, _ in rows)
        # the weakest walls first: the cheapest row (lowest level) that's affordable, as many of them as it pays for
        # (the bar left open then takes those same walls on up while the storage still pays)
        best = min((r for r in rows if r[0] <= balance), key=lambda r: r[0], default=min(rows, key=lambda r: r[0]))
        price, count, xy = best
        if price > balance:
            self._wall_too_dear = min(pr for pr, _, _ in rows)
            self.tap(icon, 1.0)
            return False
        self._wall_too_dear = None
        hit = None  # the row where it is NOW (the list may have glided; a row from an earlier page: scroll back)
        for _ in range(6):
            f = self.list_settled()
            box = panel_box(f)
            if not box:
                break
            hit = next((r[3] for r in list_rows(f, lambda p: p == price) if is_wall(r[0]) and r[1] == price
                        and box[2] + 40 < r[3][1] < box[3] - 40), None)
            if hit:
                break
            self.scroll_panel(box, up=True)
        if not hit:
            self.log("Wall upgrade: lost the wall row in the builder list.", "warn")
            if panel_box(self.shot()):
                self.tap(icon, 1.0)
            return False
        self.tap(hit, 1.2)
        if panel_box(self.shot()):
            self.tap(icon, 1.2)
        txt = self.selected_label(self.shot(), raw=True) or self.selected_label(self.shot(), raw=True)
        # 'Wall (Level 15)' somewhere in the read (the level part / lines above it may come out garbled), or the
        # bar's Upgrade More / Remove Wall (only walls have it): never buy anything but walls
        name = " ".join(txt.split())
        f = self.shot()
        if not (re.search(r"(?i)\bwall\b(?!\s*wreck)", name) or self.find(f, "upgrade_more_button")
                or self.find(f, "upgrade_more_disabled") or self.upgrade_pair(f)):
            self.wall_fail(f"the tap selected '{name or 'something unreadable'}', not a wall - left it", self.shot())
            return False
        bought = False
        n_sel = None  # walls in the selection (known after the first purchase)
        for go in range(3):  # this level, then (bar still open) the same walls' next levels
            n_want = min(count, balance // price) if go == 0 else None
            r = self.wall_bar_buy(cur, balance, price if go == 0 else None, n_want, region, n_sel)
            if not r:
                break
            bought, (paid, after, n_sel) = True, r
            balance = after if after is not None else balance - paid
        # The other storage (e.g. elixir after gold) is never paid from the bar left open here: that bar can be gone
        # or hold the wrong walls. It gets its own fresh trip - builder list -> Wall row -> bar - like the first one.
        if bought and _other_pass:
            other = "elixir" if cur == "gold" else "gold"
            oreg = self.cfg["ocr_regions"].get(f"bank_{other}_region")
            obal = white_number(self.shot(), oreg) if oreg else None
            if obal and obal >= min(pr for pr, _, _ in rows):
                self.log(f"Walls: {other} can pay for more ({obal:,}) - back into the builder list for it.")
                self.sleep(0.5)
                self.buy_home_walls(other, obal, oreg, _other_pass=False)
        return bought

    def wall_bar_buy(self, cur, balance, unit, n_want, region, n_sel=None):
        """A wall is selected: buy its upgrade in `cur` - n_want walls of its level (Upgrade More + Add Wall /
        Remove Wall until it's what `balance` pays), or the selection as it stands (unit None: the bar left open
        after a purchase). (price paid, storage after) or None. Never gems: only a dialog that says Walls + `cur`."""
        k = self.shot().shape[1] / 1920
        # several walls' bar (Remove Wall, Add Wall, gold, elixir, rings): double-hammer buttons; one wall's bar
        # (Info, Select Row, Upgrade More, gold, elixir, rings): single hammers
        pair, single, end = None, False, time.time() + 4
        while not pair and time.time() < end:
            f = self.shot()
            pair = self.upgrade_pair(f)
            if not pair:
                pair = self.upgrade_pair(f, "wall_upgrade_hammer")
                single = bool(pair)
            if not pair:
                self.sleep(0.3)
        if not pair:
            return None
        if single and n_want and n_want >= 2:  # Upgrade More: the bar for several walls of this level
            self.tap((pair[0][0] - int(214 * k), pair[0][1] + int(12 * k)), 1.2)
            p2, end = None, time.time() + 3
            while time.time() < end:
                p2 = self.upgrade_pair(self.shot())
                if p2:
                    break
                self.sleep(0.3)
            if p2:  # (still one wall's bar: 'No more walls at that level' - just this one, then)
                pair, single = p2, False
        btn = pair[0] if cur == "gold" else pair[1]
        cost = self.bar_price(self.shot(), btn)
        if not cost:
            return None  # (maxed: no price on the button)
        if not unit and n_sel:  # the bar left open: its walls' next level - one wall's price from the total
            unit = cost / n_sel
        if not single:  # Remove Wall, Add Wall, gold, elixir, rings: walls added / dropped to fit the balance
            add = (pair[0][0] - int(212 * k), pair[0][1] + int(12 * k))
            remove = (pair[0][0] - int(422 * k), pair[0][1] + int(12 * k))
            per = unit or cost
            target = min(n_want or 999, balance // per) * per if per else cost
            same = 0
            while cost + per <= min(balance, target) and same < 2:  # quick bursts, then the total read again
                for _ in range(min(int((min(balance, target) - cost) // per), 20)):
                    self.adb.tap(*add)
                    time.sleep(0.15)
                self.sleep(0.6)
                new = self.bar_price(self.shot(), btn)
                same = same + 1 if new == cost else 0  # no more walls of this level to add
                cost = new or cost
            if per > balance:  # not even one of these walls: nothing to remove down to
                return None
            for _ in range(3):  # exactly the walls too many in one burst, read again; stop if nothing changed
                if cost <= balance:
                    break
                for _ in range(min(int(-(-(cost - balance) // per)), 60)):
                    self.adb.tap(*remove)
                    time.sleep(0.15)
                self.sleep(0.6)
                new = self.bar_price(self.shot(), btn)
                if not new or new == cost:
                    break
                cost = new
        if cost > balance:
            return None
        self.tap(btn, 1.0)
        if single:  # one wall: the normal upgrade window - its green Confirm must show the same price
            ok, shown, end = None, None, time.time() + 6
            while not ok and time.time() < end:
                ok, shown = self.resource_confirm("builder")
                if not ok:
                    self.sleep(0.3)
            if not ok or shown != cost:
                self.wall_fail(f"upgrade window didn't check out (price {shown} vs {cost})", self.shot())
                return None
        else:  # 'Upgrade Walls' dialog: it must say Walls + this currency + a price, never gems
            ok = self.wait_for("wall_okay_button", 3, poll=0.3)
            frame = self.shot()
            if self.v.find(frame, "goblin_gem_prompt", 0.85):
                self.adb.back()
                self._bank_backoff["builder"] = time.time() + 600
                self.wall_fail("every builder is busy (the goblin builder asked for gems - declined)", frame)
                return None
            h, w = frame.shape[:2]
            try:
                text = pytesseract.image_to_string(cv2.cvtColor(frame[h * 2 // 5:h * 11 // 20, w // 4:w * 3 // 4],
                                                                cv2.COLOR_BGR2GRAY), timeout=8).lower()
            except Exception:
                text = ""
            if not ok or "wall" not in text or cur not in text or "gem" in text:
                self.wall_fail(f"upgrade dialog didn't check out ({text.strip()[:80]!r})", frame)
                return None
        self.tap(ok, self.cfg["bank_post_spend_delay"])
        after = white_number(self.shot(), region) if region else None
        if after is not None and after > balance - cost * 0.9:
            self.sleep(1.2)  # the counter animates down
            after = white_number(self.shot(), region)
        if after is not None and after > balance - cost * 0.9:
            self.wall_fail(f"{cur} didn't drop ({balance:,} -> {after:,}), so it didn't go through", self.shot())
            return None
        per = unit or cost
        n = max(1, round(cost / per))
        self.bump("walls", n)
        self._wall_paid, self._wall_n, self._wall_unit_paid = cost, n, per
        self.walls_progress(cost)
        self.log(f"Bought {n} wall upgrade{'s' if n > 1 else ''} for {cost:,} {cur}"
                 + (f" ({balance:,} -> {after:,})." if after is not None else "."), "ok")
        return cost, after, n

    def buy_wall(self, cur, balance=None, kind="builder"):
        """Builder list -> 'Wall' row (selects a wall) -> close list -> Upgrade More -> Upgrade in `cur`
        -> Okay, but only if the dialog really says it upgrades Walls for `cur` (never gems). kind 'bb_builder':
        the Builder Base's walls (its Upgrade More bar starts at 1 wall: Add Wall until it's what we can pay)."""
        bb = kind == "bb_builder"
        region = self.cfg["ocr_regions"].get(f"bank_{cur}_region")
        frame = self.shot()
        if balance is None and region:
            balance = white_number(frame, region)
        if not bb:
            return self.buy_home_walls(cur, balance, region)
        for attempt in range(3):  # a slid list can land the tap on the wrong building: just try again
            # always a fresh pick from the list: a bar left from the last purchase holds walls a level higher now
            self._wall_budget = balance
            more = self.select_wall(kind)
            if getattr(self, "_wall_too_dear", None):
                self.log(f"Walls: the cheapest wall level costs {self._wall_too_dear:,} - {cur} is {balance:,}, "
                         "not enough yet.")
                return False
            if more or self._no_wall_rows:  # no wall on the list at all: retrying won't help
                break
            self.log(f"Wall upgrade: didn't get a wall selected (attempt {attempt + 1}/3) - retrying.")
        else:
            return self.wall_fail("couldn't select a wall", self.shot())
        if not more:
            return False  # every wall is max (the caller says so)
        f = self.shot()
        lab = f[more[1] + 10:more[1] + 50, more[0] - 70:more[0] + 70].astype(int) if more != "open" else None
        disabled = lab is not None and ((lab[:, :, 2] > 170) & (lab[:, :, 2] - lab[:, :, 1] > 70) & (lab[:, :, 2] - lab[:, :, 0] > 50)).mean() > 0.08
        if disabled:
            # Only one wall of this level: 'Upgrade More' is greyed out (red text), so upgrade this single wall with
            # the bar's own gold (left) / elixir (right) Upgrade button, which sits a fixed distance to the right.
            k = f.shape[1] / 1920
            bx = int(more[0] + (211 if cur == "gold" else 425) * k)
            want = white_number(f, (bx - int(100 * k), more[1] - int(134 * k), bx + int(60 * k), more[1] - int(89 * k)))
            if not want:
                return self.wall_fail("single wall: couldn't read its price (can't afford it?)", f)
            if balance is not None and want > balance:
                return self.wall_fail(f"single wall costs {want:,} but storage is {balance:,} - not buying", f)
            self.log(f"Only one wall at this level - upgrading it on its own ({want:,} {cur}).")
            self.tap((bx, more[1] - int(40 * k)), 1.5)
        else:
            want = None
            if more != "open":
                self.tap(more, 1.2)
            pair, end = None, time.time() + 4
            while not pair and time.time() < end:
                pair = self.wall_hammers(self.shot()) if bb else self.upgrade_pair(self.shot())
                if not pair:
                    self.sleep(0.4)
            if bb and pair and cur != "gold" and len(pair) < 2:  # low-level Builder Base walls: gold (or a
                self.back_to_village()                            # Wall Ring) only - not a fault
                return self.log("BB walls: walls at this level only take Builder Gold - elixir waits.")
            if not pair or (cur != "gold" and len(pair) < 2):
                return self.wall_fail("Upgrade More bar's Upgrade buttons not found", self.shot())
            btn = pair[0] if cur == "gold" else pair[1]
            k = f.shape[1] / 1920
            # bar layout: home - Remove Wall, Add +10, Add +1, gold, elixir; Builder Base - Remove Wall, Add Wall, gold..
            remove = (pair[0][0] - int((424 if bb else 631) * k), pair[0][1] + int(12 * k))
            if balance:  # it starts with 1 wall: add walls while the next one is affordable
                unit = self.bar_price(self.shot(), btn)
                add = (pair[0][0] - int(211 * k), pair[0][1] + int(12 * k))
                cost, same = unit, 0
                while unit and cost and cost + unit <= balance and same < 2:  # quick bursts, then re-read the total
                    for _ in range(min((balance - cost) // unit, 20)):     # (taps that fast can drop a few)
                        self.adb.tap(*add)
                        time.sleep(0.15)
                    self.sleep(0.6)
                    new = self.bar_price(self.shot(), btn)
                    same = same + 1 if new == cost else 0  # no more walls of this level to add
                    cost = new
            for _ in range(20):  # home: Upgrade More selects a whole row - drop walls (-1) until it's affordable
                f = self.shot()
                cost = self.bar_price(f, btn)
                if cost is None or balance is None or cost <= balance:
                    break
                self.tap(remove, 0.7)
            self.tap(btn, 1.2)
        ok = self.wait_for("wall_okay_button", 3 if want is None else 1)  # it animates in (slower at 30 FPS)
        frame = self.shot()
        if self.v.find(frame, "goblin_gem_prompt", 0.85):  # 'Hey Chief!' - every builder busy: the goblin wants gems
            self.adb.back()
            self._bank_backoff["builder"] = time.time() + 600
            return self.wall_fail("every builder is busy (the goblin builder asked for gems - declined)", frame)
        if ok:  # 'Upgrade Walls' dialog: check it says Walls + this currency + a price, never gems
            h, w = frame.shape[:2]
            try:
                text = pytesseract.image_to_string(cv2.cvtColor(frame[h * 2 // 5:h * 11 // 20, w // 4:w * 3 // 4],
                                                                cv2.COLOR_BGR2GRAY), timeout=8).lower()
            except Exception:
                text = ""
            price = max((int(x) for x in re.findall(r"\d{4,}", text.replace(" ", "").replace(",", ""))), default=None)
            if "wall" not in text or cur not in text or "gem" in text or price is None:
                return self.wall_fail(f"upgrade dialog didn't check out ({text.strip()[:80]!r})", frame)
        else:  # single wall: the normal upgrade window - the green resource Confirm must show the same price
            ok, shown, end = None, None, time.time() + 6
            while not ok and time.time() < end:  # (the window slides in)
                ok, shown = self.resource_confirm("builder")
                if not ok:
                    self.sleep(0.4)
            if not ok or not want or shown != want:
                return self.wall_fail(f"upgrade window didn't check out (price {shown} vs {want})", self.shot())
            price = want
        if balance is not None and price > balance:
            return self.wall_fail(f"costs {price:,} but storage is {balance:,} - not buying", frame)
        self.tap(ok, self.cfg["bank_post_spend_delay"])
        after = white_number(self.shot(), region) if region else None
        if balance is not None and after is not None and after > balance - price * 0.9:
            self.sleep(1.5)  # the counter animates down; look once more
            after = white_number(self.shot(), region)
        if balance is not None and after is not None and after > balance - price * 0.9:
            return self.wall_fail(f"{cur} didn't drop ({balance:,} -> {after:,}), so it didn't go through",
                                  self.shot())
        unit = getattr(self, "_wall_unit", None) if want is None else price  # Upgrade More buys a whole row
        n = max(1, round(price / unit)) if unit else 1
        self.bump("walls", n)
        self._wall_paid, self._wall_n, self._wall_unit_paid = price, n, unit
        self.log(f"Bought {n} wall upgrade{'s' if n > 1 else ''} for {price:,} {cur}"
                 + (f" ({balance:,} -> {after:,})." if balance is not None and after is not None else "."), "ok")
        return True  # the wall bar left open doesn't block Attack
