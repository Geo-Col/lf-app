"""Paths, settings, defaults, config.json and logging."""
import difflib
import glob
import json
import logging
import logging.handlers
import os
import shutil
import threading
import time


try:
    import pytesseract
    HAVE_TESS = True
except ImportError:
    HAVE_TESS = False

# ---------------------------------------------------------------------------
# Paths, constants, config
# ---------------------------------------------------------------------------
APP_VERSION = 91  # bumped by `python bot.py --publish`; friends get an Update button when GitHub has a higher one
APP_ID = "GeoCol.LootFarmer"  # Windows taskbar identity (window + Start menu / desktop shortcuts)
UPDATE_REPO = "Geo-Col/lf-app"  # was Geo-Col/LootFarmer (GitHub redirects the old name)
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # the Loot Farmer folder
LAUNCHER = os.path.join(BASE_DIR, "bot.py")  # what shortcuts and restarts start
TEMPLATE_DIR = os.path.join(BASE_DIR, "templates")
CONFIG_FILE = os.path.join(BASE_DIR, "config.json")
LOG_DIR = os.path.join(BASE_DIR, "logs")  # bot.log, cloudflared.log, debug screenshots, debug reports
DATA_DIR = os.path.join(BASE_DIR, "data")  # attack history + tunnel state
LOG_FILE = os.path.join(LOG_DIR, "bot.log")
ATTACK_LOG = os.path.join(DATA_DIR, "attack_log.jsonl")  # one line per attack: what smart farming learns from
# Shipped inside the bot folder so nothing needs installing (used when the configured path doesn't exist)
BUNDLED = {"adb_path": os.path.join(BASE_DIR, "platform-tools", "adb.exe"),
           "tesseract_path": os.path.join(BASE_DIR, "Tesseract-OCR", "tesseract.exe")}
os.makedirs(TEMPLATE_DIR, exist_ok=True)
NO_WINDOW = 0x08000000 if os.name == "nt" else 0  # no console flash per adb call
# The bot's own adb server port: BlueStacks ships an older adb (HD-Adb.exe), and two adb versions on the usual port
# 5037 kill each other's server over and over ('server version doesn't match this client') - endless disconnects.
ADB_ENV = dict(os.environ, ANDROID_ADB_SERVER_PORT="5038")

