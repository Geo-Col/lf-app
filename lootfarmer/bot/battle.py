"""Bot: attacking - deploying troops, finishing battles, popups and rewards."""
import os
import random
import time

import cv2
import numpy as np

from lootfarmer.config import DEPLOY_SPEEDS, LOG_DIR, log_file
from lootfarmer.device import PAN_DIRS, fast_taps
from lootfarmer.gamedata import card_deployed, fixed_path, icon_empty, path_point
from lootfarmer.vision import damage_percent, troop_bar, white_number


class Battle:
    """Bot: attacking - deploying troops, finishing battles, popups and rewards."""

    # --- attacking ---
    def attack(self, gold, elixir):
        self._offered = (gold, elixir)  # what the base had: a storage that then barely rises is full
        self._dmg = None  # the damage done (finish_battle): 0% = the troops never got in
        s = getattr(self, "_search", None) or {}
        self._battle = {"t0": s.get("t0"), "time": time.time(), "offered": [gold, elixir], "bases": s.get("bases", []),
                        "search_s": round(time.time() - s["t0"], 1) if s.get("t0") else None, "curve": [],
                        "how": None, "surrender": self.cfg["surrender_damage_threshold"]}
        self._search = None
        loot = f" - gold {gold:,} / elixir {elixir:,}" if gold is not None and elixir is not None else ""
        self.log(f"Attacking{loot}", "ok")
        self.bump("attacks")
        if self.deploy():
            self.finish_battle()

    def deploy(self):
        c = self.cfg
        self._ability_cards = []
        if self._view:  # zoomed out + panned while scouting (normally done by now)
            self._view.join(15)
        elif c.get("deploy_pan", "off") in PAN_DIRS:  # each account/village keeps its own zoom: zoom fully out
            self.prep_view()                        # first, so the pan lands on the same view every time
        self._view = None
        if c.get("deploy_pan", "off") in PAN_DIRS:
            self.check_view()
        self.sleep(0.3)
        path = self.line()
        bar = None
        try:  # what the bot saw + where it will drop: send this file if placement looks wrong
            dbg = self.shot().copy()
            bar = troop_bar(dbg)
            for lp, col in ((path, (0, 210, 255)), (self.line2(), (0, 210, 255)),
                            (fixed_path(c["fixed_points"], "spell_line"), (255, 80, 220))):
                if lp:
                    cv2.polylines(dbg, [np.array(lp, np.int32)], False, col, 6)
            for x, y, kind, n in bar:
                cv2.putText(dbg, f"{kind} {n or ''}", (x - 60, y - 90), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (255, 255, 255), 2)
            cv2.imwrite(os.path.join(LOG_DIR, "debug_deploy.png"), dbg)
        except Exception as e:
            log_file.info(f"debug_deploy.png: {e}")
        if self.auto_deploy(path, bar):
            return True
        # no troop bar: often the game was still / again searching (white clouds) - wait for the screen to settle
        for _ in range(8):
            self.sleep(1.0)
            f = self.shot()
            if self.find(f, "next_button"):  # a base to scout (again): the main loop checks its loot first
                self.log("The game was still searching when the army was due - checking this base's loot again.",
                         "warn")
                self._view = None
                return False
            if troop_bar(f):
                if self.auto_deploy(path):
                    return True
                break
        self.log("Couldn't read the troop bar - no troops deployed (see debug_deploy.png).", "err")
        self._dmg = 0
        return True  # in a battle we can't use: finish_battle surrenders it

    def finish_battle(self):
        c = self.cfg
        start, best, streak, held = time.time(), 0, 0, False
        last_rise = last_read = start  # troops dead/stuck = damage stops rising while we can still read it
        m = self.model() if c["smart_farm"] else None  # Smart farming: leave once looting is slower than average
        abilities = list(getattr(self, "_ability_cards", [])) if c["hero_abilities"] else []
        while time.time() - start < c["battle_max_wait"]:
            if abilities and time.time() - start >= c["hero_ability_delay"]:
                if not fast_taps(self.adb, abilities, 0.05):  # one quick go (a dead hero's card ignores the tap)
                    for xy in abilities:
                        self.adb.tap(*xy)
                        self.sleep(0.25)
                self.log(f"Used {len(abilities)} hero abilities.")
                abilities = []
            frame = self.shot()
            if self.pick_reward(frame):
                continue
            if self.find(frame, "return_home_button"):
                self.log("Battle ended on its own.")
                if getattr(self, "_battle", None):
                    self._battle["how"] = "ended"
                return
            box = c["ocr_regions"].get("damage_percent_region")
            dmg = (damage_percent(frame, box) if box else None)
            if dmg is None or dmg > 100:
                dmg = self.read(frame, "damage_percent_region", min_digits=1, thorough=False)
            if dmg is not None and dmg <= 100 and dmg >= best - 5:  # damage never goes down
                prev, last_read = (last_read, best), time.time()
                if dmg > best:
                    last_rise = last_read
                best = self._dmg = max(best, dmg)
                # where the damage will be by the time a surrender goes through (~1 s: tap, the dialog, Okay) - a
                # big army takes 10% a second near the end, so it's surrendered that much early. A reading far above
                # the last one (a misread) needs a second look first
                rate = min(12.0, max(0.0, (dmg - prev[1]) / max(0.3, last_read - prev[0])))
                thr = c["surrender_damage_threshold"]
                streak = streak + 1 if dmg + rate * 1.0 >= thr else 0
                sure = streak >= c["damage_confirm_count"] or (streak and dmg - prev[1] <= 30)
                self.emit("state", f"In battle - {dmg}% damage")
                bt = getattr(self, "_battle", None)
                if bt is not None:  # damage + loot still on the base, over time: what each surrender % would give
                    regs = c["ocr_regions"]
                    bt["curve"].append([round(time.time() - bt["time"], 1), best,
                                        *(white_number(frame, regs[r]) if regs.get(r) else None
                                          for r in ("loot_gold_region", "loot_elixir_region"))])
                # lots of loot still on the base and still coming in (some taken in the last 10 s): play on
                pts = [q for q in bt["curve"] if q[2] is not None and q[3] is not None] if bt is not None else []
                left = pts[-1][2] + pts[-1][3] if pts else 0
                ago = next((q for q in reversed(pts) if pts[-1][0] - q[0] >= 10), None)
                hold = 0 < c["keep_looting_left"] <= left and (ago is None or ago[2] + ago[3] > left)
                if m and bt is not None:  # smart: the loot of the last 8 s against the average farming rate
                    then = next((q for q in reversed(pts) if pts[-1][0] - q[0] >= 8), None)
                    # (not before the first star, when the win bonus is worth more than ~8 s of farming)
                    sure = False  # (smart: the surrender % isn't used)
                    if then and pts[-1][0] >= 15 and (best >= 50 or m["bonus"] < m["rate"] * 8):
                        now_rate = (then[2] + then[3] - pts[-1][2] - pts[-1][3]) / (pts[-1][0] - then[0])
                        sure = now_rate < m["rate"]
                if sure and hold:
                    sure = False
                    if not held:
                        held = True
                        self.log(f"{dmg}% damage - {left / 1e6:.2f}M loot still on the base and still coming in: "
                                 "playing on.")
                if sure and m and bt is not None:
                    self.log(f"{dmg}% damage - looting {now_rate * 60 / 1e6:.2f}M a minute now, below the "
                             f"{m['rate'] * 60 / 1e6:.2f}M a minute average: surrendering (smart).", "ok")
                    self._surrender_at = self.find(frame, "surrender_button")
                    bt["how"] = "smart"
                    break
                if sure:
                    self.log(f"{dmg}% damage reached - surrendering" + (f" (rising {rate:.0f}% a second: it'd be "
                             f"past {thr:.0f}% by the time it goes through)" if dmg < thr else "") + ".", "ok")
                    self._surrender_at = self.find(frame, "surrender_button")  # tapped at once, no new look
                    if bt:
                        bt["how"] = "surrender"
                    break
            stalled = time.time() - last_rise
            limit = c["damage_stall_seconds"] if best > 0 else max(45, c["damage_stall_seconds"])  # troops still walking in
            if stalled > limit and time.time() - last_read < 3 * c["timer_poll_interval"] + 2:
                self.log(f"Damage stuck at {best}% for {stalled:.0f}s - troops are done, surrendering.", "ok")
                if getattr(self, "_battle", None):
                    self._battle["how"] = "stall"
                break
            # close to the surrender % (or one read already past it): look again straight away - every 2 s there
            # let the battle run on several % past the target before the second read confirmed it
            near = m or streak or best >= c["surrender_damage_threshold"] - 15
            self.sleep(0 if near else c["timer_poll_interval"])
        else:
            self.log(f"{c['battle_max_wait']:.0f}s battle limit - surrendering.")
        quick, self._surrender_at = getattr(self, "_surrender_at", None), None
        if not quick:
            self.pick_reward(self.shot())
        for name in ("surrender_button", "surrender_confirm_button"):
            hit = (quick if name == "surrender_button" else None) or self.wait_for(name, 6, poll=0.2) \
                or c["coords"].get(name)  # (the Okay slides in: look often)
            if not hit:
                self.log(f"Couldn't find '{name}'.", "warn")
                return
            self.tap(hit, 0.8)

    def loading_screen(self, frame):
        """Screens where the only right move is to wait: the black Supercell logo, the Clash loading art, and the
        white clouds between screens ('Searching for opponents...' - Back there would cancel the search)."""
        m = float(frame.mean())
        if m < 30:
            return True
        if m > 165 and float(cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)[:, :, 1].mean()) < 60:
            return True
        return bool(self.v.find(frame, "loading_text", 0.8) or self.v.find(frame, "loading_logo", 0.8)
                    or self.v.find(frame, "live_replay", 0.85))

    def close_popup(self, frame):
        """A window's red X (events, league overview, settings, news...): tap it. Only a bright red one near the
        top right - a dimmed X sits under another layer. True if it tapped."""
        H, W = frame.shape[:2]
        hit = self.find_any_zoom(frame, "popup_close", 0.6)
        if not hit or hit[0] < 0.7 * W or hit[1] > 0.3 * H:
            return False
        c = frame[max(0, hit[1] - 30):hit[1] + 30, max(0, hit[0] - 30):hit[0] + 30].astype(int)
        if ((c[:, :, 2] > 160) & (c[:, :, 2] - c[:, :, 1] > 90) & (c[:, :, 2] - c[:, :, 0] > 90)).mean() < 0.45:
            return False
        self.log("Closing a popup (its X).")
        self.tap(hit, 1.2)
        return True

    def hung_room(self, frame):
        """The piggy-bank reward room the game sometimes hangs on while loading an account (no 'Tap!', ignores
        every tap and Back): after 20 s there, relaunch the game - it then loads fine."""
        if not self.v.find(frame, "stuck_pig_room", 0.85):
            self._pig_since = None
            return False
        self._pig_since = getattr(self, "_pig_since", None) or time.time()
        if time.time() - self._pig_since > 20:
            self._pig_since = None
            self.recover_game("the game hung on the piggy-bank reward room")
        else:
            self.sleep(2.0)
        return True

    def daily_reward(self, frame):
        """The 'Daily Reward!' login calendar: tap today's green Claim, else close it (X, top right)."""
        if not self.v.find(frame, "daily_reward", 0.85):
            return False
        claim = self.v.find(frame, "daily_claim", 0.85)
        if claim:
            self.log("Daily Reward: claiming today's item.", "ok")
            self.tap(claim, 2.0)
        else:
            k = frame.shape[1] / 1920
            self.tap((int(1616 * k), int(150 * k)), 1.5)
        return True

    def event_chest(self, frame):
        """Chest event (after a 'Claim Reward' victory): the chest room - tap the chest until it opens (4 hammer
        taps for a common one), then the reward's Continue. Never Skip: that asks 'Skip Chest opening?' and needs a
        Yes. The room is told by its scenery (Skip only shows sometimes). True if it was showing.
        Snack boxes (the kitchen table, 'Tap!', rolling pins = taps left) open the same way: tapped open, then the
        item's Continue (it goes to the Temporary Storage)."""
        in_room = lambda f: (self.v.find(f, "chest_room", 0.78) or self.v.find(f, "chest_skip", 0.8)
                             or self.v.find(f, "snack_room", 0.8))
        cont = lambda f: self.find(f, "chest_continue") or self.v.find(f, "snack_continue", 0.8)
        hit = cont(frame)
        if hit:
            self.log("Event chest / snack box opened - item claimed.", "ok")
            self.tap(hit, 1.5)
            return True
        if not in_room(frame):
            return False
        for _ in range(14):
            self.tap((960, 600), 0.8)
            f = self.shot()
            hit = cont(f)
            if hit:
                self.log("Event chest / snack box opened - item claimed.", "ok")
                self.tap(hit, 1.5)
                return True
            if not in_room(f):
                return True  # moved on by itself
        return True

    def pick_reward(self, frame):
        """'Pick a Reward!' (shown mid-battle at star milestones) covers Surrender until a card is taken. Take the
        resource card (elixir / gold / dark elixir pile), else the middle one. True if it was showing."""
        if not self.v.find(frame, "pick_reward_title", 0.85):
            return False
        k = frame.shape[1] / 1920
        thumb = None
        if self.cfg.get("reward_recommended", True):
            for i in range(3):  # the cards fade in: a frame from the first moment shows them faint
                thumb = self.v.find(frame, "reward_recommended", 0.85)
                if thumb or i == 2:
                    break
                self.sleep(0.5)
                frame = self.shot()
        if thumb:  # the game's thumbs-up card (during an event: its currency - what the event track needs)
            x = min((578, 964, 1350), key=lambda c: abs(c * k - (thumb[0] - 100 * k)))
            self.tap((int(x * k), int(560 * k)), 1.0)
            self.log("Picked the game's recommended battle reward (the event currency).")
            return True
        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
        best, pick = 1500 * k * k, (int(964 * k), int(560 * k))  # a troop card scores ~300 (its level badge)
        for x in (578, 964, 1350):
            c = hsv[int(440 * k):int(600 * k), int((x - 120) * k):int((x + 120) * k)]
            h, s, v = c[:, :, 0], c[:, :, 1], c[:, :, 2]
            n = (((h >= 135) & (h <= 165) & (s > 120) & (v > 150)).sum()  # elixir
                 + ((h >= 18) & (h <= 32) & (s > 150) & (v > 180)).sum()  # gold
                 + ((h >= 120) & (h <= 170) & (s > 80) & (v >= 40) & (v <= 120)).sum())  # dark elixir
            if n > best:
                best, pick = n, (int(x * k), int(560 * k))
        self.tap(pick, 1.0)
        self.log("Picked a battle reward.")
        return True

    def line(self):
        """The troop drop line: its points (clicked in Setup), or the one spot."""
        return fixed_path(self.cfg["fixed_points"], "deploy_line")

    def line2(self):
        """The optional second troop line (another side of the base): its points, or None."""
        return fixed_path(self.cfg["fixed_points"], "deploy_line_2") or None

    @staticmethod
    def spread(path, k, n):
        """k-th of n spots spread evenly along a drop line (both ends included). A single unit goes a third of the
        way along, not halfway: the middle of a line drawn round a corner is that corner - often the top of the
        screen, under the battle timer, where a tap places nothing."""
        return path_point(path, k / (n - 1) if n > 1 else 0.35)

    def spots(self, path, n):
        """Where n units go along a drop line: evenly spread, or in realism mode at random - one somewhere in each
        n-th of the line (so they never all bunch up), a few pixels off it, from either end. Close to the line: it
        was drawn on open ground, further out may be inside the base's red border."""
        if not self.cfg.get("realism"):
            return [self.spread(path, k, n) for k in range(n)]
        pts = [path_point(path, (k + random.random()) / n) for k in range(n)]
        pts = [(max(5, x + random.randint(-14, 14)), max(5, y + random.randint(-14, 14))) for x, y in pts]
        return pts[::random.choice((1, -1))]

    @staticmethod
    def along(a, b, k, n):
        """k-th of n points spread evenly from a to b (inclusive)."""
        f = k / (n - 1) if n > 1 else 0.5
        return int(a[0] + (b[0] - a[0]) * f), int(a[1] + (b[1] - a[1]) * f)

    def speed(self):
        """(pause between taps, pause after picking a card) for the chosen placing speed."""
        return DEPLOY_SPEEDS.get(self.cfg.get("deploy_speed"), DEPLOY_SPEEDS["Fastest"])

    def drop(self, path, n, card, retry=False):
        """Deploy n of the selected unit as taps spread evenly along a drop line. Never drags: a moving touch
        scrolls the view instead of placing troops. A single spot with hold-to-deploy: a still long-press.
        retry: units the first go missed - slower taps, between the first go's spots (one may not allow troops)."""
        c = self.cfg
        if retry:
            pts = [path_point(path, (k + 0.5) / n if n > 1 else 0.7) for k in range(n)]
            for i in range(0, n, 20):
                self.adb.shell("; sleep 0.1; ".join(f"input tap {x} {y}" for x, y in pts[i:i + 20]),
                               timeout=10 + 2 * len(pts[i:i + 20]))
            return
        a = path[0]
        if len({tuple(q) for q in path}) == 1 and c["hold_deploy"] and n >= 3 and card:
            ms = min(n * c["hold_ms_per_troop"], 8000)
            for _ in range(3):
                self.adb.swipe(a[0], a[1], a[0], a[1], ms)
                if icon_empty(self.shot(), *card):
                    break
            return
        pts = self.spots(path, n)
        gap = self.speed()[0]
        if c.get("realism"):
            gap += random.uniform(0.04, 0.16)  # a different rhythm for every card
        if fast_taps(self.adb, pts, gap):
            return
        gap = max(gap, 0.05)  # `input tap` fallback
        for i in range(0, n, 20):  # one shell call per 20 taps - fast, no round trip per troop
            chunk = pts[i:i + 20]
            self.adb.shell(f"; sleep {gap}; ".join(f"input tap {x} {y}" for x, y in chunk), timeout=10 + len(chunk))

    def auto_deploy(self, path, cards=None):
        """Read this account's troop bar and deploy it: spells first (if enabled), then every troop card (all of
        it), then every hero / siege machine / pet (one tap each)."""
        cards = cards or troop_bar(self.shot())  # the deploy's debug read, when there was one
        troops = [cd for cd in cards if cd[2] == "troop" and cd[3]]
        spells = [cd for cd in cards if cd[2] == "spell" and cd[3]] if self.cfg["deploy_spells"] else []
        singles = [cd for cd in cards if cd[2] in ("hero", "single")]
        if not troops and not singles and not spells:
            return False
        # spells: their own line if set, else around the middle of the troop line
        spl = fixed_path(self.cfg["fixed_points"], "spell_line") or [path_point(path, 0.33), path_point(path, 0.67)]
        for x, y, _, n in spells:  # spells FIRST, as taps spread along their line (a hold doesn't cast them)
            self.tap((x, y), self.speed()[1])
            self.drop(spl, n, None)
        delay = self.speed()[1]
        lines = [path] + ([self.line2()] if self.line2() else [])  # a second line: half of each troop there
        for x, y, _, n in troops:  # every troop on the saved line(s) - the camera pans to the same spot each battle
            self.tap((x, y), delay)
            if len(lines) == 1:
                self.drop(path, n, (x, y))
                continue
            first = (n + 1) // 2
            for lp, m in zip(lines, (first, n - first)):
                if m:  # (no hold-until-empty check: the card has to keep some for the other line)
                    self.drop(lp, m, None)
        if self.cfg.get("realism"):
            random.shuffle(singles)
        per = -(-len(singles) // len(lines))  # heroes / siege take turns between the lines, spread along each
        where = [self.spots(lp, per) for lp in lines]
        for k, (x, y, _, _) in enumerate(singles):
            spot = where[k % len(lines)][k // len(lines)]
            if not fast_taps(self.adb, [(x, y)]) or not fast_taps(self.adb, [spot]):
                self.tap((x, y), delay)
                self.adb.tap(*spot)
            self.sleep(random.uniform(0.15, 0.6) if self.cfg.get("realism") else 0.1)
        # the bar again: anything still on it goes down - taps the game dropped, a spot on the line it doesn't
        # allow, or cards that didn't fit on the screen (a big army's bar scrolls: dragged along to show the rest)
        scrolled, tapped = False, []
        for _ in range(4):
            self.sleep(0.8)
            f = self.shot()
            bar = troop_bar(f)
            left = [cd for cd in bar if cd[3] and (cd[2] == "troop" or cd[2] == "spell" and self.cfg["deploy_spells"])]
            idle = [cd for cd in bar if cd[2] in ("hero", "single") and not card_deployed(f, cd[0])
                    and all(abs(cd[0] - t) > 20 for t in tapped)]  # once each (a Builder Base card has no bar)
            if left or idle:
                self.log("Still on the bar after deploying: " + ", ".join(
                    [f"{cd[2]} x{cd[3]}" for cd in left] + [cd[2] for cd in idle]) + " - placing them now.", "warn")
            for i, (x, y, kind, n) in enumerate(left):
                self.tap((x, y), max(delay, 0.2))
                self.drop(spl if kind == "spell" else lines[i % len(lines)], n, (x, y), retry=True)
            for x, y, kind, _ in idle:
                tapped.append(x)
                self.tap((x, y), max(delay, 0.2))
                self.adb.tap(*path_point(path, 0.5))
                self.sleep(0.2)
            full = bar and "empty" not in [cd[2] for cd in bar] and max(cd[0] for cd in bar) > f.shape[1] * 0.85
            if not left and not idle:
                if scrolled or not full:
                    break
                k = f.shape[1] / 1920  # every slot filled up to the edge: the bar scrolls - show its other end
                self.adb.swipe(int(1750 * k), int(975 * k), int(250 * k), int(975 * k), 600)
                scrolled = True
        if scrolled:  # the hero cards moved with the bar: their abilities are tapped where they are now
            f = self.shot()
            self._ability_cards = [(x, y) for x, y, kind, _ in troop_bar(f) if kind == "hero" and card_deployed(f, x)]
        # tapping a deployed hero's card = its ability. Never the Clan Castle's: a siege machine's card would
        # break it open early
        if not scrolled:
            self._ability_cards = [(x, y) for x, y, kind, _ in singles if kind == "hero"]
        self.log(f"Auto-deployed {sum(cd[3] for cd in troops)} troops ({len(troops)} types), "
                 f"{len(singles)} heroes/siege" + (f", {len(spells)} spell types." if spells else "."))
        return True
