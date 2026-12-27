"""Bot: account list, switching and rotation."""
import difflib
import os
import re
import time

import cv2
import numpy as np

from lootfarmer.config import LOG_DIR, TEMPLATE_DIR, pytesseract, save_config
from lootfarmer.errors import Abort
from lootfarmer.gamedata import same_tag


class Accounts:
    """Bot: account list, switching and rotation."""

    def account_done(self, frame):
        """True when rotation is on and every enabled builder/lab slot is busy on this account."""
        c = self.cfg
        kinds = [k for k in ("builder", "lab") if c[f"{k}_upgrades_enabled"]]
        if not c["rotate_accounts"] or not kinds or time.time() < self._rotate_pause_until:
            return False
        if any(self.free_slots(frame, k) != 0 and time.time() >= self._busy_until.get(k, 0) for k in kinds):
            self._switch_streak = 0  # this account still has work: stay and farm
            return False
        return True

    def list_accounts(self, frame):
        """Rows of the Supercell ID panel on screen: [{'sc': Supercell ID name, 'game': in-game name (rough OCR),
        'th': Town Hall, 'xy': where to tap}]. Each account is a white card (avatar, name, in-game name,
        'Town Hall: N'): the cards are found by their edges and each card's lines read on their own - whole
        names, spaces and all ('Main Acc' / 'Main Alt' stay two accounts)."""
        rows = self.account_cards(frame)
        if rows is not None:
            return rows
        # not the card layout (an older / different panel): the word search below
        x0 = frame.shape[1] * 2 // 3
        try:
            d = pytesseract.image_to_data(cv2.cvtColor(frame[:, x0:], cv2.COLOR_BGR2GRAY), config="--psm 11",
                                          output_type=pytesseract.Output.DICT, timeout=10)
        except Exception:
            return []
        words = [(t.strip(), x0 + d["left"][i] + d["width"][i] // 2, d["top"][i] + d["height"][i] // 2)
                 for i, t in enumerate(d["text"]) if t.strip()]
        self._list_end = any(t.upper() == "OTHER" for t, _, _ in words)  # 'OTHER IDS': the list ends above it
        rows = []
        for tw, tx, ty in [(t, x, y) for t, x, y in words if t.lower() == "town"]:
            name = next(((t, x, y) for t, x, y in words if abs(tx - x) < 90 and 40 < ty - y < 75), None)
            if not name:
                continue
            th = next((t for t, x, y in words if abs(y - ty) < 6 and 0 < x - tx < 160 and t.isdigit()), None)
            game = next((t for t, x, y in words if 15 < y - name[2] < 40 and 0 < x - name[1] < 140
                         and len(t) > 2), "")
            rows.append({"sc": name[0], "game": game, "th": (int(th) if int(th) <= 20 else int(th[1:] or 0) or None) if th else None,  # ':' -> '7': '718'
                         "xy": (name[1], name[2])})
        return rows

    def account_cards(self, frame):
        """The card reader for list_accounts(); None if no cards are found (then its word search is used).
        Every account card has the small Clash of Clans logo before its in-game name, and nothing else on the
        panel does (header, divider, 'Log in to Supercell ID'): each logo found = one account, and the card's
        lines sit at fixed places around it - name above, in-game name beside it, Town Hall below."""
        k = frame.shape[1] / 1920
        g = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        H = g.shape[0]
        t = self.v.template("coc_account_icon")
        if t is None:
            return None
        icon = cv2.resize(cv2.imread(os.path.join(TEMPLATE_DIR, "coc_account_icon.png")), None, fx=k, fy=k)
        x0, x1 = int(1400 * k), int(1560 * k)
        res = cv2.matchTemplate(frame[:, x0:x1], icon, cv2.TM_CCOEFF_NORMED)
        hits = []
        while True:
            _, v, _, loc = cv2.minMaxLoc(res)
            if v < 0.75:
                break
            hits.append((x0 + loc[0] + icon.shape[1] // 2, loc[1] + icon.shape[0] // 2))
            res[max(0, loc[1] - int(40 * k)):loc[1] + int(40 * k), :] = -1  # one logo per card row
        rows = []
        for cx, cy in sorted(hits, key=lambda h: h[1]):
            top = cy - int(61 * k)  # the card's top edge (measured: logo centre is 61 px below it)
            if top < int(495 * k):  # its name line is under the panel's header: read whole on another screen
                continue
            line = lambda a, b, lx, cfg: (pytesseract.image_to_string(cv2.resize(
                g[top + int(a * k):min(H, top + int(b * k)), int(lx * k):int(1790 * k)], None, fx=2, fy=2,
                interpolation=cv2.INTER_CUBIC), config=cfg, timeout=5).strip() if top + int(b * k) <= H + 8 * k
                else "")
            try:
                name = line(16, 54, 1458, "--psm 7")
                game = line(46, 78, 1498, "--psm 7")
                th = re.search(r"(\d{1,2})\s*$", line(76, 106, 1458, "--psm 7"))
            except Exception:
                continue
            name = re.sub(r"\s+", " ", name).strip(" |_-.,'\"")
            game = re.sub(r"\s+", " ", game).strip(" |_-.,'\"~*><")
            if len(re.sub(r"\W", "", name)) < 2:  # emoji / another alphabet: unreadable, not a name
                name = ""
            av = cv2.resize(g[top + int(12 * k):top + int(70 * k), int(1365 * k):int(1450 * k)], (24, 16),
                            interpolation=cv2.INTER_AREA).astype(np.float32)  # the avatar's top (always showing)
            rows.append({"sc": name, "game": game, "th": int(th.group(1)) if th and int(th.group(1)) <= 20 else None,
                         "xy": (int(1520 * k), top + int(35 * k)), "av": av})
        # the end of the list: the 'OTHER IDS' divider - a wide grey gap (2+ cards' worth of no logo) right under
        # the last logo, before the screen's bottom
        col = g[:, int(1700 * k)].astype(int)
        self._list_end = False
        if hits:
            last = max(h[1] for h in hits) + int(61 * k)  # roughly the last card's bottom edge
            y = last
            while y < H and col[y] >= 250:
                y += 1
            gap = y
            while gap < H and col[gap] < 250:
                gap += 1
            self._list_end = gap < H and gap - y > 50 * k
        return rows or None

    @staticmethod
    def same_card(a, b):
        """Two account cards (read on different screens) are the same account: name + in-game name read alike
        with exactly the same numbers ('Spenner1610' vs 'SPENCER1610' read alike, but their Town Halls / avatars
        differ), the same Town Hall when both show it, and the same avatar."""
        norm = lambda r: re.sub(r"\W", "", f"{r.get('sc') or r.get('name') or ''}{r.get('game') or ''}".lower())
        x, y = norm(a), norm(b)
        if re.sub(r"\D", "", x) != re.sub(r"\D", "", y) or difflib.SequenceMatcher(None, x, y).ratio() < 0.9:
            return False
        if a.get("th") and b.get("th") and a["th"] != b["th"]:
            return False
        if a.get("av") is not None and b.get("av") is not None and float(np.abs(a["av"] - b["av"]).mean()) > 30:
            return False
        return True

    def walk_accounts(self, stop=None):
        """Scroll the Supercell ID panel to the top, then down screen by screen until it stops moving: every
        account once, in list order. Each card is recognised by what it IS (name, in-game name, Town Hall, avatar)
        - nothing depends on how far a drag scrolled, which look-alike cards make impossible to measure reliably.
        stop(row, index) -> True ends the walk with that row on screen ('xy' = where it is now)."""
        frame = self.shot()
        k = frame.shape[1] / 1920
        panel = lambda f: cv2.cvtColor(f[int(500 * k):, int(1350 * k):int(1890 * k)], cv2.COLOR_BGR2GRAY)[::2, ::2]
        for _ in range(8):  # from the very top: the panel can open where it was last scrolled to
            for _ in range(4):
                self.adb.swipe(int(1620 * k), int(600 * k), int(1620 * k), int(1000 * k), 300)
            self.sleep(1.0)
            f2 = self.shot()
            if float(cv2.absdiff(panel(frame), panel(f2)).mean()) <= 1.0:
                break  # 4 drags up didn't move it: the top
            frame = f2
        frame = f2
        self._list_end = False
        seen, screens = [], []
        for _ in range(80):  # ~2 accounts per drag: room for 100+ (stops when the list stops moving)
            screens.append(frame)
            for r in self.list_accounts(frame):
                old = next((s for s in seen if self.same_card(s, r)), None)
                if old is not None:
                    if old["th"] is None and r["th"] is not None:  # first seen cut off at the bottom
                        old["th"] = r["th"]
                    old["xy"] = r["xy"]
                    continue
                seen.append(r)
                if stop and stop(r, len(seen) - 1):
                    return seen
            if self._list_end:  # the 'OTHER IDS' divider is on screen: that was the last account
                break
            # a short drag inside the panel (the next screen overlaps this one, so no card is skipped). If the
            # list doesn't move, other speeds are tried before calling it the bottom: some PCs ignore slow drags
            moved = False
            for y1, y2, ms in ((960, 700, 900), (980, 700, 500), (980, 720, 250), (960, 720, 1400)):
                self.adb.swipe(int(1620 * k), int(y1 * k), int(1620 * k), int(y2 * k), ms)
                self.sleep(1.2)
                f2 = self.shot()
                if float(cv2.absdiff(panel(frame), panel(f2)).mean()) > 1.0:
                    frame, moved = f2, True
                    break
            if not moved:  # nothing moves it: the bottom of the list
                break
        if stop is None:
            self.log(f"Account list: {len(seen)} account(s) read over {len(screens)} screen(s)"
                     + ("" if self._list_end else " (list end not seen)") + ".")
            try:  # what the bot saw (the panel of each screen, side by side) - for a debug report
                strip = np.hstack([f[:, int(1320 * k):] for f in screens[:10]])
                cv2.imwrite(os.path.join(LOG_DIR, "debug_accounts.png"), cv2.resize(strip, None, fx=0.5, fy=0.5))
            except Exception:
                pass
        return seen

    @staticmethod
    def label_accounts(rows):
        """A unique name per account for the picker / logs: its Supercell ID name; when two read the same (or
        can't be read), the in-game name and Town Hall are added, then a number."""
        base = [r["sc"] or r["game"] or "Account" for r in rows]
        out = []
        for i, r in enumerate(rows):
            lab = base[i]
            if base.count(lab) > 1:
                lab = f"{lab} ({r['game'] or '?'}" + (f", TH{r['th']}" if r["th"] else "") + ")"
            n, cand = 2, lab
            while cand in out:
                cand, n = f"{lab} #{n}", n + 1
            out.append(cand)
        return out

    def all_accounts(self):
        """Every account on the Supercell ID panel, top to bottom (scrolling for long lists), each with a unique
        'sc' label and its 'pos' on the list. Saved for the phone view's account picker."""
        seen = self.walk_accounts()
        for _ in range(2):  # nothing yet: the panel's cards load a moment after it opens - look again
            if seen:
                break
            self.sleep(2.5)
            seen = self.walk_accounts()
        saved = self.cfg.get("sc_accounts") or []
        labels, used = self.label_accounts(seen), set()
        for i, r in enumerate(seen):
            old = [a["sc"] for a in saved if self.same_card(r, {"sc": a.get("name", a["sc"]), "game": a.get("game"),
                                                                "th": a.get("th")})]
            lab = old[0] if len(old) == 1 and old[0] not in used else labels[i]
            while lab in used:  # (never two accounts with one label)
                lab += " #2"
            used.add(lab)
            r["name"], r["sc"], r["pos"] = r["sc"], lab, i
        known = [{"sc": r["sc"], "name": r["name"], "game": r["game"], "th": r["th"], "pos": r["pos"]} for r in seen]
        if known and not self._list_end:  # didn't get to the bottom: keep accounts saved before that weren't seen
            norm = lambda s: re.sub(r"\W", "", (s or "").lower())
            have = {norm(a["sc"]) for a in known}
            known += [a for a in self.cfg.get("sc_accounts") or [] if norm(a.get("sc")) not in have]
        if known and known != self.cfg.get("sc_accounts"):
            self.cfg["sc_accounts"] = known
            save_config(self.cfg)
        self.emit("accounts", None)
        return seen

    def tap_account(self, sc):
        """Tap an account on the Supercell ID panel: the card that is that saved account (name, in-game name,
        Town Hall - see same_card), found by scrolling the list from the top."""
        norm = lambda s: re.sub(r"\W", "", (s or "").lower())
        saved = self.cfg.get("sc_accounts") or []
        acc = next((a for a in saved if norm(a.get("sc")) == norm(sc)), None)
        want = {"sc": (acc.get("name") if acc and acc.get("name") is not None else sc), "game": (acc or {}).get("game"),
                "th": (acc or {}).get("th")}
        if acc and not want["sc"] and not want["game"]:
            want = None  # nothing readable to recognise it by: its place on the list
        # accounts that look exactly like it and come before it on the list: skip that many matches
        twins = sum(1 for a in saved[:saved.index(acc)] if want and self.same_card(
            {"sc": a.get("name") if a.get("name") is not None else a["sc"], "game": a.get("game"), "th": a.get("th")},
            want)) if acc else 0
        if want is not None and not twins:
            r = next((r for r in self.list_accounts(self.shot()) if self.same_card(r, want)), None)
            if r:
                self.tap(r["xy"], 4.0)
                return True
        hit, count = [], [0]

        def at(r, i):
            if want is None:
                ok = i == acc.get("pos")
            elif self.same_card(r, want):
                count[0] += 1
                ok = count[0] > twins
            else:
                ok = False
            if ok:
                hit.append(r)
            return ok
        self.walk_accounts(at)
        if not hit:  # the cards may not have loaded yet when the panel opened: once more
            self.sleep(2.5)
            count[0] = 0
            self.walk_accounts(at)
        if hit:
            self.tap(hit[0]["xy"], 4.0)
            return True
        return False

    @staticmethod
    def same_game_name(a, b):
        """Two OCR'd in-game names ('Geocoi2' / 'GeoCol2') are the same name: same digits, close spelling."""
        n = lambda s: re.sub(r"[^a-z0-9]", "", s.lower().replace("i", "l").replace("0", "o"))
        return bool(a and b) and re.sub(r"\D", "", a) == re.sub(r"\D", "", b) and \
            difflib.SequenceMatcher(None, n(a), n(b)).ratio() >= 0.7

    def account_key(self, row, rows, name):
        """What this account's plans / scans are filed under: its in-game name - or, when another account on the
        list has the same in-game name, 'name (Supercell ID)'. Moves old data filed under the bare name to it
        when the Town Hall matches."""
        if not any(r is not row and self.same_game_name(r["game"], row["game"]) for r in rows):
            return None
        key = f"{name} ({row['sc']})"
        old = ((self.cfg.get("scans") or {}).get(name) or {}).get("home") or {}
        if old and row["th"] and old.get("hall") == row["th"] and key not in (self.cfg.get("scans") or {}):
            for part in ("scans", "plans", "bb_bonus_days"):
                if name in (self.cfg.get(part) or {}):
                    self.cfg[part][key] = self.cfg[part].pop(name)
            for tag, n in list((self.cfg.get("account_tags") or {}).items()):
                if n == name:
                    self.cfg["account_tags"][tag] = key
            save_config(self.cfg)
            self.log(f"Two accounts are called '{name}': this one's planner data is now under '{key}'.", "ok")
        return key

    def switch_account(self, target=None, full_rotation=False, _try=0):
        """Settings cog -> blue switch button -> tap the next account on the Supercell ID list (or `target`, a
        Supercell ID name - picked on the phone view)."""
        # _switch_streak = accounts already left because they were busy; this one is busy too
        if not target and not full_rotation and self._n_accounts and self._switch_streak + 1 >= self._n_accounts:
            self._switch_streak = 0
            if self.cfg["stop_when_all_busy"]:
                self.log("Every account's builders and lab are busy - nothing left to do, stopping.", "ok")
                self.stop_evt.set()
                raise Abort()
            self._rotate_pause_until = time.time() + 1800
            self.log("Every account's builders/lab are busy - farming here, checking again in 30 min.", "ok")
            return False
        opened, tag = self.open_account_list()
        sc_of = self.cfg.setdefault("sc_of_tag", {})
        if tag and getattr(self, "_cur_sc", None):
            if sc_of.get(tag) != self._cur_sc:
                sc_of[tag] = self._cur_sc  # this account = that Supercell ID (exact, unlike the in-game name)
                save_config(self.cfg)
        elif tag:
            self._cur_sc = next((sc for t, sc in sc_of.items() if same_tag(t, tag)), None)
        if not opened:
            return self.switch_fail("couldn't open the Supercell ID list after 3 tries (screen: debug_switch.png)")
        rows = self.all_accounts()
        if target:
            nm = lambda x: re.sub(r"\W", "", (x or "").lower())  # a re-read can change 'S' to 's'
            idx = next((i for i, r in enumerate(rows) if nm(r["sc"]) == nm(target)), None)
            if idx is None:
                return self.switch_fail(f"{target} isn't on the Supercell ID list")
            self._acc_idx, self._switch_streak = idx - 1, -1  # the pick below lands on it; a fresh rotation
        wanted = {a.strip().lower() for a in self.cfg["accounts"].split(",") if a.strip()} if not target else None
        if wanted:
            rows = [r for r in rows if r["sc"].lower() in wanted]
        picked = self.cfg.get("rotation_accounts")  # the dashboard / phone 'Accounts in rotation' picker
        if picked is not None and not target:
            on = {re.sub(r"\W", "", a.lower()) for a in picked}
            rows = [r for r in rows if re.sub(r"\W", "", r["sc"].lower()) in on]
        self._rot_labels = {r["sc"] for r in rows}
        self._n_accounts = len(rows)
        if len(rows) < 2 and not target:
            return self.switch_fail(f"need 2+ accounts to rotate, found {[r['sc'] for r in rows]}")
        # the one we're on: known exactly after a switch; at the start, the row whose in-game name (and Town Hall,
        # when two share a name) matches this account
        scans = self.cfg.get("scans") or {}
        acc = next((n for t, n in (self.cfg.get("account_tags") or {}).items() if same_tag(t, tag)), None)
        hall = ((scans.get(acc or self._last_name) or {}).get("home") or {}).get("hall")
        cur = next((i for i, r in enumerate(rows) if r["sc"] == getattr(self, "_cur_sc", None)), None)
        if cur is None:
            bare = re.sub(r" \(.*\)$", "", self._last_name or "")
            if tag and acc is None:  # an account not seen before: not one of the known accounts' rows
                known = {((scans.get(n) or {}).get("home") or {}).get("hall")
                         for n in (self.cfg.get("account_tags") or {}).values()}
                cur = next((i for i, r in enumerate(rows) if self.same_game_name(r["game"], bare)
                            and r["th"] not in known), None)
            else:
                cur = next((i for i, r in enumerate(rows) if self.same_game_name(r["game"], bare)
                            and (hall is None or r["th"] in (None, hall))), None)
            same = [i for i, r in enumerate(rows) if self.same_game_name(r["game"], bare)]
            if cur is None and len(same) == 1:  # only one account on the list has this in-game name: it's this one
                cur = same[0]
        if cur is None and not target:  # leaving an account that isn't in the rotation: not one of its busy ones
            self._switch_streak = -1
        self._acc_idx = ((cur if cur is not None and not target else self._acc_idx) + 1) % len(rows)
        for _ in range(len(rows)):  # Fill & Switch: skip accounts already found full
            if not full_rotation or rows[self._acc_idx]["sc"] not in getattr(self, "_full_done", set()):
                break
            self._acc_idx = (self._acc_idx + 1) % len(rows)
        row = rows[self._acc_idx]
        name = row["sc"]
        self.log(f"Switching account -> {name}", "ok")
        self._last_name, self._pre, self._sc_key, self._tag_ok = None, None, None, None  # new account: re-read its name
        if not self.tap_account(name):
            return self.switch_fail(f"couldn't find {name} on the Supercell ID list")
        self._cur_sc = name
        end, backs = time.time() + 120, 0  # a slow PC / big village can take a while to load
        while time.time() < end:
            f = self.shot()
            if self.at_village(f):  # home OR Builder Base: an account opens on whichever village it was left on
                self._switch_streak += 1
                self._upgrade_backoff.clear()
                self._bank_backoff.clear()
                self._busy_until.clear()
                self.bump("switches")
                # plans / scans / Star Bonus follow the in-game name (top-left) - the Supercell ID list's name can
                # differ; it's only the fallback when the name can't be read yet
                self._last_name = None
                for _ in range(3):
                    if self.account_name(self.shot()) != "?":
                        break
                    self.sleep(1.0)
                # did it land on the account that was tapped? Its in-game name (top-left) must be the card's
                # in-game name ('SPANNER1610' plays as 'Skopos'). A couple of reads: the name can still be animating
                game = re.sub(r"\s+", "", row.get("game") or "")
                read = self._last_name
                for _ in range(2):
                    if not read or len(game) < 3 or self.same_game_name(read.split(" (")[0], game):
                        break
                    self.sleep(1.5)
                    self._last_name = None
                    read = self.account_name(self.shot())
                    read = None if read == "?" else read
                if read and len(game) >= 3 and not self.same_game_name(read.split(" (")[0], game):
                    if _try < 2:
                        self.log(f"Account switch: wanted {name} (in-game '{row.get('game')}') but this is "
                                 f"'{read}' - switching again.", "warn")
                        return self.switch_account(target=name, _try=_try + 1)
                    self.log(f"Account switch: still on '{read}', not {name} ('{row.get('game')}') after 3 tries.",
                             "err")
                else:
                    self.log(f"Switched to {name}" + (f" (in-game name: {row.get('game')})" if game else "") + " ✓",
                             "ok")
                self._last_name = self._last_name or name
                self._sc_key = self.account_key(row, rows, self._last_name)  # two accounts with one in-game name
                if self._sc_key:
                    self._last_name = self._sc_key
                self.emit("state", f"Home village ({self._last_name})")
                self.emit("scan", self._last_name)  # the Walls card puts this account first
                return True
            if self.tutorial(f) or self.hero_journey(f) or self.event_chest(f) or self.daily_reward(f) or self.close_popup(f):
                continue
            if self.hung_room(f):
                end = max(end, time.time() + 120)  # the relaunch reloads this same account: wait for it
                continue
            if self.find(f, "wall_okay_button") or time.time() > end - 105 + 6 * (backs + 1):
                if backs >= 2 and backs % 2 == 0 and self.groq_on("groq_supervisor"):
                    self.groq_rescue(f)  # e.g. an event character's speech bubble: a tap moves it on, Back doesn't
                else:
                    self.adb.back()  # 'Welcome back' / news popups; Back never confirms anything
                backs += 1
            self.sleep(2.0)
        return self.switch_fail(f"{name} didn't reach its village")

    def switch_fail(self, why):
        self._rotate_pause_until = time.time() + 900
        self.log(f"Account switch: {why} - staying on this account for 15 min.", "warn")
        self.back_to_village()
        return False