BUTTONS = [
    ("attack_button", "Attack! (home screen)"),
    ("find_match_button", "Find a Match"),
    ("confirm_attack_button", "Attack! (green, army screen)"),
    ("next_button", "Next (skip base)"),
    ("surrender_button", "Surrender / End Battle"),
    ("surrender_confirm_button", "Okay (confirm surrender)"),
    ("return_home_button", "Return Home"),
    ("upgrade_more_button", "Upgrade More (wall selected)  - walls"),
    ("upgrade_more_disabled", "Upgrade More greyed out  - walls"),
    ("wall_upgrade_hammers", "Upgrade More bar: double-hammer icon  - walls"),
    ("wall_okay_button", "Upgrade Walls dialog: Okay  - walls"),
    ("confirm_wall_upgrade_button", "Upgrade window: green Confirm  - upgrades"),
    ("building_upgrade_button", "Selected building's Upgrade button  - upgrades"),
    ("switch_account_button", "Blue switch-account button  - accounts"),
    ("supercell_id_header", "Supercell ID panel logo  - accounts"),
    ("lab_picker_title", "Lab 'Choose what to upgrade' title  - upgrades"),
    ("guardians_title", "'Guardians' window title  - upgrades"),
    ("reload_game", "'Anyone there?' disconnect: RELOAD GAME  - recovery"),
    ("bb_boat", "Boat's sail bubble (both villages)  - builder base"),
    ("bb_attack_button", "Builder Base Attack! (axes)  - builder base"),
    ("bb_find_now", "Builder Base Find Now!  - builder base"),
    ("bb_return_home", "Builder Base Return Home  - builder base"),
    ("bb_elixir_bubble", "Builder Base elixir bubble  - builder base"),
    ("bb_gold_bubble", "Builder Base gold bubble  - builder base"),
    ("bb_cart", "Elixir Cart, full (by the dock)  - builder base"),
    ("chest_room", "Chest event: the chest room (left wall)  - events"),
    ("loading_logo", "Loading screen: Clash of Clans logo  - recovery"),
    ("loading_text", "Loading screen: 'Loading' bar text  - recovery"),
    ("popup_close", "A window's red X close button  - recovery"),
    ("all_upgrades_complete", "'All Upgrades Complete' (maxed village)  - upgrades"),
    ("live_replay", "'Live Replay' (an attack on us, shown at login)  - recovery"),
    ("replay_return_home", "Return Home after that replay  - recovery"),
    ("chest_skip", "Chest event: the chest room's Skip  - events"),
    ("chest_continue", "Chest event: reward Continue  - events"),
    ("stuck_pig_room", "Piggy-bank reward room the game hangs on (relaunch)  - recovery"),
    ("daily_reward", "Daily Reward!: the popup's title  - popups"),
    ("daily_claim", "Daily Reward!: the green Claim  - popups"),
    ("event_guide", "Event intro: the event character talking (tap on)  - events"),
    ("reward_recommended", "Pick a Reward: the thumbs-up on the recommended card  - events"),
    ("snack_room", "Snack box: the kitchen table (bowl, right)  - events"),
    ("snack_continue", "Snack box: the item's Continue  - events"),
    ("bb_cart_title", "Elixir Cart window title  - builder base"),
    ("bb_cart_collect", "Elixir Cart green Collect  - builder base"),
    ("bb_bonus_title", "'Star Bonus!' popup title  - builder base"),
    ("bb_bonus_okay", "Star Bonus popup Okay  - builder base"),
    ("bb_gem_bubble", "Gem Mine gem bubble  - builder base"),
    ("bb_clock_bubble", "Clock Tower boost-ready bubble  - builder base"),
    ("bb_free_boost", "Clock Tower 'Free Boost!' button  - builder base"),
    ("bb_boost_title", "'Free Boost!' window title  - builder base"),
    ("bb_boost_button", "'Free Boost!' window green Boost  - builder base"),
]
REQUIRED_BUTTONS = [n for n, _ in BUTTONS[:7]]
OCR_REGIONS = [
    ("loot_gold_region", "Available loot - gold"),
    ("loot_elixir_region", "Available loot - elixir"),
    ("damage_percent_region", "Overall damage %"),
    ("bank_gold_region", "Your storage - gold"),
    ("bank_elixir_region", "Your storage - elixir"),
    ("bank_dark_region", "Your storage - dark elixir"),
]
POINTS = [
    ("deploy_point", "Troop drop point (line start)"),
    ("deploy_line_end", "Troop line end (same side of the base)"),
    ("deploy_point_2", "Troop line 2 start (optional)"),
    ("deploy_line_end_2", "Troop line 2 end (optional)"),
    ("spell_point", "Spell line start (optional)"),
    ("spell_line_end", "Spell line end (optional)"),
]
# Checked in this order; first template above the confidence wins. Overlays
# and more specific screens come before the screens they sit on top of
# (e.g. scouting shows Next AND End Battle, so Next must win).
STATES = [
    ("return_home_button", "END"),
    ("next_button", "SCOUT"),
    ("confirm_attack_button", "ARMY"),
    ("find_match_button", "MENU"),
    ("surrender_button", "BATTLE"),
    ("attack_button", "HOME"),
    ("bb_return_home", "BBEND"),   # started / restarted while on the Builder Base: finish up and sail home
    ("bb_attack_button", "BBHOME"),
]
STATE_LABELS = {
    None: "Unknown screen", "HOME": "Home village", "MENU": "Attack menu", "ARMY": "Army screen",
    "SCOUT": "Scouting base", "BATTLE": "In battle", "CONFIRM": "Surrendering", "END": "Battle over",
    "BBHOME": "Builder Base", "BBEND": "Builder Base battle over",
}

