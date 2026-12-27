"""The Bot: main loop, plumbing and recovery. Its features live in the mixins beside it."""
import collections
import ctypes
import os
import re
import subprocess
import threading
import time
import traceback

import cv2

from lootfarmer.bot.accounts import Accounts
from lootfarmer.bot.battle import Battle
from lootfarmer.bot.builder_base import BuilderBase
from lootfarmer.bot.screens import Screens
from lootfarmer.bot.upgrades import Upgrades
from lootfarmer.bot.walls import Walls
from lootfarmer.config import HAVE_TESS, LOG_DIR, NO_WINDOW, STATE_LABELS, STATES, log_file, pytesseract, save_config
from lootfarmer.device import GFX_PROFILES, bs_conf_set, find_device
from lootfarmer.errors import Abort, ADBError
from lootfarmer.system import process_running
from lootfarmer.vision import LIST_TABS, Vision, panel_box


# ---------------------------------------------------------------------------
# The bot (runs on its own thread; never touches Tk - talks to the UI via emit)
# ---------------------------------------------------------------------------
class Bot(Screens, Battle, Walls, BuilderBase, Upgrades, Accounts):
    def __init__(self, cfg, adb, emit, mode="farm"):
        # "farm", "loot" (attack only), "walls", "bb_loot" / "bb_farm" (Builder Base only, without / with upgrades)
        self.cfg, self.adb, self.emit, self.mode = cfg, adb, emit, mode
        self.stop_evt = threading.Event()
        self.v = Vision()
        self.stats = dict(attacks=0, skipped=0, walls=0, upgrades=0, switches=0, recoveries=0, errors=0)
        self.hits = {}
        self._last_shot = self._last_preview = 0.0
        self._bank_backoff = {}
        self._rescan_tried = {}  # (account, village) -> when a planner rescan was last attempted
        self._upgrade_backoff = {}
        self._busy_until = {}  # kind -> time: 'only the goblin is free' counts as busy for account rotation
        self._bb_next = {}     # account -> time of its next Builder Base visit
        self._acc_idx = -1
        self.loot = {}        # account -> [gold, elixir, dark, attacks] farmed this session
        # misreads snap to these: tagged accounts, accounts with saved scans, the Supercell ID list's names
        self._names = list(dict.fromkeys([*(cfg.get("account_tags") or {}).values(),
                                          *(k.split(" (")[0] for k in (cfg.get("scans") or {})),
                                          *(a["sc"] for a in cfg.get("sc_accounts") or [] if a.get("sc")),
                                          *(a["game"] for a in cfg.get("sc_accounts") or []
                                            if len(re.sub(r"\W", "", a.get("game") or "")) >= 3)]))
        self._saving_home = None  # account farming for its next home plan target: no Builder Base trips meanwhile
        self._bb_saving = None  # resource the Builder Base plan is saving up (the Star Lab leaves it alone)
        self._view = None  # background zoom + pan for the base being scouted
        self._last_name = None
        self._cur = self._pre = None  # (account, (gold, elixir, dark)) now / just before the attack
        self._switch_streak = 0
        self._rotate_pause_until = 0.0
        self._n_accounts = 0
        self._emu_restarts = []
        self._unreadable = 0
        self.game_relaunches = 0
        self._last_groq = 0.0
        self._groq_paused_until = 0.0
        self._warned = set()
        if HAVE_TESS:
            pytesseract.pytesseract.tesseract_cmd = cfg["tesseract_path"]

    # --- plumbing ---
    def log(self, msg, level="info"):
        getattr(log_file, {"ok": "info", "warn": "warning", "err": "error"}.get(level, "info"))(msg)
        self.emit("log", (level, msg))

    def bump(self, key, n=1):
        self.stats[key] += n
        self.emit("stats", dict(self.stats))

    def sleep(self, s):
        if self.stop_evt.wait(max(0.0, s)):
            raise Abort()

    def shot(self):
        if self.stop_evt.is_set():
            raise Abort()
        self.sleep(self.cfg["min_screenshot_interval"] - (time.time() - self._last_shot))
        frame = self.adb.screenshot()
        self._last_shot = time.time()
        if self._last_shot - self._last_preview > 1.0:
            self._last_preview = self._last_shot
            self.emit("frame", cv2.resize(frame, (960, int(960 * frame.shape[0] / frame.shape[1])),
                                          interpolation=cv2.INTER_AREA))
        return frame

    def find(self, frame, name):
        hit = self.v.find(frame, name, self.cfg["match_confidence"])
        if hit and name in ("attack_button", "bb_attack_button") and not self.v.undimmed(frame, name, hit):
            return None  # a popup/panel is darkening the village: not really on the home screen
        if hit and name == "attack_button" and self.v.find(frame, "bb_attack_button", 0.8):
            return None  # both villages' buttons say 'Battle': the Builder Base's has crossed axes
        return hit

    def tap(self, xy, delay=None):
        if isinstance(xy[0], str):  # top_bar()'s list: open the upgrade panel on that kind's tab, or close it
            return self.toggle_list(xy[1], 1.0 if delay is None else delay)
        self.adb.tap(*xy)
        self.sleep(self.cfg["tap_delay"] if delay is None else delay)

    def toggle_list(self, kind, delay):
        f = self.shot()
        k = f.shape[1] / 1920
        if panel_box(f):
            self.adb.tap(int(1885 * k), int(33 * k))  # its red X
        else:
            self.adb.tap(int(1794 * k), int(960 * k))  # Build
            self.sleep(1.2)
            x, y = LIST_TABS[kind]
            self.adb.tap(int(x * k), int(y * k))
        self.sleep(delay)

    def wait_for(self, name, timeout, poll=0.8):
        end = time.time() + timeout
        while True:
            hit = self.find(self.shot(), name)
            if hit or time.time() >= end:
                return hit
            self.sleep(poll)

    def detect(self, frame):
        if self.find(frame, "reload_game"):  # 'Anyone there?' covers any screen (a dimmed button behind it still
            return None                      # matches): the unknown-screen path reloads the game
        if self.find(frame, "wall_okay_button"):  # an Okay/Cancel dialog covers whatever screen is behind it
            return None
        for name, state in STATES:
            hit = self.find(frame, name)
            if hit:
                self.hits[name] = hit
                return state
        return None

    # --- main loop ---
    def run(self):
        self.log("Farming started.", "ok")
        if self.mode == "loot_rotate" or (self.mode == "farm" and self.cfg["rotate_accounts"]):
            self.list_req = True  # read the Supercell ID list first: accounts added since the last read
        self.emit("stats", dict(self.stats))
        prev, unknown_since, backs, adb_fails, online = "START", None, 0, 0, None
        awake = lambda on: os.name == "nt" and ctypes.windll.kernel32.SetThreadExecutionState(
            0x80000000 | (0x1 if on else 0))  # ES_CONTINUOUS | ES_SYSTEM_REQUIRED: no sleeping while farming
        awake(True)
        try:
            while True:
                try:
                    if getattr(self, "relaunch_req", False):  # asked from the phone
                        self.relaunch_req = False
                        self.recover_game("restart requested from the phone")
                    frame = self.shot()
                    if online is not True:
                        online = True
                        self.emit("device", True)
                    adb_fails = 0
                    if frame.shape[:2] != (1080, 1920):
                        self.fix_resolution(frame)
                        continue
                    self.hits = {}
                    state = self.detect(frame)
                    if state != prev:
                        self.emit("state", STATE_LABELS[state])
                    if state is None:
                        unknown_since = unknown_since or time.time()
                        stuck = time.time() - unknown_since
                        self._lost_since = getattr(self, "_lost_since", None) or time.time()  # (never reset by a tap)
                        lost = time.time() - self._lost_since
                        # the Supercell logo / loading clouds after a (re)start aren't 'stuck': a slow PC can take
                        # minutes there, and relaunching mid-load would just loop
                        loading = time.time() - getattr(self, "_launched_at", 0) < 180
                        if stuck > (180 if loading else self.cfg["watchdog_attack_timeout"]):
                            self.recover_game(f"stuck on an unrecognised screen for {stuck:.0f}s")
                            unknown_since, backs, self._lost_since = None, 0, None
                        elif lost > 300 and not loading:  # taps that seem to work but lead nowhere
                            self.keep_screen(frame, "lost 5 min")
                            self.recover_game("no screen it knows for 5 min")
                            unknown_since, backs, self._lost_since = None, 0, None
                        elif lost > 8 and not loading and self.other_app():
                            unknown_since, backs, self._lost_since = None, 0, None
                        elif self.reload_if_disconnected(frame):
                            unknown_since = None
                        elif self.bb_bonus(self._last_name or "?"):  # the Star Bonus popup (home or Builder
                            unknown_since = None                     # Base) - known, so no need to ask Groq
                        elif self.hero_journey(frame):
                            unknown_since = None
                        elif self.tutorial(frame):  # the redesign's one-off tutorials
                            unknown_since = None
                        elif self.event_chest(frame):  # chest event: open it, take the reward
                            unknown_since = None
                        elif self.loading_screen(frame):  # Supercell logo / loading art / clouds / a live replay
                            self.sleep(1.0)                # of an attack on us: only waiting helps (watchdog still on)
                        elif self.v.find(frame, "replay_return_home", 0.9):  # that replay ended (opening the game
                            self.log("Leaving the replay of an attack on this village.")  # mid-attack shows it)
                            self.tap(self.v.find(frame, "replay_return_home", 0.9), 2.0)
                            unknown_since = None
                        elif self.daily_reward(frame):  # login calendar: claim today's, then close
                            unknown_since = None
                        elif self.hung_room(frame):  # the piggy-bank reward room the game hangs on
                            unknown_since = None
                        elif self.close_popup(frame):  # a window's red X: always just closes it
                            unknown_since = None
                        elif self.v.find(frame, "goblin_gem_prompt", 0.85):  # 'Hey Chief!': pay gems for the
                            self.log("Declining the goblin builder's gem offer (Back).")  # goblin builder - never
                            self.adb.back()
                            self.sleep(1.0)
                        elif self.find(frame, "wall_okay_button"):
                            self.log("Closing an Okay/Cancel dialog with Back (never confirms).")
                            self.adb.back()
                            self.sleep(1.0)
                        elif stuck >= 2 and (state := self.read_screen(frame, backs > 0)):  # by its words
                            if state is not True:
                                unknown_since = None
                                getattr(self, "on_" + state.lower())(frame, prev)
                                prev = state
                                continue
                            state, unknown_since = None, time.time() - 2  # moving on: not stuck (bounded tries + 'lost')
                        elif stuck >= 3 and backs == 0:  # most popups close with Back: try that before asking Groq
                            self.log("Unrecognised screen - pressing Back once (saved as debug_unknown.png).")
                            cv2.imwrite(os.path.join(LOG_DIR, "debug_unknown.png"), frame)
                            self.adb.back()
                            backs += 1
                            self.sleep(1.0)
                        elif (self.groq_on("groq_supervisor") and stuck >= 6 and time.time() - self._last_groq >= 5
                              and (state := self.groq_rescue(frame))):
                            unknown_since = None
                            getattr(self, "on_" + state.lower())(frame, prev)
                            prev = state
                            continue
                        elif stuck > 10 * (backs + 1) and backs < 3:  # also when Groq is down or unsure
                            self.log("Unrecognised screen - pressing Back to clear any popup.", "warn")
                            self.adb.back()
                            backs += 1
                        self.sleep(1.0)
                    else:
                        unknown_since, backs, self._lost_since = None, 0, None
                        self._auto_taps = {}
                        if self.no_progress():
                            continue
                        getattr(self, "on_" + state.lower())(frame, prev)
                    prev = state
                except ADBError as e:
                    adb_fails += 1
                    online = False
                    self.emit("device", False)
                    self.log(f"ADB problem: {e}", "warn")
                    prev = "START"
                    try:
                        self.recover_adb(adb_fails)
                    except Abort:
                        raise
                    except Exception as e2:  # recovery must never kill the loop
                        self.log(f"Recovery error: {e2}", "err")
                        self.sleep(10)
                except Abort:
                    raise
                except Exception:
                    self.bump("errors")
                    self.log("Unexpected error, carrying on:\n" + traceback.format_exc(limit=4), "err")
                    errs = self.__dict__.setdefault("_err_times", collections.deque(maxlen=5))
                    errs.append(time.time())
                    if len(errs) == 5 and errs[-1] - errs[0] < 300:  # the same fault over and over: a fresh
                        errs.clear()                                # start of the game clears whatever caused it
                        try:
                            self.recover_game("5 errors in 5 minutes")
                        except Abort:
                            raise
                        except Exception as e2:
                            self.log(f"Recovery error: {e2}", "err")
                    self.sleep(3)
        except Abort:
            pass
        finally:
            awake(False)
        self.log("Farming stopped.", "ok")
        self.emit("state", "Stopped")

    def close_popups(self):
        """Only clear things that block the Attack button: an Okay/Cancel dialog (Back = Cancel) or the
        builder list (its icon toggles it). A selected wall's button bar doesn't block Attack, so it stays -
        pressing Back there would open the 'quit the game?' dialog."""
        for _ in range(3):
            f = self.shot()
            if self.find(f, "wall_okay_button"):
                self.adb.back()
            elif panel_box(f):
                self.tap(("list", "builder"), 0)
            else:
                return
            self.sleep(0.8)

    # --- recovery ---
    def emulator_restart_allowed(self):
        return self.cfg["watchdog_enabled"] and os.path.isfile(self.cfg["emulator_exe_path"])

    def launch_game(self):
        pkg, act = self.cfg["coc_package_name"], self.cfg["coc_activity_name"]
        self.adb.shell(f"am force-stop {pkg}")
        self.sleep(2)
        if act:
            self.adb.shell(f"am start -n {pkg}/{act}", timeout=20)
        else:
            self.adb.shell(f"monkey -p {pkg} -c android.intent.category.LAUNCHER 1", timeout=20)
        self._launched_at = time.time()
        self.sleep(self.cfg["game_launch_wait"])

    def no_progress(self, minutes=30):
        """Every screen looks familiar, yet nothing gets done (no base looked at, no attack, purchase or switch) for
        half an hour: something changed that it can't see. Fresh start of the game. True if it did that."""
        done = tuple(self.stats[k] for k in ("attacks", "skipped", "walls", "upgrades", "switches"))
        if done != getattr(self, "_done", (None,))[0]:
            self._done = (done, time.time())
        if time.time() - self._done[1] < minutes * 60:
            return False
        self._done = (done, time.time())
        self.keep_screen(self.shot(), "no progress")
        self.recover_game(f"nothing done for {minutes} min")
        return True

    def other_app(self):
        """Another app / Android's home screen in front of the game, twice in a row (checked every 15 s): bring the
        game back. True if it did."""
        if time.time() - getattr(self, "_front_t", 0) < 15:
            return False
        self._front_t = time.time()
        if self.game_in_front() is not False:
            return False
        self.sleep(3)
        if self.game_in_front() is not False:
            return False
        self.recover_game("the game isn't the app on screen")
        return True

    def recover_game(self, reason):
        self.bump("recoveries")
        self.game_relaunches += 1
        self.emit("state", "Recovering")
        if self.game_relaunches > 4 and self.emulator_restart_allowed():  # (a game screen that survives relaunches - a box, an event - isn't fixed by one)
            self.log(f"Recovery: {reason}. Game relaunch didn't help 4 times - restarting the emulator.", "err")
            self.restart_emulator()
            self.game_relaunches = 0
            return
        self.log(f"Recovery: {reason} - relaunching the game.", "err")
        self.launch_game()
        if self.game_relaunches > 2:  # can't escalate: back off so we don't hammer a broken setup
            self.sleep(min(600, 60 * self.game_relaunches))

    def reconnect(self):
        devs, notes = find_device(self.adb, self.cfg)
        for n in notes:
            self.log(n)
        self.emit("devices", devs)
        return self.adb.ready()

    def emulator_crashed(self):
        """BlueStacks' window process is gone (crashed or closed). Restart it; two crashes within 30 min mean this
        graphics setup doesn't work on this PC, so the next one is tried (and kept once it stops crashing)."""
        now = time.time()
        self._crashes = [t for t in getattr(self, "_crashes", []) if now - t < 1800] + [now]
        edit = None
        idx = int(self.cfg.get("gfx_profile", 0))
        if len(self._crashes) >= 2 and idx + 1 < len(GFX_PROFILES):
            idx += 1
            name, values = GFX_PROFILES[idx]
            self.cfg["gfx_profile"] = idx
            save_config(self.cfg)
            self._crashes = []
            self.log(f"BlueStacks keeps crashing - switching its graphics to '{name}' and restarting.", "err")
            edit = lambda: bs_conf_set(values)
        else:
            self.log(f"BlueStacks crashed or was closed ({len(self._crashes)} in 30 min) - restarting it.", "err")
        self.bump("recoveries")
        self.restart_emulator(while_closed=edit)

    def recover_adb(self, fails):
        self.adb.close_shell()
        if self.emulator_restart_allowed() and not process_running(self.cfg["emulator_exe_path"]):
            return self.emulator_crashed()
        try:
            if fails >= 2:
                self.adb.host("kill-server", timeout=10)
                self.adb.host("start-server", timeout=20)
            if self.reconnect():
                self.log("ADB reconnected.", "ok")
                self.emit("device", True)
                return
        except ADBError as e:
            self.log(f"Reconnect failed: {e}", "warn")
        if fails >= 3 and self.emulator_restart_allowed():
            self.bump("recoveries")
            self.restart_emulator()
            return
        self.sleep(min(120, 3 * fails * fails))  # 3s, 12s, 27s... quick first retry

    def fix_resolution(self, frame):
        """Buttons, drop lines and text boxes are all 1920x1080 pixels. The monitor doesn't matter (screenshots
        come from inside the emulator), but BlueStacks' own resolution does: set it back and restart BlueStacks."""
        h, w = frame.shape[:2]
        conf = r"C:\ProgramData\BlueStacks_nxt\bluestacks.conf"
        if getattr(self, "_res_fixed", False) or not self.emulator_restart_allowed() or not os.path.exists(conf):
            self.log(f"The emulator is {w}x{h} but must be 1920x1080: BlueStacks Settings > Display > "
                     "1920x1080, DPI 240, then restart BlueStacks.", "err")
            self.sleep(60)
            return
        self._res_fixed = True
        self.log(f"The emulator is {w}x{h} - setting BlueStacks to 1920x1080 and restarting it.", "warn")

        self.restart_emulator(while_closed=lambda: bs_conf_set({"fb_width": "1920", "fb_height": "1080", "dpi": "240"}))

    def restart_emulator(self, while_closed=None):
        now = time.time()
        self._emu_restarts = [t for t in self._emu_restarts if now - t < 3600]
        if len(self._emu_restarts) >= 3:
            self.log("3 emulator restarts in the last hour - cooling down 15 min before the next one.", "err")
            self.sleep(900)
        self._emu_restarts.append(time.time())
        exe = self.cfg["emulator_exe_path"]
        self.log("Restarting the emulator...", "err")
        self.adb.close_shell()
        subprocess.run(["taskkill", "/IM", os.path.basename(exe), "/T", "/F"], capture_output=True,
                       timeout=20, creationflags=NO_WINDOW)
        self.sleep(5)
        try:  # BlueStacks rewrites its conf on exit, so settings are changed only while it's closed
            bs_conf_set(GFX_PROFILES[min(int(self.cfg.get("gfx_profile", 0)), len(GFX_PROFILES) - 1)][1])
            if while_closed:
                while_closed()
        except OSError as e:
            self.log(f"Couldn't change BlueStacks' settings: {e}", "err")
        subprocess.Popen([exe, *self.cfg["emulator_launch_args"].split()], creationflags=0x00000008)  # detached
        self.sleep(self.cfg["emulator_boot_wait"])
        end = time.time() + self.cfg["adb_ready_timeout"]
        while time.time() < end:
            try:
                if self.reconnect():
                    break
            except ADBError:
                pass
            self.sleep(5)
        else:
            self.log("Emulator didn't come back on ADB in time; will keep trying.", "warn")
            return
        self.emit("device", True)
        for i in range(4):  # Android can still be starting up for a while after ADB answers
            try:
                return self.launch_game()
            except ADBError as e:
                self.log(f"Game launch after the emulator restart failed ({e}) - retrying.", "warn")
                self.sleep(15)
                self.reconnect()
