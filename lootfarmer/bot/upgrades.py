"""Bot: upgrades from the builder/lab lists and the upgrade planner's scans."""
import difflib
import json
import os
import re
import time

import cv2
import numpy as np

from lootfarmer.config import LOG_DIR, log_file, pytesseract, save_config
from lootfarmer.gamedata import (
    BB_DEFAULT_ROWS, NO_WIKI, available_slots, clipboard_usable, count_of, export_items, infer_discount, is_wall,
    level_for_price, list_rows, name_match, norm_name, parcel_json, read_clipboard, settings_drag_start,
    settings_name, wiki_data, wiki_key)
from lootfarmer.vision import (
    KIND_NAMES, TOP_BAR, button_price, goblin_icon, panel_box, read_counter, top_bar, white_number)


class Upgrades:
    """Bot: upgrades from the builder/lab lists and the upgrade planner's scans."""

    def upgrade_from_list(self, kind):
        """Open the builder or lab list, read every row, start the MOST EXPENSIVE upgrade you can afford
        (white price; walls are left to the wall routine), and confirm with the green resource button only.
        Busy builders/lab just produce a gem prompt, which is backed out of - so the attempt is the check."""
        frame = self.shot()
        icon = top_bar(frame, kind)[0]
        before = self.storage_total(frame)
        free_before = self.free_slots(frame, kind)
        if not panel_box(frame):
            self.tap(icon, 1.3)
        self.sleep(0.5)  # let the list finish sliding open before reading its 'Available!' rows
        normal, goblin = available_slots(self.shot(), kind)
        # Only refuse when the top bar agrees (goblin face / 0 free): one read of a still-moving list isn't enough.
        if kind.startswith("bb_") and free_before:
            normal = free_before  # the Builder Base list has no 'Available!' rows: trust the top bar counter
        if normal == 0 and not free_before:  # nothing free, or only the goblin (it costs gems) - never use it
            self._busy_until[kind] = self._upgrade_backoff[kind] = time.time() + 1800
            self.back_to_village(icon)
            return self.log(f"{KIND_NAMES[kind]}: " + ("only the goblin is free (costs gems) - not using it"
                                                   if goblin else "no free slot") + ". Checking again in 30 min.")
        if kind == "builder":
            self._saving_home = None
        self._maxed = False
        seen = self.read_list()  # the whole list first: the discount and levels are worked out from all of it
        if self._maxed:
            self._upgrade_backoff[kind] = time.time() + 6 * 3600
            self.back_to_village(icon)
            return self.log(f"{KIND_NAMES[kind]}: All Upgrades Complete on this account - not looking again for 6 h.",
                            "ok")
        plan, levels = self.plan_positions(kind, seen)
        other = None  # saving up for the plan's next target: the resource it does NOT need (spare builders use it)
        if plan:  # this account has a plan: stick to it - the next target in order, or wait (keep farming) for it
            i = min(plan.values())
            rows = [(nm, p, ok) for nm, p, ok in seen if plan.get((nm, p)) == i]
            buy = [r for r in rows if r[2]]
            it = self.plan_items(kind)[i]
            res = wiki_data()[it["key"]]["levels"][0]["res"]
            if not buy and kind == "bb_builder":
                self._bb_saving = res  # the Star Lab won't spend it meanwhile
                if (free_before or 0) >= 2:  # a builder to spare (one stays free for the target): spend the
                    other = res              # other resource instead of letting it sit at max
            if not buy and other is None:
                self._upgrade_backoff[kind] = time.time() + 900
                if kind == "builder":  # farm home until it's bought - the Builder Base waits, the list stays shut
                    self._saving_home = (self._last_name, min(p for _, p, _ in rows), res, time.time() + 3600)
                self.back_to_village(icon)
                return self.log(f"{KIND_NAMES[kind]}: next in the plan is {wiki_data()[it['key']]['name']} -> "
                                f"{it['to']} ({min(p for _, p, _ in rows):,}) - farming until it's affordable"
                                + (" (Builder Base visits wait till then)." if kind == "builder" else "."))
        best = None
        for nm, price, ok in seen:
            skip = is_wall(nm) or (  # walls: the wall routine; TH: optional no-rush
                self.cfg.get("skip_town_hall", True) and re.search(r"t[o0]wn\s*ha", nm.lower()))
            if skip or not ok or levels.get((nm, price)) == 0 or nm.lower().startswith("new "):
                continue  # 'New ...' rows build a new one: that's placing it from the shop, not an upgrade
            if kind.endswith("builder") and wiki_key(nm, "builder" if kind.startswith("bb_") else "home") is None \
                    and norm_name(nm) not in NO_WIKI:
                continue  # event Crafting Station defenses (Hot Candle, Cake-A-Pult...): a 3-way stat window
            if plan and other is not None:  # saving up: only things paid in the other resource
                k = wiki_key(nm, "builder")
                if not k or wiki_data()[k]["levels"][0]["res"] == other:
                    continue
            elif plan and plan.get((nm, price)) != min(plan.values()):
                continue
            bb = next((i for i, r in enumerate(BB_DEFAULT_ROWS) if name_match(nm, r["name"])), 99) \
                if kind == "bb_builder" else 99
            rank = (plan.get((nm, price), 10 ** 6), bb, -price)  # 1) your plan 2) key BB buildings 3) priciest
            if not best or rank < best[3]:
                best = (nm, price, 0, rank)
        if not best:
            self._upgrade_backoff[kind] = time.time() + 1200
            self.back_to_village(icon)
            return self.log(f"{KIND_NAMES[kind]}: nothing affordable right now - checking again in 20 min.")
        nm, price = best[:2]
        r = best[3][1:]
        lv = levels.get((nm, price))
        self.log(f"{KIND_NAMES[kind]}: choosing '{nm}'" + (f" (level {lv} -> {lv + 1})" if lv is not None else "")
                 + f" for {price:,} - "
                 + (f"#{best[3][0] + 1} in your upgrade plan." if best[3][0] < 10 ** 6
                    else "a key Builder Base building first (hall, heroes, barracks, labs, clock)." if r[0] < 99
                    else "the most expensive one you can afford."))
        self._started = (kind, nm, price, lv)
        self.tap(icon, 1.0)  # close + reopen = back at the top, then page down until it's on screen
        self.tap(icon, 1.3)  # (scrolling never lands in the same place twice, so search, don't count)
        match, prev = [], None
        for _ in range(8):
            frame = self.shot()
            rows = list_rows(frame)
            # name AND price: two rows can cost the same (Builder Base Cannon / Elixir Storage: 2,500,000)
            match = [r for r in rows if r[1] == price and r[2] and name_match(r[0], nm)]
            box = panel_box(frame)
            if match or not box or rows == prev:
                break
            prev = rows
            self.scroll_panel(box)
        if not match:
            self._upgrade_backoff[kind] = time.time() + 600
            self.back_to_village(icon)
            return self.log(f"{KIND_NAMES[kind]}: lost '{nm}' after re-opening the list - will retry.", "warn")
        for _ in range(6):  # the list glides on after a swipe: tap only once two reads agree where the row is
            self.sleep(0.4)
            again = [r for r in list_rows(self.shot()) if r[1] == price and r[2] and name_match(r[0], nm)]
            if again and abs(again[0][3][1] - match[0][3][1]) <= 4:
                match = again
                break
            match = again or match
        self.tap(match[0][3], 1.6)
        if self.find(self.shot(), "guardians_title"):
            f = self.shot()
            k = f.shape[1] / 1920
            btn = next(((int(cx * k), int(823 * k)) for cx in (432, 960, 1490)
                        if white_number(f, (int((cx - 130) * k), int(818 * k), int((cx + 95) * k), int(862 * k))) == price),
                       None)
            if not btn:
                self._upgrade_backoff[kind] = time.time() + 1800
                self.back_to_village(icon)
                return self.log(f"{KIND_NAMES[kind]}: no Guardian shows {price:,} - backed out.", "warn")
            self.tap(btn, 1.6)
        hit, shown = self.resource_confirm(kind)  # heroes/research: the window opens directly
        if not hit:  # a building: the row only selected it - close the list, then its own Upgrade button
            if panel_box(self.shot()):
                self.tap(icon, 1.2)
            got, glv = self.selected_label(self.shot())  # is the selected building really the one chosen?
            want = re.sub(r"(?i)\s*x\s*\d+\s*$", "", nm)
            base = "builder" if kind.startswith("bb_") else "home"
            gk, wk = wiki_key(got, base) if got else None, wiki_key(want, base)
            if gk and wk and gk != wk:  # clearly another building; OCR noise in the label doesn't count
                self._upgrade_backoff[kind] = time.time() + 600
                self.back_to_village(icon)
                return self.log(f"{KIND_NAMES[kind]}: the list selected '{got}' (level {glv}), not '{want}' - "
                                "backed out.", "warn")
            up = self.wait_for("building_upgrade_button", 4)
            if up:
                self.tap(up, 1.6)
            end = time.time() + 4
            while not hit and time.time() < end:
                hit, shown = self.resource_confirm(kind)  # the GREEN resource Confirm only
        if not hit:
            self._upgrade_backoff[kind] = time.time() + 600
            cv2.imwrite(os.path.join(LOG_DIR, "debug_upgrade.png"), self.shot())
            self.back_to_village(icon)
            return self.log(f"{KIND_NAMES[kind]}: no green Confirm for '{nm}' - backed out "
                            "(screen: debug_upgrade.png).", "warn")
        if shown != price:
            self._upgrade_backoff[kind] = time.time() + 600
            self.back_to_village(icon)
            return self.log(f"{KIND_NAMES[kind]}: Confirm shows {shown}, list said {price:,} - not risking it.", "warn")
        self.tap(hit, 2.0)
        self.back_to_village(icon)  # also cancels any 'all builders busy - use gems?' prompt
        for _ in range(8):  # the counters count down for a few seconds after an upgrade (or a selected building's
            # bar hides them)
            frame = self.shot()
            after, free_after = self.storage_total(frame), self.free_slots(frame, kind)
            spent = (before and after and any(b - a >= price * 0.9 for b, a in zip(before, after))) or (
                free_before is not None and free_after is not None and free_after < free_before)
            if spent:
                break
            self.sleep(1.5)
        if spent:
            self.bump("upgrades")
            self.log(f"{'Research' if kind.endswith('lab') else 'Upgrade'} started"
                     f"{' (Builder Base)' if kind.startswith('bb_') else ''}: {nm} for {price:,}.", "ok")
            self._upgrade_backoff[kind] = 0  # another builder may be free - check next time home
            self.plan_progress(*self._started)
        else:
            self._upgrade_backoff[kind] = time.time() + 1800
            self.log(f"{KIND_NAMES[kind]}: '{nm}' didn't start (all {'builders' if kind.endswith('builder') else 'slots'} "
                     f"busy?) - checking again in 30 min.")

    # --- upgrade planner: per-account scans + targets ---
    def read_list(self):
        """Every row of the open builder / lab list, page by page: [(name, price, affordable)]."""
        if self.v.find(self.shot(), "all_upgrades_complete", 0.75):
            self._maxed = True  # 'All Upgrades Complete' instead of a list
            return []
        seen, pages = {}, []
        for _ in range(8):
            frame = self.shot()
            box = panel_box(frame)
            if not box:
                break
            rows = list_rows(frame)
            for nm, price, ok, xy in rows:
                seen.setdefault((nm, price), ok)
            sig = [(nm, p) for nm, p, _, _ in rows]
            if pages and sig == pages[-1]:
                break  # didn't move: bottom of the list
            pages.append(sig)
            self.scroll_panel(box)
        return [(nm, p, ok) for (nm, p), ok in seen.items()]

    def plan_items(self, kind):
        if kind.endswith(("lab", "pets")):
            return []
        base = "builder" if kind.startswith("bb_") else "home"
        return ((self.cfg.get("plans") or {}).get(self._last_name or "?") or {}).get(base) or []

    def plan_positions(self, kind, seen):
        """Record this account's scan, then ({(name, price): position in its plan}, {(name, price): level})."""
        if kind.endswith(("lab", "pets")):
            return {}, {}
        base = "builder" if kind.startswith("bb_") else "home"
        sd = ((self.cfg.get("scans") or {}).get(self._last_name) or {}).get(base) or {}
        if sd.get("source") == "export":  # exact levels already known: the list only gives names + prices
            f = infer_discount([(n, p) for n, p, _ in seen], base)
            rows = [{"name": nm, "price": p, "key": wiki_key(nm, base)} for nm, p, _ in seen]
            for r in rows:
                r["level"] = level_for_price(r["key"], r["price"], f) if r["key"] else None
            exact = sd["items"]
        else:
            rows = exact = self.record_scan(base, seen)["items"]
        levels = {(r["name"], r["price"]): r["level"] for r in rows}
        pos = {}
        for i, it in enumerate(self.plan_items(kind)):
            if not any(r["key"] == it["key"] and not r.get("upgrading") and (r["level"] is None or r["level"] < it["to"])
                       for r in exact):
                continue  # every copy is there already (or upgrading to it)
            for r in rows:
                if r["key"] == it["key"] and (r["level"] is None or r["level"] < it["to"]):
                    pos.setdefault((r["name"], r["price"]), i)
        return pos, levels

    def record_scan(self, base, seen):
        """What this account can still upgrade, with levels worked out from the prices (discounts included)."""
        f = infer_discount([(n, p) for n, p, _ in seen if not is_wall(n)], base)
        items, dup, walls = [], {}, []
        for nm, p, ok in seen:
            if is_wall(nm) and base == "home":  # 'Wall x50': its price says its level - Walls mode needs no export
                lv = level_for_price("home:wall", p, f)
                if lv is not None and not any(w["level"] == lv for w in walls):
                    walls.append({"key": "home:wall", "name": "Wall", "price": p, "ok": ok, "level": lv,
                                  "count": count_of(nm), "upgrading": False})
                continue
            k = wiki_key(nm, base)
            if is_wall(nm) or "supercharge" in nm.lower() or (k is None and norm_name(nm) not in NO_WIKI):
                continue  # Supercharges and event items (Cake-A-Pult...) aren't planned
            r = {"name": nm, "price": p, "ok": ok, "key": k, "count": count_of(nm),
                 "level": level_for_price(k, p, f) if k else None}
            same = dup.get((k or norm_name(nm), p))  # the same row read twice across pages ('Storaqe' / 'SGoraqe')
            if same:
                same["count"] = max(same["count"], r["count"])
                continue
            dup[(k or norm_name(nm), p)] = r
            items.append(r)
        hall = next((r["level"] for r in items if r["key"] in ("home:town hall", "builder:builder hall")
                     and r["level"] is not None), None)
        if hall is None:  # no hall row (maxed / upgrading): the list only offers what this hall allows
            reqs = [wiki_data()[r["key"]]["levels"][r["level"]]["req"] for r in items
                    if r["key"] and r["level"] is not None and r["level"] < len(wiki_data()[r["key"]]["levels"])
                    and wiki_data()[r["key"]]["levels"][-1].get("hall") in ("town hall", "builder hall")
                    and wiki_data()[r["key"]]["levels"][0]["level"] == 1]
            hall = max(reqs) if reqs else None
        hero = next((r["level"] for r in items if r["key"] == "home:hero hall" and r["level"] is not None), None)
        acc = self._last_name
        if not acc or acc == "?" or self.ambiguous():  # never file a scan under an unknown account - it'd mix
            self.log("Upgrade planner: not sure which account this is - scan not saved.", "warn")  # them up
            return {"items": items, "discount": f, "hall": hall}
        scans = self.cfg.setdefault("scans", {}).setdefault(acc, {})
        old = scans.get(base) or {}
        if old.get("source") == "export":  # the game's exact export is kept (the list can't see maxed things): just
            if walls:                       # its walls brought up to date from the list
                old["items"] = [r for r in old["items"] if r.get("key") != "home:wall"] + walls
                save_config(self.cfg)
                self.emit("scan", acc)
            return old
        items += walls
        has_row = any(r["key"] in ("home:town hall", "builder:builder hall") for r in items)
        if not has_row:  # estimated: a rushed base's pending upgrades need less than its real hall - and a hall
            hall = max([h for h in (hall, old.get("hall")) if h] or [None])  # never goes down; manual stays
        hero = hero if hero is not None else old.get("hero_hall")
        scan = {"time": time.strftime("%Y-%m-%d %H:%M"), "discount": f, "items": items, "hall": hall,
                "hero_hall": hero}
        scans[base] = scan
        if f < 1:
            self.log(f"Prices are {round((1 - f) * 100)}% off right now (Hammer Jam / Gold Pass) - levels "
                     "worked out with that.")
        self.prune_plan(acc, base)
        save_config(self.cfg)
        self.emit("scan", acc)
        return scan

    def prune_plan(self, acc, base):
        """Drop plan targets this account has reached (every copy seen on the list is at or past the target)."""
        plans = (self.cfg.get("plans") or {}).get(acc) or {}
        items = ((self.cfg.get("scans") or {}).get(acc) or {}).get(base, {}).get("items", [])
        keep = []
        for it in plans.get(base) or []:
            mine = [r for r in items if r["key"] == it["key"]]
            if mine and all(r["level"] is not None and r["level"] >= it["to"] for r in mine):
                self.log(f"Upgrade plan: {wiki_data()[it['key']]['name']} -> level {it['to']} done "
                         f"({acc}).", "ok")
                continue
            keep.append(it)
        if plans.get(base) is not None and len(keep) != len(plans[base]):
            plans[base] = keep

    def plan_progress(self, kind, nm, price, lv):
        """An upgrade just started: one copy of that row moves up a level; targets reached leave the plan."""
        if kind.endswith("lab"):
            return
        base = "builder" if kind.startswith("bb_") else "home"
        acc = self._last_name or "?"
        scan = ((self.cfg.get("scans") or {}).get(acc) or {}).get(base)
        if not scan:
            return
        if scan.get("source") == "export":  # exact rows: the lowest copy of that building (at lv if known)
            k = wiki_key(nm, base)
            mine = sorted((r for r in scan["items"] if r["key"] == k and not r.get("upgrading")),
                          key=lambda r: (lv is not None and r["level"] != lv, r["level"]))
        else:
            mine = [r for r in scan["items"] if r.get("name") == nm and r.get("price") == price]
        for r in mine[:1]:
            r["count"] -= 1
            lv = r["level"] if lv is None and scan.get("source") == "export" else lv
            if lv is not None:
                scan["items"].append({"name": r["name"] if scan.get("source") == "export" else nm + " (upgrading)",
                                      "price": 0, "ok": False, "key": r["key"], "count": 1, "level": lv + 1,
                                      "upgrading": True})
        scan["items"] = [r for r in scan["items"] if r["count"] > 0]
        self.prune_plan(acc, base)
        save_config(self.cfg)
        self.emit("scan", acc)

    def level_label(self, frame):
        """'Cannon (Level 21)' shown under a selected building -> 21, else None."""
        return self.selected_label(frame)[1]

    def selected_label(self, frame, raw=False):
        """'Cannon (Level 21)' shown under a selected building -> ('Cannon', 21); (None, None) if unreadable.
        raw: the OCR text as read."""
        k = frame.shape[1] / 1920
        c = frame[int(640 * k):int(790 * k), int(360 * k):int(1560 * k)]
        hsv = cv2.cvtColor(c, cv2.COLOR_BGR2HSV)
        m = cv2.resize(((hsv[:, :, 2] > 200) & (hsv[:, :, 1] < 80)).astype(np.uint8) * 255, None, fx=1.5, fy=1.5)
        try:
            t = pytesseract.image_to_string(cv2.copyMakeBorder(255 - m, 20, 20, 20, 20, cv2.BORDER_CONSTANT,
                                                               value=255), config="--psm 6", timeout=6)
        except Exception:
            return "" if raw else (None, None)
        if raw:
            return t
        hit = re.search(r"(?i)([A-Za-z0-9.'& -]*?)\s*\(?\s*l[e3]v[e3]l\s*([0-9]{1,3})", t)
        return (hit.group(1).strip() or None, int(hit.group(2))) if hit else (None, None)

    def resolve_levels(self, kind, base, limit=10):
        """Rows the price didn't settle (duplicate prices, OCR slips, no wiki data): tap each one in the list and
        read 'Name (Level N)' under the building. Saves the scan."""
        acc = self._last_name
        scan = ((self.cfg.get("scans") or {}).get(acc) or {}).get(base)
        todo = [r for r in (scan or {}).get("items", []) if r.get("level") is None and not r.get("upgrading")]
        if not todo:
            return
        icon = top_bar(self.shot(), kind)[0]
        for r in todo[:limit]:
            self.back_to_village(icon)
            self.tap(icon, 1.3)
            hit = None
            for _ in range(8):  # page down until the row shows
                f = self.shot()
                box = panel_box(f)
                if not box:
                    break
                hit = next((xy for nm, p, ok, xy in list_rows(f) if p == r["price"] and name_match(nm, r["name"])),
                           None)
                if hit:
                    break
                self.scroll_panel(box)
            if not hit:
                continue
            self.tap(hit, 1.4)
            if panel_box(self.shot()):
                self.tap(icon, 1.0)
            lv = None
            for _ in range(3):
                lv = self.level_label(self.shot())
                if lv is not None:
                    break
                self.sleep(0.6)
            if lv is not None:
                r["level"] = lv
                self.log(f"Upgrade planner: {r['name']} is level {lv} (read from the game).")
        self.back_to_village(icon)
        self.prune_plan(acc, base)
        save_config(self.cfg)
        self.emit("scan", acc)

    def read_clip(self):
        """The emulator's own clipboard straight over ADB - no Windows clipboard, so it works while the PC is
        locked; Windows' copy of it as the fallback."""
        try:  # Android 9 IClipboard: 3 = getPrimaryClip(pkg, user)
            got = parcel_json(self.adb.shell("service call clipboard 3 s16 com.android.shell i32 0", timeout=30))
        except Exception:
            got = ""
        return got or (read_clipboard() if clipboard_usable() else "")

    def export_village(self):
        """Settings > More Settings > Data Export 'Copy': the game's own JSON with every level, both villages.
        Read back from the Windows clipboard. None if any step didn't work (then the list is read instead)."""
        self.back_to_village()
        k = self.shot().shape[1] / 1920
        self.open_settings(0.6)
        # strict matches only: a looser one takes look-alike green buttons (Credits, Change Name...)
        more = None
        for _ in range(6):
            sf = self.shot()
            more = self.v.find(sf, "more_settings_button", 0.9)
            if more:
                n = settings_name(sf)  # the name, big and clean, beside the avatar: trusted as read (only the
                self._settings_name = next((x for x in self._names if n and x.lower() == n.lower()), n)  # case
                # follows a known name) - it's what corrects a slipped top-left read ('GecCol' -> 'GeoCol')
                break
            self.sleep(0.5)
        data, hit = None, None
        if more:
            self.tap(more, 0.8)
            for _ in range(8):  # touch nothing until the More Settings window has finished opening
                if self.v.find(self.shot(), "more_settings_button", 0.9) is None:
                    break
                self.sleep(0.3)
            self.sleep(0.5)
            hit = None
            for _ in range(10):  # the page opens wherever it was last scrolled to (the top after a game start)
                f = self.shot()
                hit = self.v.find(f, "export_copy_row", 0.9)  # the Change Name row scores ~0.75
                if hit:
                    break
                # SLOW drag from a grey section header if one is low on the page, else from the setting NAMES at
                # the rows' left (plain text) - never the buttons on the right, which a touch would press
                y = settings_drag_start(f) or int(880 * k)
                self.adb.swipe(int(500 * k), y, int(500 * k), max(int(160 * k), y - int(650 * k)), 700)
                self.sleep(0.8)
            before = self.read_clip() if hit else ""  # only a NEW export counts - never another account's old one
            for attempt in range(2) if hit else ():  # a 2nd Copy if the clipboard didn't get it (slow to sync)
                self.sleep(0.6)  # the page glides on after a drag: tap where the row has settled
                hit = self.v.find(self.shot(), "export_copy_row", 0.9) or hit
                self.tap((hit[0] + int(416 * k), hit[1]), 1.0)  # the green Copy button at the row's right
                for _ in range(5):
                    try:
                        raw = self.read_clip()
                        d = json.loads(raw) if raw != before else {}
                        if d.get("tag") and d.get("buildings") and abs(time.time() - d.get("timestamp", 0)) < 900:
                            data = d
                            break
                    except (ValueError, AttributeError):
                        pass
                    self.sleep(1.0)
                if data:
                    break
        if not data:  # which step: for the debug report
            cv2.imwrite(os.path.join(LOG_DIR, "debug_export.png"), self.shot())
            log_file.info("export failed: " + ("no More Settings button" if not more else "no Copy row found"
                                               if not hit else "clipboard had no fresh export"))
        self.back_to_village()
        return data

    def scan_export(self):
        """Fill this account's planner scans (home + Builder Base) from the data export. True if it worked.
        The export carries the player tag, so an account whose name OCR slips ('GeoCo!3') still files right."""
        data = self.export_village()
        if not data:
            self.log("Upgrade planner: the game's data export didn't come through - reading the builder list "
                     "instead.", "warn")
            return False
        tags = self.cfg.setdefault("account_tags", {})
        # 1) a tag seen before  2) the top-left name  3) the Settings window's name  4) the tag itself - a scan
        # never fails just because a name couldn't be read (a fancy name / font / layout on another PC)
        clean = getattr(self, "_settings_name", None)  # the Settings window's big, clean name
        if clean:  # snap to a known account ('GeoCol2d' -> 'GeoCol2'): same number, close letters
            near = difflib.get_close_matches(clean, [n for n in self._names if re.sub(r"\D", "", n)
                                                     == re.sub(r"\D", "", clean)], 1, 0.75)
            clean = near[0] if near else clean
        last = self._last_name if self._last_name not in (None, "?") else None
        known = {*tags.values(), *(k.split(" (")[0] for k in self.cfg.get("scans") or {}),
                 *(a["sc"] for a in self.cfg.get("sc_accounts") or [])}
        if not tags.get(data["tag"]) and clean and last and clean != last and last not in known \
                and self.same_game_name(clean, last):
            if last in self._names:  # first time this account is seen: the top-left read slipped ('GecCol' for
                self._names.remove(last)  # 'GeoCol') - file it under the clean name, and snap future reads to it
            self._names.append(clean)
            last = clean
        acc = tags.get(data["tag"]) or last or clean or data["tag"]
        bases = export_items(data)
        if data["tag"] not in tags and acc in tags.values():
            # a new tag under a name another account already has (two accounts called 'GeoCol2'): never file it
            # over that one - its own 'name (...)' entry with this Town Hall, else a new one keyed by the tag
            hall = next((r["level"] - r["upgrading"] for r in bases.get("home") or [] if r["key"] == "home:town hall"),
                        None)
            acc = next((k for k, s in (self.cfg.get("scans") or {}).items() if k.startswith(acc + " (")
                        and k not in tags.values() and ((s or {}).get("home") or {}).get("hall") == hall),
                       f"{acc} ({data['tag']})")
        self._sc_key = acc if " (" in acc else None  # what account_name() reports for a shared in-game name
        self._tag_ok = acc  # the export's tag settled which account this is
        tags[data["tag"]] = self._last_name = acc
        scans = self.cfg.setdefault("scans", {}).setdefault(acc, {})
        for base, items in bases.items():
            if not items:
                continue
            hall = next((r["level"] - r["upgrading"] for r in items
                         if r["key"] in ("home:town hall", "builder:builder hall")), None)
            hero = next((r["level"] - r["upgrading"] for r in items if r["key"] == "home:hero hall"), None)
            scans[base] = {"time": time.strftime("%Y-%m-%d %H:%M"), "discount": 1.0, "items": items, "hall": hall,
                           "hero_hall": hero, "source": "export"}
            self.prune_plan(acc, base)
        save_config(self.cfg)
        self.emit("scan", acc)
        self.log(f"Upgrade planner: read {acc}'s exact levels from the game's data export.", "ok")
        return True

    def maybe_rescan(self, kind, hours=6):
        """Builders all busy: read the list anyway if this account's planner scan is missing or old. True if it did."""
        if kind.endswith(("lab", "pets")) or not self._last_name or self._last_name == "?":
            return False
        base = "builder" if kind.startswith("bb_") else "home"
        sd = ((self.cfg.get("scans") or {}).get(self._last_name) or {}).get(base) or {}
        try:
            age = time.time() - time.mktime(time.strptime(sd["time"], "%Y-%m-%d %H:%M"))
        except (KeyError, ValueError):
            age = 10 ** 9
        tried = self._rescan_tried.get((self._last_name, base), 0)
        if age < hours * 3600 or time.time() - tried < 3600:  # a scan that saved nothing (export blocked, nothing
            return False                                       # left to list): don't retry it every loop
        self._rescan_tried[(self._last_name, base)] = time.time()
        if self.scan_export():
            return True
        icon = top_bar(self.shot(), kind)[0]
        self.tap(icon, 1.3)
        self.sleep(0.5)
        seen = self.read_list()
        self.tap(icon, 1.0)
        self.back_to_village(icon)
        if seen:
            self.record_scan(base, seen)
            self.resolve_levels(kind, base)
            self.log(f"Upgrade planner: refreshed {self._last_name}'s {'Builder Base' if base == 'builder' else 'home'}"
                     f" scan ({len(seen)} upgrades left).")
        return True

    def scan_now(self):
        """Planner's 'Scan': open this account's builder list (home or Builder Base, whichever is showing), read it."""
        self.back_to_village()
        f = self.shot()
        if not self.at_village(f):
            raise RuntimeError("the game isn't on the home village or Builder Base")
        kind = "bb_builder" if self.find(f, "bb_attack_button") else "builder"
        self._last_name = None
        for _ in range(4):  # a popup / the XP bar animating can hide the name for a moment
            if self.account_name(f) != "?":
                break
            self.sleep(1.0)
            f = self.shot()
        if self.scan_export():  # exact levels of both villages, straight from the game
            return self._last_name, kind
        if not self._last_name or self._last_name == "?":
            raise RuntimeError("the game's data export didn't come through (Settings > More Settings > Data Export) "
                               "and the account name couldn't be read - close any popup and try again")
        icon = top_bar(f, kind)[0]
        if not panel_box(f):
            self.tap(icon, 1.3)
        self.sleep(0.5)
        seen = self.read_list()
        self.tap(icon, 1.0)
        self.back_to_village(icon)
        if not seen:
            raise RuntimeError("the builder list didn't open")
        base = "builder" if kind.startswith("bb_") else "home"
        self.record_scan(base, seen)
        self.resolve_levels(kind, base)
        return self._last_name, kind

    def resource_confirm(self, kind):
        """(button, price shown on it) of the upgrade window's green resource button, else (None, None).
        Home: the captured Confirm image. Builder Base (purple elixir icon, so the image doesn't match): the big
        green button in the bottom part of the screen. Either way the caller only taps it if the price equals the
        list price, so a gem button can never be pressed."""
        f = self.shot()
        H = f.shape[0]
        hsv = cv2.cvtColor(f[int(H * 0.6):], cv2.COLOR_BGR2HSV)
        m = ((hsv[:, :, 0] >= 35) & (hsv[:, :, 0] <= 75) & (hsv[:, :, 1] > 150) & (hsv[:, :, 2] > 150)).astype(np.uint8)
        n, _, st, _ = cv2.connectedComponentsWithStats(m, 8)
        big = [i for i in range(1, n) if st[i, 2] > f.shape[1] * 0.12 and st[i, 3] > H * 0.08]
        if not big:
            return None, None
        x, y, w, h = st[max(big, key=lambda i: st[i, 4]), :4]
        y += int(H * 0.6)
        # from the very edge: a 7-digit price starts right at it (x + 10 cut '4 400 000' to '400 000')
        return (x + w // 2, y + h // 2), button_price(f, (x, y + 10, x + int(w * 0.72), y + h - 10))

    def free_slots(self, frame, kind):
        """Normal builders / lab slots free. A goblin icon means only the (gem-costing) goblin is free = 0.
        Pets have no counter on the village (None: the panel's tab is read once it's open)."""
        if kind not in TOP_BAR:
            return None
        if goblin_icon(frame, kind):
            return 0
        c = read_counter(frame, top_bar(frame, kind)[1])
        return c[0] if c else None