DEFAULTS = {
    "adb_path": r"C:\Program Files\platform-tools\adb.exe",
    "device": "",
    "auto_connect_target": "127.0.0.1:5555",
    "match_confidence": 0.7,
    "min_screenshot_interval": 0.4,
    "tap_delay": 0.5,
    "loot_force_attack": False,
    "loot_gold_threshold": 700000,
    "loot_elixir_threshold": 700000,
    "loot_require_both": False,
    "smart_farm": True,  # skip + surrender by loot per hour, live (attack_log.jsonl); the amounts below = fallback
    "loot_settle_delay": 2.5,
    "loot_recheck_delay": 1.5,
    "loot_max_plausible": 20000000,
    "surrender_damage_threshold": 50,
    "reward_recommended": True,  # 'Pick a Reward!': the game's thumbs-up card (an event's currency) over loot
    "keep_looting_left": 900000,  # gold + elixir still on the base: play on past the surrender point (0 = off)
    "damage_confirm_count": 2,
    "battle_max_wait": 180,
    "damage_stall_seconds": 20,
    "timer_poll_interval": 2.0,
    "hold_deploy": True,
    "deploy_pan": "top-left",  # pan the camera into this corner before deploying ("off" to disable)
    "hero_abilities": True,
    "hero_ability_delay": 10,
    "deploy_spells": False,
    "rotate_accounts": False,
    "stop_when_all_busy": True,
    "accounts": "",
    "hold_ms_per_troop": 120,
    "realism": False,  # troops at random spots along the line, in a varied order and rhythm
    "deploy_speed": "Fastest",  # troop/spell placing: see DEPLOY_SPEEDS
    "matchmaking_settle_delay": 2.0,
    "return_home_delay": 3.0,
    "bank_spend_enabled": False,
    "builder_upgrades_enabled": False,
    "skip_town_hall": True,
    "lab_upgrades_enabled": False,
    "pets_upgrades_enabled": False,
    "builder_base_enabled": False,  # visit the Builder Base on every account: collect, cart, upgrades, daily stars
    "bb_visit_hours": 3,
    "bb_attacks_enabled": True,
    "bb_builder_upgrades": True,
    "bb_lab_upgrades": True,
    "bb_bonus_days": {},  # account -> date its daily Star Bonus was collected (no more attacks that day)
    "bank_spend_threshold": 15000000,
    "walls_trigger": 25000000,  # Walls mode: a storage that reaches this is spent on walls (gold and elixir each on their own)
    "bank_scroll_duration_ms": 600,
    "bank_scroll_delay": 0.6,
    "bank_post_spend_delay": 1.0,
    "watchdog_enabled": True,
    "gfx_profile": 0,  # which GFX_PROFILES entry BlueStacks runs with; moved on automatically after crashes
    "emulator_exe_path": "",
    "emulator_launch_args": "",
    "coc_package_name": "com.supercell.clashofclans",
    "coc_activity_name": "com.supercell.titan.GameApp",
    "watchdog_attack_timeout": 60,
    "game_launch_wait": 25,
    "emulator_boot_wait": 40,
    "adb_ready_timeout": 90,
    "tesseract_path": r"C:\Program Files\Tesseract-OCR\tesseract.exe",
    "ocr_region_padding_px": 4,
    "ocr_min_digits": 3,
    "groq_api_key": "",
    "groq_model": "",
    "use_groq_for_loot": True,
    "use_groq_for_bank": True,
    "groq_supervisor": True,
    "phone_view_enabled": True,
    "phone_view_port": 8765,
    "phone_view_key": "",  # random secret generated on first run; the phone link must include it
    "public_link_enabled": True,  # needs cloudflared.exe next to bot.py
    "coords": {},
    "ocr_regions": {},
    "fixed_points": {},
}

