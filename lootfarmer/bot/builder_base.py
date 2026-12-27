"""Bot: Builder Base - boat, cart, attacks, upgrades, walls."""
import os
import time

import cv2
import numpy as np

from lootfarmer.config import LOG_DIR, NEW_UI_REGIONS, save_config
from lootfarmer.device import touch_release, zoom_out
from lootfarmer.errors import Abort
from lootfarmer.vision import BB_STARS, SCALE, panel_box, read_counter, troop_bar, white_number


class BuilderBase:
    """Bot: Builder Base - boat, cart, attacks, upgrades, walls."""

    # --- Builder Base ---
    def at_village(self, f):
        return self.find(f, "attack_button") or self.find(f, "bb_attack_button")

    def matches(self, frame, name, conf=0.8):
        """Every place a (small) template shows, e.g. all collector bubbles - at the zoom levels a village is
        seen at (the boat trip leaves the Builder Base a little zoomed out: bubbles ~0.9x)."""
        t = self.v.template(name)
        if t is None:
            return []
        small = cv2.resize(frame, None, fx=SCALE, fy=SCALE, interpolation=cv2.INTER_AREA)
        hits = []
        for z in (1.0, 0.92, 0.85):
            tt = cv2.resize(t[2], None, fx=z, fy=z, interpolation=cv2.INTER_AREA)
            r = cv2.matchTemplate(small, tt, cv2.TM_CCOEFF_NORMED)
            hits += [(r[y, x], int((x + tt.shape[1] / 2) / SCALE), int((y + tt.shape[0] / 2) / SCALE))
                     for y, x in zip(*np.where(r >= conf))]
        out = []
        for _, x, y in sorted(hits, reverse=True):
            if all(abs(x - a) > 30 or abs(y - b) > 30 for a, b in out):
                out.append((x, y))
        return out

    def find_any_zoom(self, frame, name, conf=0.75):
        """Like find(), but also at the smaller/larger sizes things have when the camera is zoomed out/in
        (Clash remembers each village's zoom, so it differs between accounts and PCs)."""
        t = self.v.template(name)
        if t is None:
            return None
        small = cv2.resize(frame, None, fx=SCALE, fy=SCALE, interpolation=cv2.INTER_AREA)
        best = (0, None)
        for z in (1.0, 0.92, 0.85, 0.72, 0.62, 1.15):
            tt = cv2.resize(t[2], None, fx=z, fy=z, interpolation=cv2.INTER_AREA)
            if tt.shape[0] > small.shape[0] or tt.shape[1] > small.shape[1] or min(tt.shape[:2]) < 6:
                continue
            _, v, _, loc = cv2.minMaxLoc(cv2.matchTemplate(small, tt, cv2.TM_CCOEFF_NORMED))
            if v > best[0]:
                best = (v, (int((loc[0] + tt.shape[1] / 2) / SCALE), int((loc[1] + tt.shape[0] / 2) / SCALE)))
        return best[1] if best[0] >= conf else None

    def take_boat(self, to):
        """Home <-> Builder Base: find the boat's sail bubble and tap it. True once the other village shows.
        Where the boat is depends on the village and its level (a big Builder Base has it bottom-right, by the
        Outpost), and the camera may be anywhere after an upgrade - so pan the usual way first, then sweep."""
        want = "bb_attack_button" if to == "builder" else "attack_button"
        L, R, U, D = (600, 500, 1300, 500), (1300, 500, 600, 500), (960, 300, 960, 700), (960, 700, 960, 300)
        usual = [(700, 450, 1300, 250)] * 3 if to == "builder" else [(1300, 300, 800, 600)] * 3
        sweep = usual + [L] * 3 + [U] * 2 + [R] * 5 + [D] * 4 + [L] * 5 + [U] * 2
        if to == "home":
            self.bb_collect()  # collectors + the Elixir Cart before leaving (it moves the camera, so first)
        for _ in range(2):
            boat = self.find_any_zoom(self.shot(), "bb_boat", 0.85)
            if not boat:  # zoomed in (e.g. after an upgrade on the far village): zoom out so the sweep covers the map
                zoom_out(self.adb)
                self.sleep(0.8)
                boat = self.find_any_zoom(self.shot(), "bb_boat", 0.85)
            for mv in sweep:
                if boat:
                    break
                self.adb.swipe(*mv, 450)
                self.sleep(0.9)
                boat = self.find_any_zoom(self.shot(), "bb_boat", 0.85)
            if boat:
                if boat[1] < 200 or boat[0] > 1500 or boat[1] > 800:  # under the resource bars / by the bottom buttons: a tap there opens the bar's
                    # tooltip (which then hides the boat) - drag the map to bring the boat toward the middle
                    self.adb.swipe(960, 540, 960 + (960 - boat[0]) // 2, 540 + (540 - boat[1]) // 2, 600)
                    self.sleep(1.0)
                    boat = self.find_any_zoom(self.shot(), "bb_boat", 0.85) or boat
                self.tap(boat, 2.0)
                if self.wait_for(want, 25, poll=1.0):
                    self.sleep(1.0)
                    return True
            self.back_to_village()
        cv2.imwrite(os.path.join(LOG_DIR, "debug_boat.png"), self.shot())
        return False

    def bb_collect(self):
        """Tap every gold / elixir / gem bubble. One of the elixir bubbles is the Elixir Cart: its window gets Collect."""
        f = self.shot()
        H, W = f.shape[:2]
        # only bubbles in the open middle: one sitting over the edge buttons (Season Pass, Attack, Shop, the
        # resource bars...) would tap that button instead. It gets collected another time.
        safe = lambda p: 0.13 * W < p[0] < 0.87 * W and 0.11 * H < p[1] < 0.76 * H
        cart = False
        for xy in filter(safe, self.matches(f, "bb_elixir_bubble", 0.7) + self.matches(f, "bb_gold_bubble", 0.7)
                         + self.matches(f, "bb_gem_bubble", 0.7)):
            self.tap(xy, 1.0)
            if self.find(self.shot(), "bb_cart_title"):  # that bubble was the cart's
                self.cart_window()
                cart = True
        if not cart and not self.bb_cart():
            self.log("Builder Base: no Elixir Cart to collect (its bubble only shows with elixir in it).")

    def cart_window(self):
        """The Elixir Cart window is open: Collect if the button is green (grey = nothing in it), then close."""
        f = self.shot()
        btn = self.find(f, "bb_cart_collect")
        if btn:
            hsv = cv2.cvtColor(f[btn[1] - 25:btn[1] + 25, btn[0] - 90:btn[0] + 90], cv2.COLOR_BGR2HSV)
            if ((hsv[:, :, 0] > 30) & (hsv[:, :, 0] < 90) & (hsv[:, :, 1] > 120)).mean() > 0.25:
                self.tap(btn, 1.2)
                self.log("Builder Base: collected the Elixir Cart.", "ok")
            else:
                self.log("Builder Base: the Elixir Cart has nothing to collect yet.")
        self.adb.back()
        self.sleep(1.0)

    def bb_cart(self):
        """The Elixir Cart stands by the dock, next to the boat - often off the top of the screen. Bring the dock
        into the middle, then tap the cart (found by its bubble / look / usual spot)."""
        zoom_out(self.adb)
        self.sleep(0.8)
        boat = self.find_any_zoom(self.shot(), "bb_boat", 0.85)
        for _ in range(4):  # the dock is at the top right of the island: look that way (as the boat trip does)
            if boat:
                break
            self.adb.swipe(1300, 300, 800, 600, 450)
            self.sleep(0.9)
            boat = self.find_any_zoom(self.shot(), "bb_boat", 0.85)
        if not boat:  # the boat hides behind the side buttons at the map's edge - but the cart's bubble may show
            f = self.shot()
            for xy in [p for p in self.matches(f, "bb_elixir_bubble", 0.7) if 250 < p[0] < 1650 and 150 < p[1] < 820]:
                self.tap(xy, 1.2)
                if self.find(self.shot(), "bb_cart_title"):
                    return self.cart_window() or True
            return
        if abs(boat[0] - 1150) > 120 or abs(boat[1] - 520) > 120:  # dock into the middle: the cart is beside it
            self.adb.swipe(960, 540, 960 + 1150 - boat[0], 540 + 520 - boat[1], 900)
        self.sleep(1.5)  # the map glides on after a drag
        f = self.shot()
        boat = self.find_any_zoom(f, "bb_boat") or boat
        near = lambda p: (abs(p[0] - boat[0]) < 650 and abs(p[1] - boat[1]) < 450 and 250 < p[0] and 120 < p[1] < 820
                          and (p[0] < 1450 or p[1] > 320))  # ...and clear of the resource bars / buttons
        # where the cart is: its bubble (shows when there's elixir in it - an empty cart has nothing to collect) or
        # its full look. Never a guessed spot: the dock's layout differs by Builder Hall level, and a blind tap can
        # select an obstacle ('Remove').
        spots = sorted(filter(near, self.matches(f, "bb_elixir_bubble", 0.7)),
                       key=lambda p: abs(p[0] - boat[0]) + abs(p[1] - boat[1]))
        spots += list(filter(near, filter(None, [self.find_any_zoom(f, "bb_cart", 0.75)])))
        for xy in spots[:3]:
            self.tap(xy, 1.2)
            if self.find(self.shot(), "bb_cart_title"):
                return self.cart_window() or True

    def bb_bonus(self, name):
        """Collect the 'Star Bonus!' popup if it's showing. True if one was collected just now."""
        f = self.shot()
        if not self.find(f, "bb_bonus_title"):
            return False
        ok = self.find(f, "bb_bonus_okay")
        if ok:
            self.tap(ok, 1.5)
        else:  # never a blind tap: Back closes the popup (the bonus is already credited)
            self.adb.back()
            self.sleep(1.5)
        self.log(f"Star Bonus collected ({name}).", "ok")
        return True

    def bb_clock_boost(self):
        """The Clock Tower's free boost (everything 10x faster for ~30 min, free once per 22h). Its bubble only
        shows when it's ready; only a button that says 'Free Boost!' is pressed - never the gem one."""
        bub = self.find_any_zoom(self.shot(), "bb_clock_bubble", 0.8)
        if not bub:
            return
        self.tap(bub, 1.5)
        free = self.wait_for("bb_free_boost", 3)
        if free:
            self.tap(free, 1.5)
            if self.wait_for("bb_boost_title", 3):
                btn = self.find(self.shot(), "bb_boost_button")
                if btn:
                    self.tap(btn, 1.5)
                    self.log("Builder Base: Clock Tower free boost started (10x speed).", "ok")
        self.back_to_village()

    def bb_stars(self, f):
        """(earned, needed) of today's star bonus from the Builder Base Attack button, or None."""
        return read_counter(f, BB_STARS)

    def bb_attack(self, quick=False):
        """One Builder Base battle: Attack -> Find Now -> drop every card on the open ground at the left ->
        Battle Machine ability -> wait for Return Home. Builder Base bases can't be skipped; loot isn't read."""
        for _ in range(2):  # the first tap only deselects a building that's still selected
            self.tap(self.find(self.shot(), "bb_attack_button") or (125, 955), 1.5)
            find = self.wait_for("bb_find_now", 4)
            if find:
                break
        if not find:
            if self.close_popup(self.shot()):  # the Start Attack window, but 'Attack available in 1m 22s' instead
                if not getattr(self, "_bb_cooling", False):  # of Find Now: wait it out (said once, not every try)
                    self._bb_cooling = True
                    self.log("Builder Base: the next attack isn't available yet (game cooldown) - waiting.")
                self.sleep(30)
                return None
            return self.log("Builder Base: Find Now didn't show.", "warn")
        self._bb_cooling = False
        self.tap(find, 1.0)
        cards, end = [], time.time() + 40
        while not cards and time.time() < end:  # matchmaking, then the battle screen with the troop bar
            self.sleep(1.5)
            cards = [c for c in troop_bar(self.shot()) if c[2] in ("hero", "single", "troop")]
        if not cards:
            return self.log("Builder Base: no battle screen after Find Now.", "warn")
        self.bump("attacks")
        if quick:  # Elixir Farm: one troop down, surrender at once
            one = next((c for c in cards if c[2] != "hero"), cards[0])
            self.bb_deploy([(one[0], one[1], one[2], 1)])
            self.bb_surrender()
        else:
            self.bb_deploy(cards)
            self.log(f"Builder Base: attacking with {len(cards)} cards.", "ok")
        end = time.time() + 420  # up to two stages of 3 min each
        while time.time() < end:  # the battle ends by itself once every troop is down (or the timer runs out)
            self.sleep(6)
            f = self.shot()
            done = self.find(f, "bb_return_home")
            if done:
                self.tap(done, 3.0)
                if not self.bb_home():
                    return None
                if self.mode.startswith("bb_"):  # the session's Builder Base loot / hour: storage after every battle
                    self.sleep(1.5)
                    f = self.shot()
                    self.track_bb(self.account_name(f), self.read_storage(f, village="builder"))
                return True
            # 100% on stage 1 starts stage 2 with extra cards (+ the survivors): drop everything not used up.
            # Tapping an already-deployed card is harmless (the Battle Machine's = its ability).
            self.bb_deploy([c for c in troop_bar(f) if c[2] in ("hero", "single", "troop")])
        self.log("Builder Base: battle didn't finish in time.", "warn")

    def bb_home(self, timeout=15):
        """Wait for the Builder Base village (its Attack button), closing news / event popups that land on it
        after a battle ('Town Hall Cup Finals'...). The button's place, or None."""
        end = time.time() + timeout
        while True:
            f = self.shot()
            hit = self.find(f, "bb_attack_button")
            if hit or time.time() > end:
                return hit
            if not (self.close_popup(f) or self.event_chest(f) or self.hero_journey(f)):
                self.sleep(0.8)

    def bb_surrender(self):
        """Elixir Farm: straight after the one troop - Surrender (End Battle once a star is in), then its Okay."""
        ok = None
        for _ in range(5):  # a tap can land while the troop is still being placed (or zoom is settling): again
            f = self.shot()
            k = f.shape[1] / 1920
            self.tap(self.find(f, "surrender_button") or (int(137 * k), int(750 * k)), 1.0)
            ok = self.wait_for("surrender_confirm_button", 3)
            if ok:
                break
        if not ok:
            cv2.imwrite(os.path.join(LOG_DIR, "debug_bb_surrender.png"), self.shot())
            return self.log("Builder Base: the Surrender dialog didn't show - finishing the battle normally.", "warn")
        self.tap(ok, 2.0)
        self.log("Builder Base: 1 troop placed, surrendered.", "ok")

    def bb_deploy(self, cards):
        # the battle opens zoomed in, where the left edge is inside the base's red border and nothing can be
        # placed: zoom all the way out first (each stage, as long as a troop is waiting), then drop along the open
        # tiles near the map's lower-left edge - outside any layout's border, clear of the Boost buttons
        if any(c[2] != "hero" for c in cards):
            zoom_out(self.adb, times=3)
            touch_release(self.adb)
            self.sleep(0.5)
        a, b = (400, 500), (630, 690)
        for k, (x, y, kind, n) in enumerate(cards):
            self.tap((x, y), self.speed()[1])
            for i in range(n or 1):
                self.adb.tap(*self.along(a, b, (k + i) % len(cards), len(cards)))
            self.sleep(0.2)

    def builder_base(self):
        """Once per account every few hours: boat over, collect (incl. the Elixir Cart), keep the builders and
        Star Lab busy, attack until today's star bonus is complete, collect again, boat back."""
        name = self._last_name
        for _ in range(3):  # just after arriving / switching, popups and the XP bar can hide the name for a moment
            if name and name != "?":
                break
            self.sleep(1.0)
            name = self.account_name(self.shot())
        if time.time() < self._bb_next.get(name, 0):
            return False
        # unreadable name: visit anyway, but only block re-visits briefly (it may be a different account next time)
        self._bb_next[name] = time.time() + (600 if name == "?" else 3600 * self.cfg["bb_visit_hours"])
        self.log(f"Builder Base visit ({name}).", "ok")
        if not self.take_boat("builder"):
            self._bb_next[name] = time.time() + 1800
            self.log("Builder Base: couldn't take the boat - trying again in 30 min (screen: debug_boat.png).", "warn")
            return True
        self.emit("state", f"Builder Base ({name})")
        self.bb_collect()
        self.bb_clock_boost()  # first, while the arrival view shows the whole base (its bubble is on the tower)
        self.bb_session(name, upgrades=True)
        self.take_boat("home")  # collects again first: the session's attacks filled the Elixir Cart
        return True

    def bb_session(self, name, upgrades=True):
        """On the Builder Base: upgrades, attacks until today's Star Bonuses are collected, upgrades again (the loot
        may pay for more). Builder Base attacks only pay out through the Star Bonus - after that, nothing."""
        c = self.cfg
        for rnd in range(2):
            if upgrades:
                self.bb_upgrades()
            if rnd or not (c["bb_attacks_enabled"] or self.mode.startswith("bb_")):
                break
            self.bb_attacks(name)
            self._upgrade_backoff.pop("bb_builder", None)
            self._upgrade_backoff.pop("bb_lab", None)

    def bb_upgrades(self):
        """Keep the Builder Base builders + Star Lab busy: the next target in this account's plan (or wait for it),
        else the most expensive thing affordable. True if any builder / the Star Lab is still free afterwards."""
        free, self._bb_saving = False, None
        for kind in ("bb_builder", "bb_lab"):
            if not self.cfg["bb_builder_upgrades" if kind == "bb_builder" else "bb_lab_upgrades"]:
                continue
            if kind == "bb_lab" and self._bb_saving == "elixir":
                self.log("Star Lab: waiting - the Builder Base plan is saving Builder Elixir for its next upgrade.")
                continue
            for _ in range(3):
                if not self.free_slots(self.shot(), kind):
                    self.maybe_rescan(kind)
                    break
                n = self.stats["upgrades"]
                self.upgrade_from_list(kind)
                if self.stats["upgrades"] == n:
                    free = True  # a slot is free but nothing was bought: saving up for it
                    break
        return free

    def bb_done_today(self, name):
        return self.cfg["bb_bonus_days"].get(name) == time.strftime("%Y-%m-%d")

    def bb_attacks(self, name):
        """Attack until today's Star Bonuses are all collected."""
        last = None
        # Star Bonus: a popup each time the counter fills, several times a day. Once they're used up the counter
        # just rolls over with no popup - then this account is done until tomorrow.
        for _ in range(12):
            if self.bb_done_today(name):
                if not self.mode.startswith("bb_"):
                    self.log("Builder Base: no Star Bonus left today - no attacks.")
                break
            if self.bb_bonus(name):
                last = None  # the counter restarts after a bonus: that's not a 'rolled over without one'
            if not self.bb_home(3):  # still in a battle / its end screen: never press Back here
                done = self.wait_for("bb_return_home", 240, poll=3)
                if done:
                    self.tap(done, 3.0)
                if not self.bb_home():
                    self.log("Builder Base: not back on the village - stopping the attacks.", "warn")
                    break
            f = self.shot()
            st = self.bb_stars(f)
            if not st:  # the counter disappears from the Attack button once today's bonuses are all used
                if name != "?":
                    self.cfg["bb_bonus_days"][name] = time.strftime("%Y-%m-%d")
                    save_config(self.cfg)
                self.log("Builder Base: all of today's Star Bonuses collected - done until tomorrow.", "ok")
                break
            if last and st[0] < last[0]:  # rolled over with no popup: today's bonus was already taken
                if name != "?":
                    self.cfg["bb_bonus_days"][name] = time.strftime("%Y-%m-%d")
                    save_config(self.cfg)
                self.log("Builder Base: star counter rolled over without a bonus - done for today.", "ok")
                break
            last = st
            self.log(f"Builder Base: stars {st[0]}/{st[1]} - attacking.")
            self.bb_attack()

    def track_bb(self, name, s):
        """Builder Base loot this session: what the storages gained since the last read on this account (battles,
        Star Bonuses, the Elixir Cart, collectors) - read after every battle. ponytail: an upgrade bought in
        between hides that stretch's gain."""
        now, n, ups = (s.get("gold"), s.get("elixir")), self.stats["attacks"], self.stats["upgrades"]
        pre = getattr(self, "_bb_pre", None)
        if None in now or "?" in name:
            return  # unreadable: keep the last good read as the baseline
        if not pre or pre[0] != name:
            self._bb_pre = (name, now, n, ups)
            return
        # a drop with nothing bought = a misread (e.g. a lost digit): keep the old baseline, or the read after it
        # would count the 'recovery' as loot
        drop = ups == pre[3] and any(a < b * 0.9 for a, b in zip(now, pre[1]))
        self._bb_drops = getattr(self, "_bb_drops", 0) + 1 if drop else 0
        if drop and self._bb_drops < 2:  # twice in a row: it's real (spent by hand) - take it as the new baseline
            return
        self._bb_pre = (name, now, n, ups)
        gain = [max(0, a - b) for a, b in zip(now, pre[1])]
        if max(gain) > 5_000_000 or not (any(gain) or n > pre[2]):  # more in one go = a misread
            return
        row = self.loot.setdefault(name, [0, 0, 0, 0])
        row[0], row[1], row[3] = row[0] + gain[0], row[1] + gain[1], row[3] + n - pre[2]
        self.emit("loot", {a: list(r) for a, r in self.loot.items()})
        self.add_lifetime(bgold=gain[0], belixir=gain[1], bb_attacks=n - pre[2])
        if any(gain):
            self.log(f"{name}: +{gain[0]:,} Builder Gold, +{gain[1]:,} Builder Elixir")

    def bb_walls(self, name):
        """'BB walls': upgrade Builder Base walls whenever Builder Gold (or Builder Elixir, for walls that take it)
        pays for one; otherwise attack a round to farm more. Stops once every wall is max."""
        f = self.shot()
        store = self.read_storage(f, village="builder")
        bought = False
        if self.free_slots(f, "bb_builder") == 0:
            self.log("BB walls: every Builder Base builder is busy (walls need a free one) - farming a round.")
        else:
            for cur in ("gold", "elixir"):
                bal = store.get(cur)
                if not bal or time.time() < self._bank_backoff.get("bb_" + cur, 0):
                    continue
                if self.buy_wall(cur, bal, "bb_builder"):  # counts + logs it
                    bought = True
                    store = self.read_storage(self.shot(), village="builder")
                elif getattr(self, "_no_wall_rows", False):
                    self.log("BB walls: no walls left to upgrade on the Builder Base - stopping.", "ok")
                    self.stop_evt.set()
                    raise Abort()
                else:  # can't afford one in this resource (or its walls don't take it): farm, look again later
                    self._bank_backoff["bb_" + cur] = time.time() + (600 if cur == "gold" else 3600)
        if bought:
            return  # look again: there may be enough for more
        for _ in range(5):
            self.bb_bonus(name)
            if not self.bb_home(20):
                return
            self.bb_attack()
        self._bank_backoff.pop("bb_gold", None)  # new loot: try again
        self.bb_collect()

    def bb_only(self):
        """'Builder Base only' modes: stay on the Builder Base.
        bb_loot: attack non-stop on this account, claiming the Elixir Cart every 10 attacks.
        bb_farm: builders + Star Lab follow the planner (or upgrade anything, with no plan); attacks for today's
        Star Bonuses, then rounds of 5 attacks + the Elixir Cart, checking the upgrades after each round - it stays
        on the account until its next upgrade is bought, and only moves on (when rotating) once all are busy."""
        f = self.shot()
        name = self.account_name(f)
        self.emit("state", f"Builder Base only ({name})")
        self.track_bb(name, self.read_storage(f, village="builder"))
        self.bb_bonus(name)
        self.bb_collect()
        self.bb_clock_boost()
        if self.mode == "bb_walls":
            return self.bb_walls(name)
        if self.mode in ("bb_loot", "bb_elixir"):  # a plain loop on this account - attack, attack, attack; claim
            n = self.stats["attacks"]  # the Elixir Cart every 10 attacks. No Star Bonus counting, upgrades or
            for _ in range(30):  # switching. (Tries that hit the game's attack cooldown don't count.)
                if self.stats["attacks"] - n >= 10:
                    break
                self.bb_bonus(name)  # a Star Bonus popup can still show up: collect it and carry on
                if not self.bb_home(20):
                    return  # not back on the village: the main loop sorts the screen out
                self.bb_attack(quick=self.mode == "bb_elixir")  # Elixir Farm: troops down, raid ended early
            return  # next round: collect (the cart) + boost, then 10 more
        self.bb_session(name, upgrades=True)
        if not self.bb_done_today(name):
            return  # attacks stopped for another reason (screen, battle): look again
        if getattr(self, "_bb_on_logged", None) != name:
            self._bb_on_logged = name
            self.log(f"Builder Base farm: Star Bonuses done ({name}) - farming on for the next upgrade.")
        # farm in short rounds, checking the upgrades after each: buys the plan's next target the moment it's
        # affordable (or anything, with no plan)
        for _ in range(5):
            if not self.bb_home(20):
                return  # not back on the village: the main loop sorts the screen out
            self.bb_attack()
        self.bb_collect()  # the Elixir Cart (and collectors)
        self._upgrade_backoff.pop("bb_builder", None)
        self._upgrade_backoff.pop("bb_lab", None)
        saving = self.bb_upgrades()
        # next account only once every builder + the Star Lab here is busy - never while saving up for an upgrade
        if not saving and self.cfg["rotate_accounts"] and time.time() >= self._rotate_pause_until:
            self._switch_streak = 0  # there's always more to farm on the Builder Base: never 'all done'
            self.switch_account()

    def reload_if_disconnected(self, frame):
        """'Anyone there? You have been disconnected due to inactivity' -> RELOAD GAME, then wait for it to load."""
        hit = self.find(frame, "reload_game")
        if not hit:
            return False
        self.log("Disconnected for inactivity - reloading the game.", "warn")
        self.tap(hit, 2.0)
        self._launched_at = time.time()  # loading screens next: don't count them as stuck
        for _ in range(30):
            if self.at_village(self.shot()):
                break
            self.sleep(2.0)
        return True

    def storage_total(self, frame):
        """Gold + elixir + dark elixir, for checking an upgrade really took the resources."""
        regions = {**NEW_UI_REGIONS, **self.cfg["ocr_regions"]}
        vals = [white_number(frame, regions[r]) for r in
                ("bank_gold_region", "bank_elixir_region", "bank_dark_region") if r in regions]
        return None if not vals or None in vals else vals

    def back_to_village(self, icon=None):
        """Close windows/lists/dialogs until the plain village shows. Back closes game windows and
        cancels dialogs; the upgrade panel (Back doesn't close it) by its X."""
        for _ in range(6):
            f = self.shot()
            if self.reload_if_disconnected(f):
                continue
            if panel_box(f):  # the upgrade panel, nothing over it
                self.tap(("list", "builder"), 0)
            elif (self.find(f, "wall_okay_button") or self.find(f, "lab_picker_title")
                    or not self.at_village(f)):  # dialogs / game windows (they hide Attack)
                self.adb.back()
            else:
                return
            self.sleep(0.9)

    def scroll_panel(self, box, up=False):
        x0, x1, y0, y1 = box
        cx = (x0 + x1) // 2
        a, b = y1 - 90, max(y0 + 90, y1 - 90 - 540)
        self.adb.swipe(cx, *((b, cx, a) if up else (a, cx, b)), max(900, self.cfg["bank_scroll_duration_ms"]))
        self.sleep(self.cfg["bank_scroll_delay"])
