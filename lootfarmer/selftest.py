"""python bot.py --selftest"""
import os
import shutil
import struct
import tempfile
import types

import cv2
import numpy as np

from lootfarmer.bot.battle import Battle
from lootfarmer.bot.core import Bot
from lootfarmer.config import DEFAULTS, HAVE_TESS, pytesseract
from lootfarmer.device import decode_raw
from lootfarmer.gamedata import (
    count_of, export_items, farm_model, fixed_path, icon_empty, infer_discount, is_wall, level_for_price, name_match,
    parcel_json, path_point, smart_leave, walls_left, wiki_data, wiki_key)
from lootfarmer.remote import phone_value
from lootfarmer.vision import Vision, digit_glyphs, ocr_number, panel_box, read_digit_blobs, safe_button


# ---------------------------------------------------------------------------
# Self-check: python bot.py --selftest
# ---------------------------------------------------------------------------
def selftest():
    px = bytes(range(24)) * 2  # 4x3 RGBA
    for extra in (b"", b"\0\0\0\0"):
        img = decode_raw(struct.pack("<III", 4, 3, 1) + extra + px)
        assert img.shape == (3, 4, 3) and tuple(img[0, 0]) == (2, 1, 0), "raw screencap decode"
    assert decode_raw(b"\x89PNG not raw at all") is None
    assert panel_box(np.zeros((1080, 1920, 3), np.uint8)) is None, "no list open"
    # names as OCR reads them, and look-alikes that must not match
    assert name_match("Lonashot&", "Longshot") and name_match("New Hog Glider", "Hog Glider")
    assert name_match("0.T.T.0's Ouboost", "O.T.T.O's Outpost") and name_match("Scabbershot x2", "Scattershot")
    assert not name_match("Ricochet Cannon", "Cannon") and not name_match("Dark Elixir Storage", "Elixir Storage")
    assert not name_match("Hog Rider", "Hog Glider") and not name_match("Miner", "Mine")
    assert all(map(is_wall, ("Wall", "Wall x28", "': Wall x2", "Wall xI50"))) and not is_wall("Wall Wrecker")
    assert [count_of(n) for n in ("Wall x 150", "Wall x S", "Wall", "Cannon x4", "Wall x I9")] == [150, 5, 1, 4, 19]
    _hx = "".join(f" {w:08x}" for w in struct.unpack("<6I", 'xx{"a": [1]}'.encode("utf-16-le")))
    assert parcel_json(f"Result: Parcel(0x00000000:{_hx} '...')") == '{"a": [1]}' and parcel_json("") == ""
    # Fill & Switch: full only after 2 real attacks where every storage barely rose
    fb = type("F", (), {"log": lambda *a: None})()
    hit = lambda gain, dmg=60, offer=(400_000, 400_000), dark=5000: (
        setattr(fb, "_offered", offer), setattr(fb, "_dmg", dmg), Bot.note_full(fb, "A", gain, (1, 1, dark)),
        Bot.storages_full(fb, "A"))[-1]
    assert not hit([0, 0, 0], dmg=0) and not hit([0, 0, 0], offer=None) and not hit([300_000, 0, 0])
    assert not hit([0, 0, 0]) and not hit([0, 0, 900], offer=(20_000, 400_000))  # 1 attack / dark rose
    assert not hit([0, 0, 0]) and hit([5_000, 0, 0])  # dark's 2nd attack; +5k of 400k gold = under 5%
    assert not hit([300_000, 0, 0])  # rose again: not full
    # drop lines through any number of points: spread by length; old start/end saves still work
    pth = [[0, 0], [100, 0], [100, 300]]  # 400 long
    assert path_point(pth, 0) == (0, 0) and path_point(pth, 0.25) == (100, 0) and path_point(pth, 1) == (100, 300)
    b = types.SimpleNamespace(spread=Battle.spread, cfg={"realism": True})  # realism mode: random, but always right by the line
    for n in (1, 5, 40):
        got = Battle.spots(b, [[100, 500], [900, 500]], n)
        assert len(got) == n and all(86 <= x <= 914 and 486 <= y <= 514 for x, y in got)
    b.cfg["realism"] = False
    assert Battle.spots(b, [[100, 500], [900, 500]], 3) == [(100, 500), (500, 500), (900, 500)]
    assert path_point(pth, 0.5) == (100, 100) and path_point([[5, 5]], 0.7) == (5, 5)
    assert fixed_path({"deploy_point": [1, 2], "deploy_line_end": [3, 4]}, "deploy_line") == [[1, 2], [3, 4]]
    assert fixed_path({"deploy_point": [1, 2]}, "deploy_line") == [[1, 2], [1, 2]]
    assert fixed_path({"deploy_line": pth, "deploy_point": [9, 9]}, "deploy_line") == pth
    assert fixed_path({}, "deploy_line_2") == []
    # Smart farming on made-up attacks: each takes 60% of the loot + a 600k win bonus in 50 s; 10 s to the first base,
    # 10 s for each one more. Half the bases are poor (0.4M), half rich (3M): the rich ones only are worth it
    recs = [{"t0": i * 100, "time": i * 100 + 20, "home": i * 100 + 70, "search_s": 20, "offered": [1_500_000] * 2,
             "bases": [[200_000] * 2, [1_500_000] * 2], "gain": [1_200_000] * 2, "curve": [[30, 55, 600_000, 600_000]]}
            for i in range(20)]
    recs.append(dict(recs[0], search_s=10, bases=[[1_500_000] * 2]))
    m = farm_model(recs)
    assert m["min"] == 3_000_000 and abs(m["share"] - 0.6) < 0.01 and m["bonus"] == 600_000, m
    full = farm_model([dict(r, gain=[0, 1_200_000]) for r in recs], (True, False))  # gold full: only elixir counts
    assert full["use"] == [1] and full["min"] == 1_500_000 and full["bonus"] == 300_000 and full["share"] == m["share"], full
    assert farm_model(recs, now=[[300_000] * 2] * 60)["min"] <= 600_000, "nothing rich about now: take what there is"
    assert farm_model(recs[:2]) is None
    slow = [[t, d, 900_000, 900_000 - t * 1000] for t, d in ((20, 45), (23, 49), (24, 50), (27, 51))]
    assert not smart_leave(m, slow[:3]) and smart_leave(m, slow)  # only once 50% has been seen twice
    assert not smart_leave(m, [[t, 55, 9e5, 3e6 - t * 90_000] for t in (20, 23, 26)]), "loot still pouring in"
    assert smart_leave(m, [[t, 52, None, None] for t in (20, 23, 26)]), "loot can't be read: the win is in"
    # the phone may only set gameplay settings, each with a value of its type
    assert phone_value("hero_abilities", False) is False and phone_value("loot_gold_threshold", 900000.0) == 900000
    assert phone_value("deploy_speed", "Slow") == "Slow" and phone_value("surrender_damage_threshold", 60) == 60.0
    assert all(phone_value(k, v) is None for k, v in (("emulator_exe_path", "x"), ("adb_path", "x"), ("nope", 1),
               ("hero_abilities", 1), ("loot_gold_threshold", True), ("loot_gold_threshold", -5),
               ("loot_gold_threshold", "5"), ("deploy_speed", "Warp")))
    if wiki_data():  # price -> level, with the discount worked out from the whole list (Hammer Jam / Gold Pass)
        rows = [("Cannon x4", 3000000), ("Mortar x3", 21000000), ("Archer Queen", 380000), ("Laboratoru", 13000000)]
        for f in (1, 0.8, 0.5):
            got = [(n, int(p * f)) for n, p in rows]
            assert infer_discount(got, "home") == f, f
            assert level_for_price(wiki_key("Cannon x4", "home"), 3000000 * f, f) == 20

    # unknown screens: only buttons that close / continue / collect, never a confirmation or anything about money
    g, w = (60, 200, 90), (230, 230, 230)
    btn = lambda *t: (safe_button([(x, 900, 800, c) for x, c in t]) or (None,))[0]
    assert btn(("season rewards", w), ("claim", g)) == "claim" and btn(("contlnue", g)) == "continue"
    assert btn(("confirm exit", w), ("cancel", g), ("okay", g)) is None and btn(("okay", w)) is None  # (not a button)
    assert btn(("special offer", w), ("claim", g)) is None and btn(("500 gems", w), ("later", g)) == "later"
    assert not any(btn((t, g)) for t in ("confirm", "yes", "upgrade", "attack", "train", "buy", "next", "join"))
    # walls whose price isn't in the wiki data (an update, a new discount): found by name on the second look
    wb = type("W", (Bot,), {"__init__": lambda s: None, "log": lambda *a: None, "wall_price": lambda s: 8_000_000})()
    wb._last_name, asked = "A", []
    wb._wall_rows = lambda icon, every_name=False: asked.append(every_name) or ([(6_160_000, 9, (1, 1))] if every_name else [])
    assert wb.wall_rows(None) and asked == [False, True] and wb._wall_seen == {6_160_000}
    assert abs(wb._wall_factor - 0.77) < 1e-9

    frame = np.random.default_rng(0).integers(0, 255, (1080, 1920, 3), dtype=np.uint8)
    frame = cv2.GaussianBlur(frame, (5, 5), 0)
    d = tempfile.mkdtemp()
    try:
        cv2.imwrite(os.path.join(d, "btn.png"), frame[500:560, 800:900])
        v = Vision(d)
        sc, x, y = v.score(frame, "btn")
        assert sc > 0.9 and abs(x - 850) <= 2 and abs(y - 530) <= 2, f"template match {sc, x, y}"
        assert v.find(frame, "nope", 0.8) is None
    finally:
        shutil.rmtree(d)

    g = digit_glyphs()
    assert g is not None, "templates/digits.png missing"
    canvas = np.zeros((40, 12 + 26 * 7), bool)
    for j, ch in enumerate("9524837"):
        canvas[6:34, 6 + j * 26:26 + j * 26] = g[int(ch)] > 0.5
    assert read_digit_blobs(canvas) == 9524837, "digit reader"

    grey = np.full((60, 60, 3), 120, np.uint8)
    red = grey.copy()
    red[:, :] = (30, 30, 220)
    assert icon_empty(grey, 30, 30) and not icon_empty(red, 30, 30), "grey slot detection"

    # the game's data export: ids -> buildings, upgrading = next level, supercharged copies merged
    ex = export_items({"buildings": [{"data": 1000013, "lvl": 17, "timer": 5}, {"data": 1000002, "lvl": 17, "cnt": 2},
                                     {"data": 1000002, "lvl": 17, "cnt": 4, "supercharge": 1}, {"data": 1000010, "lvl": 9}],
                       "heroes2": [{"data": 28000003, "lvl": 35}]})
    assert sorted((r["key"], r["level"], r["count"], r["upgrading"]) for r in ex["home"]) == [
        ("home:elixir collector", 17, 6, False), ("home:mortar", 18, 1, True), ("home:wall", 9, 1, False)], ex
    # walls left: mixed levels, each priced up to the TH16 max (17): 2 x (16: 4M + 17: 5M) = 18M, maxed ones free
    w = walls_left({"hall": 16, "items": [{"key": "home:wall", "level": 15, "count": 2},
                                          {"key": "home:wall", "level": 17, "count": 3}]})
    assert w == ({15: 2, 17: 3}, 17, 2, 18_000_000), w
    assert [(r["key"], r["level"]) for r in ex["builder"]] == [("builder:battle machine", 35)], ex

    if HAVE_TESS and os.path.exists(DEFAULTS["tesseract_path"]):
        pytesseract.pytesseract.tesseract_cmd = DEFAULTS["tesseract_path"]
        img = np.zeros((80, 420, 3), np.uint8)
        cv2.putText(img, "1234567", (10, 60), cv2.FONT_HERSHEY_SIMPLEX, 2, (255, 255, 255), 4)
        got = ocr_number(img, (0, 0, 420, 80), 0, 3)
        assert got == 1234567, f"OCR read {got}"
    print("selftest ok")