# Troop / spell placing speed: (pause between taps, pause after picking a card) in seconds. 'Fastest' = the army
# down in ~1 s; slower ones help a slow PC / emulator that drops taps.
DEPLOY_SPEEDS = {"Fastest": (0.0, 0.1), "Fast": (0.05, 0.15), "Normal": (0.12, 0.25), "Slow": (0.25, 0.4)}
# (group, blurb, [(key, label, type)]) - type: bool/int/float/str/"secret", or a tuple of choices (dropdown)
SETTINGS = [
    ("Loot", "Which bases are worth attacking.", [
        ("loot_force_attack", "Attack every base (skip loot check)", bool),
        ("loot_require_both", "Require gold AND elixir (off = either)", bool),
        ("smart_farm", "Smart farming (learns the best skip + surrender)", bool),
        ("loot_gold_threshold", "Minimum gold", int),
        ("loot_elixir_threshold", "Minimum elixir", int),
        ("loot_settle_delay", "Wait before first read (s)", float),
        ("loot_recheck_delay", "Wait after Next (s)", float),
        ("loot_max_plausible", "Ignore reads above", int),
    ]),
    ("Battle", "Deploying and surrendering.", [
        ("deploy_spells", "Also drop spells at the drop point", bool),
        ("realism", "Realism anti-ban (random placing)", bool),
        ("deploy_speed", "Troop & spell placing speed", tuple(DEPLOY_SPEEDS)),
        ("deploy_pan", "Camera corner before deploying", ("top-left", "top-right", "bottom-left", "bottom-right", "off")),
        ("hero_abilities", "Use hero abilities", bool),
        ("hero_ability_delay", "Abilities after deploying (s)", float),
        ("hold_deploy", "Hold-to-deploy (single drop spot only)", bool),
        ("surrender_damage_threshold", "Surrender at damage %", float),
        ("reward_recommended", "Battle reward: take the event currency", bool),
        ("keep_looting_left", "Play on while loot left is over", int),
        ("damage_confirm_count", "Damage reads in a row", int),
        ("damage_stall_seconds", "Surrender if damage stalls for (s)", float),
        ("battle_max_wait", "Surrender after (s) regardless", float),
        ("timer_poll_interval", "Damage check every (s)", float),
        ("hold_ms_per_troop", "Hold time per troop (ms)", int),
    ]),
    ("Upgrades", "From the home screen: free builders and the lab take the most expensive thing you can "
                 "afford; walls use storage above the threshold.", [
        ("builder_upgrades_enabled", "Builders: upgrade buildings / heroes", bool),
        ("skip_town_hall", "Never upgrade the Town Hall (don't rush)", bool),
        ("lab_upgrades_enabled", "Lab: research troops / spells", bool),
        ("pets_upgrades_enabled", "Pet House: upgrade pets", bool),
        ("bank_spend_enabled", "Buy walls when storage is full", bool),
        ("bank_spend_threshold", "Spend when storage >=", int),
        ("walls_trigger", "Walls mode: spend a storage at", int),
        ("bank_scroll_duration_ms", "List swipe duration (ms)", int),
        ("bank_scroll_delay", "Pause after swipe (s)", float),
        ("bank_post_spend_delay", "Pause after purchase (s)", float),
    ]),
    ("Builder Base", "Each account gets a visit by boat: collect the collectors and the Elixir Cart, then the "
                     "switches below. Same on/off as the dashboard's Builder Base switch.", [
        ("builder_base_enabled", "Visit the Builder Base", bool),
        ("bb_attacks_enabled", "Attack until the daily Star Bonus", bool),
        ("bb_builder_upgrades", "Builders: upgrade buildings / Battle Machine", bool),
        ("bb_lab_upgrades", "Star Lab: research", bool),
        ("bb_visit_hours", "Revisit each account every (h)", float),
    ]),
    ("Accounts", "When every enabled builder + lab slot is busy (and walls are spent), switch to the next "
                 "Supercell ID account. All busy everywhere = keep farming here and re-check in 30 min.", [
        ("rotate_accounts", "Rotate accounts", bool),
        ("stop_when_all_busy", "Stop the bot when every account is busy", bool),
        ("accounts", "Only these (blank = all)", str),
    ]),
    ("Recovery", "Game relaunch is always on. Emulator restart needs the .exe path.", [
        ("watchdog_enabled", "Allow emulator restart", bool),
        ("gfx_profile", "BlueStacks graphics fallback (0 = as set; rises after crashes)", int),
        ("emulator_exe_path", "Emulator .exe", str),
        ("emulator_launch_args", "Emulator launch args", str),
        ("coc_package_name", "Game package", str),
        ("coc_activity_name", "Game activity", str),
        ("watchdog_attack_timeout", "Stuck-screen timeout (s)", float),
        ("game_launch_wait", "Game load wait (s)", float),
        ("emulator_boot_wait", "Emulator boot wait (s)", float),
        ("adb_ready_timeout", "ADB ready timeout (s)", float),
    ]),
    ("Engine", "Recognition, OCR and connection.", [
        ("groq_supervisor", "Groq fixes unknown screens and popups", bool),
        ("use_groq_for_loot", "Groq reads base loot (Tesseract backup)", bool),
        ("use_groq_for_bank", "Groq reads your storage (Tesseract backup)", bool),
        ("match_confidence", "Button match confidence (0-1)", float),
        ("min_screenshot_interval", "Min gap between screenshots (s)", float),
        ("tap_delay", "Pause after button tap (s)", float),
        ("ocr_region_padding_px", "OCR box padding (px)", int),
        ("ocr_min_digits", "OCR minimum digits", int),
        ("tesseract_path", "tesseract.exe", str),
        ("phone_view_enabled", "Phone live view (restart app to apply)", bool),
        ("phone_view_port", "Phone view port", int),
        ("public_link_enabled", "Public phone link (restart app)", bool),
        ("adb_path", "adb.exe", str),
        ("auto_connect_target", "Auto-connect address", str),
        ("groq_api_key", "Groq API key", "secret"),
        ("groq_model", "Groq vision model", str),
    ]),
]

