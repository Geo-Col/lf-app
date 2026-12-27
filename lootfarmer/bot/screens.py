"""Bot: reading screens - account names, loot, home/menu/scout handlers, Groq rescue."""
import difflib
import json
import os
import re
import threading
import time

import cv2
import numpy as np

from lootfarmer.config import ATTACK_LOG, LOG_DIR, STATE_LABELS, STATES, log_file, pytesseract, save_config
from lootfarmer.device import PAN_DIRS, pan_view, touch_release, zoom_out
from lootfarmer.errors import Abort
from lootfarmer.gamedata import farm_model, load_attacks, settings_tag, smart_text
from lootfarmer.vision import (
    GROQ_BLOCKED, GROQ_SCREENS, GROQ_W, LOOT_PROMPT, MONEY, RESCUE_PROMPT, STORAGE_PROMPT, _groq, as_int,
    digit_glyphs, groq_ask, like, ocr_number, panel_box, safe_button, screen_text, small_print, text_state, top_bar,
    troop_bar, white_number, WAYS_OUT)


class Screens:
    """Bot: reading screens - account names, loot, home/menu/scout handlers, Groq rescue."""

    # --- screen handlers ---
    def account_name(self, frame):
        """Player name at the top-left of the home screen (e.g. 'GeoCol3'), snapped to names already seen."""
        k = frame.shape[1] / 1920
        c = frame[int(78 * k):int(124 * k), int(180 * k):int(600 * k)]  # next to the Town Hall picture
        hsv = cv2.cvtColor(c, cv2.COLOR_BGR2HSV)
        raw = ((hsv[:, :, 2] > 170) & (hsv[:, :, 1] < 60)).astype(np.uint8)
        n, lab, st, _ = cv2.connectedComponentsWithStats(raw, 8)
        # letters: 8-24px tall, not touching the crop edge, sitting on one baseline. Decorations behind the name
        # (cakes, statues, snow) are taller / elsewhere - picking by 'tallest shape' dropped the lower-case letters.
        cand = [i for i in range(1, n) if 10 * k <= st[i, 3] <= 40 * k and st[i, 2] <= 40 * k
                and st[i, 1] > 0 and st[i, 1] + st[i, 3] < c.shape[0]]
        base = np.median([st[i, 1] + st[i, 3] for i in cand]) if cand else 0
        on_line = [i for i in cand if abs(st[i, 1] + st[i, 3] - base) <= 3 * k]
        top = min((st[i, 1] for i in on_line), default=0)
        # + letters with a tail below the line (p, g, y, q, j): they start inside the line, end a little lower
        keep = [i for i in cand if i in on_line or (top - 3 * k <= st[i, 1] <= base - 4 * k
                                                    and 0 < st[i, 1] + st[i, 3] - base <= 12 * k)]
        if keep:  # one word: drop shapes far to the right of the name (a gap wider than two letters)
            keep.sort(key=lambda i: st[i, 0])
            word = [keep[0]]
            for i in keep[1:]:
                if st[i, 0] - (st[word[-1], 0] + st[word[-1], 2]) > 30 * k:
                    break
                word.append(i)
            keep = word
        m = cv2.resize(np.isin(lab, keep).astype(np.uint8) * 255, None, fx=3, fy=3)
        try:
            words = pytesseract.image_to_string(cv2.copyMakeBorder(255 - m, 20, 20, 20, 20, cv2.BORDER_CONSTANT,
                                                                   value=255), config="--psm 7", timeout=5).split()
        except Exception:
            words = []
        name = words[0] if words else ""
        # the trailing number tells GeoCol / GeoCol2 / GeoCol3 apart, and Tesseract misses it in the new font: read
        # it with the game's own digit shapes instead (exact), and count the letters before it as a cross-check
        glyphs, tail = digit_glyphs(), ""
        for i in reversed(keep if glyphs is not None else []):
            x, y, w, h = st[i, :4]
            g = cv2.resize((lab[y:y + h, x:x + w] == i).astype(np.float32), (20, 28), interpolation=cv2.INTER_AREA)
            dist = [float(np.abs(g - glyphs[d]).mean()) for d in range(10)]
            if min(dist) > 0.12 or h < 0.85 * max(st[j, 3] for j in keep):  # letters / lower-case: stop
                break
            tail = str(dist.index(min(dist))) + tail
        letters = len(keep) - len(tail)
        same = [n for n in self._names if re.sub(r"\D", "", n) == tail and abs(len(re.sub(r"\d", "", n)) - letters) <= 1]
        digits = re.sub(r"\D", "", name)  # GeoCol2 vs GeoCol3 are different accounts: never snap across digits
        if len(same) == 1 and keep and difflib.SequenceMatcher(None, re.sub(r"\d", "", name.lower()),
                                                               re.sub(r"\d", "", same[0].lower())).ratio() >= 0.5:
            name, digits = same[0], tail  # one known account fits the shapes AND the letters roughly agree
        near = difflib.get_close_matches(name, [n for n in self._names if re.sub(r"\D", "", n) == digits], 1, 0.7)
        if near:
            self._last_name = near[0]
        elif len(name) >= 3:
            self._names.append(name)
            self._last_name = name
        key = getattr(self, "_sc_key", None)
        if key and self._last_name and key.startswith(self._last_name + " ("):
            self._last_name = key  # one of two accounts sharing an in-game name
        # unreadable (e.g. the XP bar animating over it just after a battle): the account hasn't changed
        return self._last_name or "?"

    def track_loot(self, frame, storage):
        """Credit the storage gained since just before the last attack to this account."""
        k = frame.shape[1] / 1920
        dark = white_number(frame, self.cfg["ocr_regions"].get(
            "bank_dark_region", tuple(int(v * k) for v in (1560, 225, 1830, 300))))
        now = (storage.get("gold"), storage.get("elixir"), dark)
        name = self.account_name(frame)
        pre, self._pre = self._pre, None
        if getattr(self, "_battle", None) is None:  # left for an attack that never happened (a popup, a box):
            pre = None                              # nothing was looted - no gain to credit
        if pre and pre[0] == name and None not in now[:2] and None not in pre[1][:2] \
                and any(n < p * 0.9 for n, p in zip(now[:2], pre[1][:2])):
            # a storage never drops in an attack: a counter still rolling up after the battle ('44') - look again
            self.sleep(1.2)
            f = self.shot()
            storage = self.read_storage(f)
            now = (storage.get("gold"), storage.get("elixir"), white_number(f, self.cfg["ocr_regions"].get(
                "bank_dark_region", tuple(int(v * k) for v in (1560, 225, 1830, 300)))))
        if pre and pre[0] == name and None not in now[:2] and None not in pre[1][:2]:
            gain = [max(0, (n or 0) - (p or 0)) if n is not None and p is not None else 0 for n, p in zip(now, pre[1])]
            self.note_full(name, gain, now)
            self.record_attack(name, gain)
            if any(gain) and max(gain) <= 20_000_000:  # sanity: no single attack brings more
                row = self.loot.setdefault(name, [0, 0, 0, 0])
                for i, g in enumerate(gain):
                    row[i] += g
                row[3] += 1
                self.emit("loot", {a: list(r) for a, r in self.loot.items()})
                self.add_lifetime(gold=gain[0], elixir=gain[1], dark=gain[2], attacks=1)
                self.log(f"{name}: +{gain[0]:,} gold, +{gain[1]:,} elixir, +{gain[2]:,} dark")
        self._cur = (name, now)
        return storage

    def record_attack(self, name, gain):
        """One line in attack_log.jsonl per home attack - what Smart farming learns from."""
        bt, self._battle = getattr(self, "_battle", None), None
        if not bt or not bt["curve"] or None in bt["offered"]:
            return
        rec = dict(bt, account=name, gain=gain, home=round(time.time(), 1))
        try:
            with open(ATTACK_LOG, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec) + "\n")
        except OSError as e:
            return log_file.warning(f"attack log: {e}")
        self._model = None  # the next look includes this attack
        m = self.model()
        if m and self.cfg["smart_farm"]:
            self.emit("smart", smart_text(m))

    def model(self):
        """farm_model() of this account's attacks (all accounts' while it has under 5 of its own), going by the
        bases seen in this search too. The attacks are only read again after an attack or on another account."""
        full = tuple(self.__dict__.get("_part", {}).get(self._last_name or "?", (False, False))[:2])
        if getattr(self, "_model", None) is None or self._model_for != self._last_name:
            self._model_for = self._last_name
            recs = load_attacks()[-400:]
            mine = [r for r in recs if r.get("account") == (self._last_name or "?")]
            self._model = mine if len(mine) >= 5 else recs
        return farm_model(self._model, full, (getattr(self, "_search", None) or {}).get("bases", ()))

    def add_lifetime(self, **gain):
        """Loot farmed, ever (kept in config.json): the dashboard's Lifetime loot card."""
        lt = self.cfg.setdefault("lifetime_loot", {"since": time.strftime("%d %b %Y")})
        for k, v in gain.items():
            lt[k] = lt.get(k, 0) + max(0, int(v or 0))
        save_config(self.cfg)
        self.emit("lifetime", dict(lt))

    def note_full(self, name, gain, now):
        """After an attack: a storage that barely rose (under 5% of the loot the base had) is full. Only real attacks
        count (troops got in - not a search given up, nor 0% damage), each storage must stay unchanged after 2
        such attacks (an early read while the loot still counts up proves nothing) and stays full until it rises
        again, so a base short of gold can still prove elixir. Full = gold, elixir AND dark elixir (dark only
        when it can be read)."""
        offered, self._offered = getattr(self, "_offered", None), None
        dmg, self._dmg = getattr(self, "_dmg", None), None
        if offered is None or (dmg is not None and dmg < 10):
            return  # no attack since the last look, or the troops never got in: no loot either way
        seen = self.__dict__.setdefault("_full_n", {}).setdefault(name, [0, 0, 0])
        for i, (g, offer) in enumerate(zip(gain, (*offered, None))):
            if i == 2 and now[2] is None:
                continue
            if g > (200 if i == 2 else max(1000, (offer or 0) // 20)):  # rose by 5%+ of what the base had
                seen[i] = 0
            elif offer is None or offer >= 50_000:  # (a base with almost none of it proves nothing)
                seen[i] += 1
        same = [seen[0] >= 2, seen[1] >= 2, seen[2] >= 2 or now[2] is None]
        full = self.__dict__.setdefault("_full", {})
        full[name] = all(same)
        if full[name]:
            self.log(f"{name}: gold, elixir and dark elixir barely rose after 2 attacks - storages are full.",
                     "ok")
        elif self.__dict__.setdefault("_part", {}).get(name) != same:
            self._part[name] = same  # (said once per change - not after every attack)
            if any(same):
                self.log(f"{name}: {', '.join(c for c, s in zip(('gold', 'elixir', 'dark elixir'), same) if s)} "
                         "full - farming on until all three are.")

    def storages_full(self, name):
        return self.__dict__.get("_full", {}).get(name, False)

    def attack_now(self):
        self._search = {"t0": time.time(), "bases": []}  # every base looked at from here to the attack
        self._pre = self._cur  # storage right before this attack
        self.tap(self.hits["attack_button"])

    def open_settings(self, delay=2.0):
        """Settings now lives in the profile window: the player card (top-left) -> its Settings tab."""
        for _ in range(3):  # popups (Hero Journey, chests) can sit over the village and eat the tap
            f = self.shot()
            if self.at_village(f) or not (self.hero_journey(f) or self.event_chest(f) or self.daily_reward(f) or self.close_popup(f)):
                break
        k = self.shot().shape[1] / 1920
        self.tap((int(90 * k), int(120 * k)), 1.8)
        self.tutorial(self.shot())  # first time: 'Settings has moved to the Profile Menu'
        self.tap((int(1518 * k), int(90 * k)), delay)
        if not self.find(self.shot(), "switch_account_button"):  # the profile window was slow: its tab once more
            self.tap((int(1518 * k), int(90 * k)), delay)

    def open_account_list(self):
        """Profile -> Settings -> the blue switch-account button -> the Supercell ID list. Up to 3 tries from the
        village: just after an account has loaded, a late popup or a slow window can eat a tap. Returns (opened,
        the player tag read in Settings on the way); a failure leaves its screen in debug_switch.png."""
        tag = None
        for i in range(3):
            if i:
                self.back_to_village()
                self.sleep(1.5)
            self.open_settings()
            sw = self.wait_for("switch_account_button", 5)
            if not sw:
                continue
            tag = settings_tag(self.shot()) or tag
            self.tap(sw, 2.5)
            if self.wait_for("supercell_id_header", 6):
                return True, tag
        cv2.imwrite(os.path.join(LOG_DIR, "debug_switch.png"), self.shot())
        return False, tag

    def tutorial(self, frame):
        """The game's one-off tutorials after the redesign (the Builder Menu, 'Settings has moved'...): the guide
        talks, sometimes with an arrow at a button. Follow the arrow (only ever Build), else tap a blank spot -
        never a button. Events' intros (the Craft Event's hooded smith: 'Greetings Chief!...') too.
        True if one was showing."""
        k = frame.shape[1] / 1920
        bubble = frame[int(545 * k):int(690 * k), int(500 * k):int(920 * k)]  # the guide's white speech bubble
        above = frame[int(440 * k):int(500 * k), int(500 * k):int(920 * k)]   # (same spot whatever the pose)
        talking = (bubble.min(axis=2) > 225).mean() > 0.5 and (above.min(axis=2) > 225).mean() < 0.3  # not clouds
        if not (talking or self.v.find(frame, "tutorial_guide", 0.85) or self.v.find(frame, "event_guide", 0.85)):
            return False
        k = frame.shape[1] / 1920
        if self.v.find(frame, "tutorial_arrow_build", 0.85):
            self.log("Game tutorial: opening the new Builder Menu as it asks.")
            self.tap((int(1794 * k), int(960 * k)), 2.0)
        else:
            self.log("Game tutorial: tapping on.")
            self.tap((int(700 * k), int(600 * k)), 1.5)
        return True

    def ambiguous(self):
        """True while the top-left name is one that two accounts share ('GeoCol2' and 'GeoCol2 (GeoCol2)') and
        nothing yet says which of them this is - e.g. after switching accounts by hand."""
        n = self._last_name
        return bool(n) and " (" not in n and n != getattr(self, "_tag_ok", None) and any(k.startswith(n + " (") for k in self.cfg.get("scans") or {})

    def read_accounts(self):
        """Open the Supercell ID list just to note the accounts on it (for the phone view's picker), then close it."""
        self.back_to_village()
        if self.open_account_list()[0]:
            rows = self.all_accounts()
            self.log(f"Accounts on this device: {', '.join(r['sc'] for r in rows)}.", "ok")
        else:
            self.log("Couldn't open the Supercell ID list (screen: debug_switch.png).", "warn")
        self.back_to_village()
        if not self.at_village(self.shot()):  # the Supercell ID panel can need a couple of Backs
            for _ in range(3):
                self.adb.back()
                self.sleep(1.2)
                if self.at_village(self.shot()):
                    break

    def phone_switch(self):
        """An account picked on the phone view: switch now (we're on a village). True if one was waiting."""
        sc, self.switch_req = getattr(self, "switch_req", None), None
        if not sc:
            if getattr(self, "list_req", False):
                self.list_req = False
                self.read_accounts()
                return True
            if getattr(self, "scan_req", False):
                self.scan_req = False
                try:
                    self.log(f"Upgrade planner: {self.scan_now()[0]} scanned.", "ok")
                except RuntimeError as e:
                    self.log(f"Upgrade scan failed: {e}", "warn")
                return True
            return False
        self.list_req = False  # the switch reads the list anyway
        self.log(f"Phone: switching to {sc}.", "ok")
        self.switch_account(target=sc)
        return True

    def hero_journey(self, frame):
        """'Hero Journey - Challenge Progress Completed! Claim!' over the village (it covers the Build panel):
        claim the free reward. True if it was showing."""
        hit = self.v.find(frame, "hero_journey", 0.85)
        if not hit:
            return False
        k = frame.shape[1] / 1920
        self.log("Claiming a completed Hero Journey challenge.")
        self.tap((hit[0] + int(78 * k), hit[1] + int(168 * k)), 2.5)
        return True

    def on_home(self, frame, prev):
        self.game_relaunches = 0
        self._view = None
        if self.hero_journey(frame):
            return
        if self.phone_switch():
            return
        self.account_name(frame)
        if self.ambiguous() and self.mode != "loot" and time.time() >= getattr(self, "_amb_try", 0):
            self._amb_try = time.time() + 600  # the export's player tag says which one (then account_name knows)
            if self.scan_export():
                return
        storage = self.track_loot(frame, self.read_storage(frame))
        if getattr(self, "_need_wall_scan", False) and self.mode != "loot_rotate":
            self._need_wall_scan = False
            if self.scan_export():  # the dashboard's Walls card needs this account's walls
                return
        if self.mode == "loot_rotate":  # Attack & Switch: farm this account until its storages are full, then
            name = self._last_name or "?"  # the next account; when every account is full, stop
            if self.storages_full(name):
                self.log(f"{name}: all storages are full - switching to the next account in the rotation.", "ok")
                label = getattr(self, "_cur_sc", None)
                if not label:  # started on this account: find its list entry by its in-game name
                    hits = [x["sc"] for x in self.cfg.get("sc_accounts") or []
                            if self.same_game_name(x.get("game") or "", re.sub(r" \(.*\)$", "", name))]
                    label = hits[0] if len(hits) == 1 else name
                self._full_done = getattr(self, "_full_done", set()) | {label}
                if self._n_accounts and len(self._full_done & getattr(self, "_rot_labels", self._full_done)) \
                        >= self._n_accounts:
                    self.log("Every account's storages are full - nothing left to farm. Stopping.", "ok")
                    self.stop_evt.set()
                    raise Abort()
                if self.switch_account(full_rotation=True):
                    return
            return self.attack_now()
        if self.mode == "loot":  # Loot only: no upgrades, walls or account switching - just attack
            return self.attack_now()
        if self.mode.startswith("bb_"):  # Builder Base only: never stays home
            if not self.take_boat("builder"):
                self.log("Builder Base only: couldn't find the boat - trying again in 2 min.", "warn")
                self.sleep(120)
            return
        if self.mode == "walls":  # Walls only: farm, and every time the next wall level is affordable, buy it
            price = self.wall_price()
            if price is None and self.maybe_rescan("builder", hours=1):  # no wall data for this account yet
                return
            price = self.wall_price()
            if price == 0:
                self.log("Every wall is max for this Town Hall - nothing left to buy. Stopping.", "ok")
                self.stop_evt.set()
                raise Abort()
            # every trip into the builder list costs ~30 s: each storage farms up to the trigger (25M by default),
            # then is spent on walls until it can't pay for another - gold and elixir each on their own, so one
            # never sits full (wasting loot) waiting for the other
            trig = int(self.cfg.get("walls_trigger") or 25000000)
            have = {"gold": storage.get("gold") or 0, "elixir": storage.get("elixir") or 0}
            drain = self.__dict__.setdefault("_walls_drain", {}).setdefault(self._last_name or "?", set())
            need = int((price or 1) * getattr(self, "_wall_factor", 1))  # (with today's discount)
            for c in ("gold", "elixir"):
                if storage.get(c) is None:  # unreadable this time (a popup over the counter): no news either way
                    continue
                if c not in drain and have[c] >= trig:
                    drain.add(c)
                    self.log(f"Walls: {c} is at {have[c]:,} - buying walls with it until it's spent.", "ok")
                elif c in drain and have[c] < need:
                    drain.discard(c)
                    self.log(f"Walls: {c} spent - farming it up again.", "ok")
            if drain and self.spend_bank(storage, {c: need if c in drain else 10 ** 12 for c in ("gold", "elixir")}):
                return
            if getattr(self, "_no_wall_rows", False):  # the builder list has no Wall row left
                self.log("Every wall on this account is max - nothing left to buy. Stopping.", "ok")
                self.stop_evt.set()
                raise Abort()
            return self.attack_now()
        for kind in ("builder", "lab", "pets"):
            sv = self._saving_home if kind == "builder" else None
            have = {"gold": storage.get("gold"), "elixir": storage.get("elixir"), "dark": self._cur[1][2]}
            if sv and sv[0] == self._last_name and (have.get(sv[2]) or 0) >= sv[1]:
                self._upgrade_backoff[kind] = 0  # the plan's target is affordable now: go and buy it
            if self.cfg[f"{kind}_upgrades_enabled"] and time.time() >= self._upgrade_backoff.get(kind, 0):
                if sv and sv[0] == self._last_name and time.time() < sv[3] and have.get(sv[2]) is not None \
                        and have[sv[2]] < sv[1]:
                    continue  # still short of the plan's next target: no need to open the list
                if self.free_slots(frame, kind) == 0:
                    if kind == "builder":
                        self._saving_home = None  # every builder busy: nothing to save up for right now
                    if self.maybe_rescan(kind):  # all busy: still refresh the planner's view now and then
                        return
                    continue  # all busy: no need to open the list
                self.upgrade_from_list(kind)
                return  # screen changed; look again
        if self.cfg["bank_spend_enabled"] and self.spend_bank(storage):
            return  # screen changed while buying; look again
        if self.cfg["builder_base_enabled"] and (self._saving_home or (None,))[0] != self._last_name \
                and self.builder_base():
            return  # back home; look again (one side at a time: not while saving up for a home target)
        if self.account_done(frame) and self.switch_account():
            return
        self.attack_now()

    def on_menu(self, frame, prev):
        if self.mode.startswith("bb_"):  # Builder Base only: never start a home-village attack - back out
            return self.back_to_village()
        self.tap(self.hits["find_match_button"], self.cfg["matchmaking_settle_delay"])

    def on_army(self, frame, prev):
        if self.mode.startswith("bb_"):
            return self.back_to_village()
        self.tap(self.hits["confirm_attack_button"], self.cfg["matchmaking_settle_delay"])

    def on_bbend(self, frame, prev):
        self.tap(self.hits["bb_return_home"], 3.0)

    def on_bbhome(self, frame, prev):
        """On the Builder Base outside a visit (a restart, a crash, a stray boat tap): collect and sail home."""
        if self.phone_switch():
            return
        if self.mode.startswith("bb_"):
            return self.bb_only()
        self.bb_bonus(self._last_name or "?")
        if not self.take_boat("home"):  # collects (cart too) first
            self.log("On the Builder Base and couldn't take the boat home - relaunching the game.", "warn")
            self.recover_game("stuck on the Builder Base")

    def on_end(self, frame, prev):
        self.tap(self.hits["return_home_button"], self.cfg["return_home_delay"])

    def on_battle(self, frame, prev):
        # A fresh base shows 'End Battle' a moment before 'Next' appears: give it a few seconds to be scouting -
        # also with only heroes on the bar (troops/spells still training), which used to pass for a running battle
        nxt = self.wait_for("next_button", 3, poll=0.5)
        if nxt:
            self.hits["next_button"] = nxt
            return self.on_scout(self.shot(), "BATTLE")
        left = [c for c in troop_bar(frame) if c[3] and (c[2] == "troop" or c[2] == "spell" and self.cfg["deploy_spells"])]
        if left:
            # the scouting timer ran out before we deployed: the battle started with our army unused
            self.log(f"Battle running with {len(left)} unused troop/spell cards - deploying now.", "warn")
            return self.attack(None, None)
        self.log("Found a battle in progress - watching damage.")
        self.finish_battle()

    def prep_view(self):
        """Zoom fully out (two pinches reach the limit from any zoom), lift every finger, drag the camera into the
        deploy corner."""
        zoom_out(self.adb, times=2)
        touch_release(self.adb)
        pan_view(self.adb, self.cfg["deploy_pan"])

    def reset_home_view(self):
        """Selecting a wall (builder list -> Wall row) zooms the camera right in on it, and the next battle then
        starts from that zoom. After every wall trip: close the list if it's open, let the camera glide settle,
        zoom fully out again and lift every finger."""
        try:
            f = self.shot()
            if panel_box(f):
                self.tap(top_bar(f, "builder")[0], 1.0)
            self.sleep(1.0)
            zoom_out(self.adb, times=3)
            touch_release(self.adb)
            self.sleep(0.4)
        except Exception as e:
            log_file.info(f"home view reset: {e}")

    def check_view(self):
        """Right before deploying: is the camera really in the corner? One more pan tells - in the corner nothing
        moves. If the view moved, the game had reset the camera after the background zoom + pan (a base still
        loading): zoom + pan again until a pan no longer moves it. Saved drop lines only fit that exact view."""
        part = lambda f: cv2.cvtColor(f[150:800:4, 300:1600:4], cv2.COLOR_BGR2GRAY).astype(np.int16)
        for i in range(3):
            touch_release(self.adb)
            before = self.adb.screenshot()
            pan_view(self.adb, self.cfg["deploy_pan"])
            time.sleep(0.5)
            after = self.adb.screenshot()
            if before.shape != after.shape or float(np.abs(part(before) - part(after)).mean()) <= 6:
                return  # nothing moved: in the corner
            log_file.info("view check: the camera wasn't in the deploy corner - zooming out + panning again")
            if i == 0:
                self.log("The camera had moved off the drop corner - setting it again before deploying.", "warn")
            zoom_out(self.adb, times=2)

    def start_view(self):
        """Zoom fully out + pan to the drop corner in the background while the loot is read, so the deploy can
        start straight away (it took ~6 s at deploy time). The adb shell is locked: a Next tap simply waits."""
        if self._view is None and self.cfg.get("deploy_pan", "off") in PAN_DIRS:
            def work():
                try:
                    self.prep_view()
                except Exception as e:
                    log_file.info(f"view prep: {e}")
            self._view = threading.Thread(target=work, daemon=True)
            self._view.start()

    def on_scout(self, frame, prev):
        c = self.cfg
        if self.mode.startswith("bb_"):  # Builder Base only: leave a home search (End Battle before deploying is free)
            hit = self.find(frame, "surrender_button")
            return self.tap(hit, 3.0) if hit else self.back_to_village()
        self.start_view()
        if c["loot_force_attack"]:
            return self.attack(None, None)
        if prev != "SCOUT":  # loot numbers count up as the base loads
            self.sleep(c["loot_settle_delay"])
            frame = self.shot()
            if not (self.find(frame, "next_button") or self.hits.get("next_button")):
                return
        gold, elixir = self.read_loot(frame)
        if gold is None or elixir is None:  # one retry on a fresh frame
            self.sleep(0.8)
            gold, elixir = self.read_loot(self.shot())
        self.emit("base", (gold, elixir))
        if gold is not None and elixir is not None and getattr(self, "_search", None):
            self._search["bases"].append([gold, elixir])
        if gold is None or elixir is None:
            self._unreadable += 1
            if self._unreadable >= 5:
                self.log("Can't read loot on 5 bases in a row - attacking anyway so Next doesn't burn "
                         "gold. Re-capture the loot regions in Setup.", "warn")
                self._unreadable = 0
                return self.attack(gold, elixir)
            self.log(f"Loot unreadable (gold={gold}, elixir={elixir}) - next base.", "warn")
        else:
            self._unreadable = 0
            m = self.model() if c["smart_farm"] else None
            if m:  # Smart farming: worth it if attacking beats the average loot / second (searching included)
                need, worth = m["min"], sum((gold, elixir)[i] for i in m["use"])
                if worth >= need:
                    return self.attack(gold, elixir)
                self.log(f"Skip: gold {gold:,} / elixir {elixir:,} (smart: worth attacking from "
                         f"{need / 1e6:.2f}M {' + '.join(('gold', 'elixir')[i] for i in m['use'])})")
            else:
                g_ok, e_ok = gold >= c["loot_gold_threshold"], elixir >= c["loot_elixir_threshold"]
                if (g_ok and e_ok) if c["loot_require_both"] else (g_ok or e_ok):
                    return self.attack(gold, elixir)
                self.log(f"Skip: gold {gold:,} / elixir {elixir:,}")
        hit = self.find(self.shot(), "next_button") or self.hits.get("next_button")
        if hit:
            self.bump("skipped")
            if self._view:
                self._view.join(15)
            self._view = None  # the next base gets its own zoom + pan
            self.tap(hit, c["loot_recheck_delay"])

    # --- screens the bot has never seen (new events, popups, a redesign) ---
    def keep_screen(self, frame, tag):
        """Keep a screen the bot didn't know (the last 60, in logs/groq_screens): each is a case to teach it."""
        try:
            d = os.path.join(LOG_DIR, "groq_screens")
            os.makedirs(d, exist_ok=True)
            tag = re.sub(r"[^a-z0-9]+", "-", tag.lower())[:50]
            cv2.imwrite(os.path.join(d, time.strftime("%m%d_%H%M%S_") + tag + ".jpg"), frame)
            for old in sorted(os.listdir(d))[:-60]:
                os.remove(os.path.join(d, old))
        except Exception:
            pass

    def read_screen(self, frame, tried_back):
        """An unknown screen, worked out from its words - no AI, no saved picture needed. Returns a main screen's
        state (its button in self.hits), True after tapping something that only moves on (Claim, Continue, Okay,
        Later... never Confirm, Upgrade or anything about gems / money), None if there's nothing to tap."""
        texts = screen_text(frame)
        main = text_state(texts, frame)
        if main:
            name, state, xy = main
            self.hits[name] = xy
            if name not in self._warned:
                self._warned.add(name)
                self.keep_screen(frame, f"new look {name}")
                self.log(f"'{name}' looks different now - found it by its text instead. Re-capture it in Setup "
                         "when you can: that's faster.", "warn")
            return state
        tries = self.__dict__.setdefault("_auto_taps", {})  # emptied when a known screen is back
        hit = safe_button(texts)
        said = " ".join(t for t, *_ in texts)
        scene = tried_back and len(texts) <= 6 and not re.search(r"\d", said) and not MONEY.search(said) \
            and not any(like(t, "cancel") for t, *_ in texts)  # hardly a word on it: a chest, a cutscene, a character
        if hit and tries.get(hit[0], 0) < 3 and not (hit[0] == "skip" and scene and tries.get("scene", 0) < 14):
            what, xy = hit
        elif scene and tries.get("scene", 0) < 14:
            what, xy = "scene", (frame.shape[1] // 2, int(frame.shape[0] * 0.56))
        else:
            return None
        if self.game_in_front() is False or what not in (*WAYS_OUT, "scene") and MONEY.search(small_print(frame)):
            return None  # not the game / it may cost gems or money: Back is tried instead
        if not tries:
            self.keep_screen(frame, f"auto {what}")
            self.log("New screen: tapping on through it." if what == "scene" else
                     f"New screen: tapping its '{what.title()}' button.")
        tries[what] = tries.get(what, 0) + 1
        self.tap(xy, 1.2)
        return True

    def game_in_front(self):
        """False if another app or Android's home screen is showing instead of the game (None: can't tell)."""
        m = re.search(r"mCurrentFocus=Window\{([^}]*)\}", self.adb.shell("dumpsys window | grep mCurrentFocus") or "")
        return self.cfg["coc_package_name"] in m.group(1) if m else None

    # --- Groq (AI vision) ---
    def groq_on(self, key):
        return bool(self.cfg.get(key) and self.cfg.get("groq_api_key") and self.cfg.get("groq_model")
                    and time.time() >= self._groq_paused_until)

    def groq(self, frame, prompt, tokens=250):
        self._last_groq = time.time()
        _groq.pop("last_error", None)
        r = groq_ask(self.cfg, frame, prompt, tokens)
        if r is None and "429" in _groq.get("last_error", ""):
            self._groq_paused_until = time.time() + 900
            self.log("Groq's free daily limit is used up - pausing AI for 15 min (the bot keeps farming "
                     "without it).", "warn")
        elif r is None and "groq_fail" not in self._warned:
            self._warned.add("groq_fail")
            self.log("Groq didn't answer (key, model, internet or 'pip install groq'?) - using the "
                     "non-AI fallback. Details in bot.log.", "warn")
        return r

    def groq_rescue(self, frame):
        """Ask Groq what's on screen and act on it. Returns a known state (with its button in
        self.hits) for the normal handler to take over, or None after doing a safe action itself."""
        r = self.groq(frame, RESCUE_PROMPT)
        if not r:
            return None
        k = frame.shape[1] / GROQ_W
        screen, action = str(r.get("screen", "other")).lower(), str(r.get("action", "wait")).lower()
        target, reason = str(r.get("target") or ""), str(r.get("reason") or "")
        b = r.get("button")
        xy = (int(b[0] * k), int(b[1] * k)) if isinstance(b, list) and len(b) == 2 and all(
            isinstance(v, (int, float)) for v in b) else None
        if xy and not (0 <= xy[0] < frame.shape[1] and 0 <= xy[1] < frame.shape[0]):
            xy = None
        self.log(f"Groq: {screen} -> {action} {target!r} ({reason})")
        self.keep_screen(frame, f"{screen} {action} {target}")
        state = GROQ_SCREENS.get(screen)
        if state and xy:
            name = next(n for n, st in STATES if st == state)
            self.hits[name] = xy
            sc = self.v.score(frame, name)
            if sc and name not in self._warned:
                self._warned.add(name)
                self.log(f"'{name}' image only matched {sc[0]:.2f} here - Groq recognised the screen instead. "
                         f"Re-capture it in Setup if you see this often.", "warn")
            self.emit("state", STATE_LABELS[state] + " (AI)")
            return state
        if action == "tap" and xy:
            if any(w in (target + " " + reason).lower() for w in GROQ_BLOCKED):
                self.log(f"Refused Groq tap on {target!r} - could spend gems. Pressing Back instead.", "warn")
                self.adb.back()
            else:
                self.tap(xy, 1.5)
        elif action == "back":
            self.adb.back()
            self.sleep(1.0)
        elif action == "relaunch" and time.time() - getattr(self, "_lost_since", 0) < 45:
            self.sleep(2.0)  # it says that of every event it doesn't know: give the other ways a chance first
        elif action == "relaunch":
            self.recover_game(f"Groq: {reason or 'game looks broken'}")
        else:
            self.sleep(2.0)
        return None

    # --- reading numbers ---
    def read(self, frame, region, min_digits=None, thorough=True):
        box = self.cfg["ocr_regions"].get(region)
        if not box:
            return None
        md = self.cfg["ocr_min_digits"] if min_digits is None else min_digits
        v = ocr_number(frame, box, self.cfg["ocr_region_padding_px"], md, thorough)
        return None if v is not None and v > self.cfg["loot_max_plausible"] else v

    def read_pair(self, frame, prompt, groq_key, regions, thorough, cap=None):
        """Local white-text read first (free, ~0.4s); Groq only if that fails (it has a daily limit)."""
        cap = cap or self.cfg["loot_max_plausible"]
        ok = lambda v: v is not None and v <= cap
        boxes = [self.cfg["ocr_regions"].get(r) for r in regions]
        g, e = (white_number(frame, b) if b else None for b in boxes)
        if ok(g) and ok(e):
            return g, e
        if self.groq_on(groq_key):
            r = self.groq(frame, prompt, 60) or {}
            rg, re_ = as_int(r.get("gold")), as_int(r.get("elixir"))
            if ok(rg) and ok(re_):
                return rg, re_
        return tuple(v if ok(v) else self.read(frame, reg, thorough=thorough) for v, reg in zip((g, e), regions))

    def read_loot(self, frame):
        return self.read_pair(frame, LOOT_PROMPT, "use_groq_for_loot",
                              ("loot_gold_region", "loot_elixir_region"), True)

    def read_storage(self, frame, village="home"):
        g, e = self.read_pair(frame, STORAGE_PROMPT, "use_groq_for_bank",
                              ("bank_gold_region", "bank_elixir_region"), False,
                              cap=99_999_999)  # storages hold far more than any base's loot
        if g and g == e:  # both read as the same number: something (a bonus popup) covers them
            g = e = None
        s = {"gold": g, "elixir": e}
        if g is not None or e is not None:
            self.emit("storage", dict(s, village=village))
        self.log(("Builder Base storage" if village == "builder" else "Storage") + f": gold {g if g is None else f'{g:,}'} / elixir {e if e is None else f'{e:,}'}")
        return s