# 1920x1080 boxes of the redesigned UI (Oct 2026): storage bars top-right, available loot top-left while scouting
NEW_UI_REGIONS = {"bank_gold_region": [1446, 22, 1924, 95], "bank_elixir_region": [1508, 98, 1907, 165],
                  "bank_dark_region": [1610, 170, 1840, 235], "loot_gold_region": [81, 135, 405, 180],
                  "loot_elixir_region": [81, 186, 405, 232]}
RUNTIME_KEYS = ("rotation_accounts", "ui_v", "scans", "plans", "account_tags", "_last_account_idx", "loot_rate", "line_view", "ui_mode",
                "sc_of_tag", "shortcuts_v", "sc_accounts", "lifetime_loot")  # saved by the bot, not settings
# Rarely-touched tuning: shown under 'Show advanced settings'
ADVANCED = {"loot_settle_delay", "loot_recheck_delay", "loot_max_plausible", "hold_deploy", "damage_confirm_count",
            "timer_poll_interval", "hold_ms_per_troop",
            "bank_scroll_duration_ms", "bank_scroll_delay", "bank_post_spend_delay", "gfx_profile",
            "emulator_launch_args", "coc_package_name", "coc_activity_name", "watchdog_attack_timeout",
            "game_launch_wait", "emulator_boot_wait", "adb_ready_timeout", "match_confidence",
            "min_screenshot_interval", "tap_delay", "ocr_region_padding_px", "ocr_min_digits", "tesseract_path",
            "phone_view_port", "adb_path", "auto_connect_target", "groq_model"}
_cfg_lock = threading.Lock()


def load_config():
    cfg, err = json.loads(json.dumps(DEFAULTS)), None
    try:
        if os.path.exists(CONFIG_FILE):
            with open(CONFIG_FILE, encoding="utf-8") as f:
                cfg.update(json.load(f))
    except Exception as e:  # keep a copy: the next save would otherwise replace it with defaults
        try:
            shutil.copy2(CONFIG_FILE, CONFIG_FILE + ".broken")
        except OSError:
            pass
        err = f"config.json couldn't be read ({e}); running on defaults. The old file is kept as config.json.broken."
    for k in [k for k in cfg if k not in DEFAULTS and k not in RUNTIME_KEYS]:
        del cfg[k]  # settings of removed features: dropped on the next save
    tagged = set((cfg.get("account_tags") or {}).values())
    misread = lambda a: a not in tagged and difflib.get_close_matches(a, tagged, 1, 0.75)
    for k in ("scans", "plans", "bb_bonus_days"):  # nothing filed under an unreadable / misread account name
        cfg[k] = {a: v for a, v in (cfg.get(k) or {}).items() if a not in ("", "?") and not misread(a)}
    for k in ("coords", "ocr_regions", "fixed_points"):
        cfg[k] = cfg.get(k) or {}
    if cfg.get("ui_v", 0) < 2:  # Clash's October 2026 redesign moved the numbers: these boxes are the same for everyone
        cfg["ocr_regions"].update(NEW_UI_REGIONS)
        cfg["ui_v"] = 2
    for k, path in BUNDLED.items():
        if not (cfg.get(k) and os.path.exists(cfg[k])) and os.path.exists(path):
            cfg[k] = path
    cfg["bb_bonus_days"] = dict(cfg.get("bb_bonus_days") or {})
    player = r"C:\Program Files\BlueStacks_nxt\HD-Player.exe"
    if not os.path.isfile(cfg.get("emulator_exe_path") or "") and os.path.isfile(player):
        cfg["emulator_exe_path"] = player  # so crash recovery can restart BlueStacks
    return cfg, err


def save_config(cfg):
    """Atomic write: a kill mid-save can't corrupt config.json. The day's first save keeps yesterday's file in
    backups/ (last 7 days), so settings / drop lines / plans can always be got back."""
    with _cfg_lock:
        try:
            bdir = os.path.join(BASE_DIR, "backups")
            day = os.path.join(bdir, f"config-{time.strftime('%Y-%m-%d')}.json")
            if os.path.exists(CONFIG_FILE) and not os.path.exists(day):
                os.makedirs(bdir, exist_ok=True)
                shutil.copy2(CONFIG_FILE, day)
                for old in sorted(f for f in os.listdir(bdir) if f.startswith("config-"))[:-7]:
                    os.remove(os.path.join(bdir, old))
        except OSError:
            pass  # a backup problem must never stop the save
        tmp = CONFIG_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
        for i in range(10):  # antivirus / OneDrive can hold the file for a moment
            try:
                return os.replace(tmp, CONFIG_FILE)
            except PermissionError:
                if i == 9:
                    raise
                time.sleep(0.3)


def tpath(name):
    return os.path.join(TEMPLATE_DIR, f"{name}.png")


def _move_old_files():
    """Older versions kept logs and data loose in the main folder: move them into logs/ and data/ (once).
    A file that's in use (e.g. a running tunnel's log) just stays where it is."""
    os.makedirs(LOG_DIR, exist_ok=True)
    os.makedirs(DATA_DIR, exist_ok=True)
    moves = [(n, LOG_DIR) for n in ("bot.log", "bot.log.1", "bot.log.2", "cloudflared.log", "debug_report.zip",
                                   "groq_screens")]
    moves += [(os.path.basename(p), LOG_DIR) for p in glob.glob(os.path.join(BASE_DIR, "debug_*.png"))]
    moves += [("attack_log.jsonl", DATA_DIR), ("tunnel.json", DATA_DIR)]
    for name, to in moves:
        old, new = os.path.join(BASE_DIR, name), os.path.join(to, name)
        if not os.path.exists(old):
            continue
        try:
            if not os.path.exists(new):
                shutil.move(old, new)
            elif to == LOG_DIR and os.path.isfile(old):  # a newer copy is already in logs/: the old one goes
                os.remove(old)
        except OSError:
            pass


_move_old_files()
log_file = logging.getLogger("lootfarmer")
log_file.setLevel(logging.INFO)
_fh = logging.handlers.RotatingFileHandler(LOG_FILE, maxBytes=2_000_000, backupCount=2, encoding="utf-8")
_fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
log_file.addHandler(_fh)
