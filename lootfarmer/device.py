"""ADB connection, touch input, zoom/pan and BlueStacks helpers."""
import base64
import ctypes
import os
import queue
import re
import shutil
import struct
import subprocess
import threading
import time

import cv2
import numpy as np

from lootfarmer.config import ADB_ENV, NO_WINDOW, log_file
from lootfarmer.errors import ADBError


# ---------------------------------------------------------------------------
# ADB
# ---------------------------------------------------------------------------

def decode_raw(data):
    """Raw `screencap` output: 12 or 16 byte header (w, h, fmt[, colorspace]) + RGBA.
    Skipping the device-side PNG encode is the single biggest speed/CPU win."""
    if not data or len(data) < 16:
        return None
    w, h = struct.unpack_from("<II", data)
    n = w * h * 4
    if not w or not h or len(data) - n not in (12, 16):
        return None
    rgba = np.frombuffer(data, np.uint8, n, len(data) - n).reshape(h, w, 4)
    return cv2.cvtColor(rgba, cv2.COLOR_RGBA2BGR)


def _pipe_reader(pipe, q):
    for line in iter(pipe.readline, b""):
        q.put(line)
    q.put(None)


class ADB:
    """Screenshots via exec-out raw; input via ONE persistent `adb shell`
    instead of spawning adb.exe for every tap."""

    def __init__(self, path, device):
        self.path, self.device = path, device
        self._sh = self._q = None
        self._n = 0
        self._lock = threading.Lock()
        self._persist_ok = True
        self._persist_fails = 0

    def _cmd(self, *a):
        return [self.path, *(["-s", self.device] if self.device else []), *a]

    def run(self, *a, timeout=15):
        try:
            return subprocess.run(self._cmd(*a), capture_output=True, timeout=timeout, creationflags=NO_WINDOW,
                                  env=ADB_ENV)
        except FileNotFoundError:
            raise ADBError(f"adb.exe not found at '{self.path}'")
        except OSError as e:
            raise ADBError(f"couldn't run adb.exe: {e}")
        except subprocess.TimeoutExpired:
            raise ADBError(f"adb {' '.join(a[:2])} timed out")

    def host(self, *a, timeout=15):
        try:
            r = subprocess.run([self.path, *a], capture_output=True, text=True, timeout=timeout,
                               creationflags=NO_WINDOW, env=ADB_ENV)
        except FileNotFoundError:
            raise ADBError(f"adb.exe not found at '{self.path}'")
        except OSError as e:
            raise ADBError(f"couldn't run adb.exe: {e}")
        except subprocess.TimeoutExpired:
            raise ADBError(f"adb {a[0]} timed out")
        return (r.stdout + r.stderr).strip()

    def devices(self):
        lines = self.host("devices", timeout=10).splitlines()[1:]
        return [p[0] for p in (ln.split() for ln in lines) if len(p) >= 2 and p[1] == "device"]

    def connect(self, target):
        return self.host("connect", target, timeout=10)

    def close_shell(self):
        with self._lock:
            self._kill()

    def _kill(self):
        if self._sh:
            try:
                self._sh.kill()
            except Exception:
                pass
        self._sh = None

    def _persistent(self, cmd, timeout):
        with self._lock:
            if self._sh is None or self._sh.poll() is not None:
                try:
                    self._sh = subprocess.Popen(self._cmd("shell"), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                                stderr=subprocess.STDOUT, creationflags=NO_WINDOW, env=ADB_ENV)
                except OSError as e:
                    raise ADBError(f"couldn't start adb shell: {e}")
                self._q = queue.Queue()
                threading.Thread(target=_pipe_reader, args=(self._sh.stdout, self._q), daemon=True).start()
            self._n += 1
            tag = f"@@{self._n}@@"  # sent as "@@"N"@@" so a tty echo of the command can't match it
            try:
                self._sh.stdin.write(f'{cmd}; echo "@@"{self._n}"@@"\n'.encode())
                self._sh.stdin.flush()
            except OSError:
                self._kill()
                raise ADBError("adb shell closed")
            out, deadline = [], time.time() + timeout
            while True:
                try:
                    line = self._q.get(timeout=max(0.05, deadline - time.time()))
                except queue.Empty:
                    if time.time() >= deadline:
                        self._kill()
                        raise ADBError(f"adb shell timed out ({cmd[:40]})")
                    continue
                if line is None:
                    self._kill()
                    raise ADBError("adb shell disconnected")
                s = line.decode(errors="replace").rstrip("\r\n")
                if tag in s:
                    return "\n".join(out)
                out.append(s)

    def shell(self, cmd, timeout=10):
        if self._persist_ok:
            try:
                out = self._persistent(cmd, timeout)
                self._persist_fails = 0
                return out
            except ADBError:
                self._persist_fails += 1
        r = self.run("shell", cmd, timeout=timeout)
        if r.returncode != 0 and not r.stdout:
            raise ADBError((r.stderr or b"adb shell failed").decode(errors="replace").strip()[:120])
        if self._persist_fails >= 3:  # device answers, persistent shell doesn't: stop using it
            self._persist_ok = False
        return r.stdout.decode(errors="replace")

    def screenshot(self):
        r = self.run("exec-out", "screencap", timeout=20)  # slow while the emulator boots
        img = decode_raw(r.stdout)
        if img is None:
            r = self.run("exec-out", "screencap", "-p", timeout=10)
            img = cv2.imdecode(np.frombuffer(r.stdout, np.uint8), cv2.IMREAD_COLOR) if r.stdout else None
        if img is None:  # adb's own reason ('device offline', "device '...' not found") says what to fix
            why = r.stderr.decode(errors="replace").strip()[:120]
            raise ADBError(f"screenshot failed ({why or 'no image'}) - is the emulator running?")
        return img

    def tap(self, x, y):
        self.shell(f"input tap {int(x)} {int(y)}")

    def swipe(self, x1, y1, x2, y2, ms):
        self.shell(f"input swipe {int(x1)} {int(y1)} {int(x2)} {int(y2)} {int(ms)}", timeout=10 + ms / 1000)

    def back(self):
        self.shell("input keyevent 4")

    def ready(self):
        try:
            return "ok" in self.run("shell", "echo", "ok", timeout=5).stdout.decode(errors="replace")
        except ADBError:
            return False


PAN_DIRS = {"top-left": (1, 1), "top-right": (-1, 1), "bottom-left": (1, -1), "bottom-right": (-1, -1),
            "left": (1, 0), "right": (-1, 0), "top": (0, 1), "bottom": (0, -1)}


def pan_view(adb, where, frame_w=1920):
    """Drag the battle camera as far as it goes towards `where` (e.g. 'top-left' shows the map's top-left edge).
    The game stops at the map edge, so the view is identical every attack and saved drop points line up.
    Slow drags on the open map area (away from the buttons and troop bar) so nothing gets tapped or flung."""
    d = PAN_DIRS.get(where)
    if not d:
        return
    k = frame_w / 1920
    cx, cy, dx, dy = 960 * k, 460 * k, 450 * k * d[0], 270 * k * d[1]
    for _ in range(2):  # two long drags reach the edge (measured: same view as three short ones, in half the time)
        adb.swipe(cx - dx, cy - dy, cx + dx, cy + dy, 300)
        time.sleep(0.15)


BS_CONF = r"C:\ProgramData\BlueStacks_nxt\bluestacks.conf"
# Graphics setups to try, in order, when BlueStacks keeps crashing (typically on the game's loading clouds - a
# graphics-driver crash, e.g. NVIDIA + Vulkan). 0 = leave BlueStacks as the user set it.
GFX_PROFILES = [
    ("as set in BlueStacks", {}),
    ("OpenGL", {"graphics_renderer": "gl", "graphics_engine": "aga", "max_fps": "30"}),
    ("OpenGL + Compatibility", {"graphics_renderer": "gl", "graphics_engine": "legacy", "max_fps": "30"}),
    ("Vulkan + Compatibility", {"graphics_renderer": "vlcn", "graphics_engine": "legacy", "max_fps": "30"}),
]


def bs_conf_set(values):
    """Set bst.instance.<every instance>.<key> in bluestacks.conf. Only while BlueStacks is closed: it rewrites
    the file when it exits. A backup of the first original is kept next to it."""
    if not values or not os.path.exists(BS_CONF):
        return
    if not os.path.exists(BS_CONF + ".lootfarmer-original"):
        shutil.copy2(BS_CONF, BS_CONF + ".lootfarmer-original")
    s = open(BS_CONF, encoding="utf-8").read()
    for key, val in values.items():
        s = re.sub(rf'(bst\.instance\.[^.\n]+\.{key})="[^"]*"', rf'\1="{val}"', s)
    with open(BS_CONF, "w", encoding="utf-8", newline="") as f:
        f.write(s)


def find_device(adb, cfg):
    """Connect to the emulator and pick it: the configured address first, then the ADB ports BlueStacks itself
    lists in bluestacks.conf (another instance / a non-default port). A fresh adb server takes ~2 s to list
    emulators, so it waits a few s. Returns (devices, notes for the log)."""
    targets = [cfg["auto_connect_target"]] if cfg["auto_connect_target"] else []
    try:
        conf = open(BS_CONF, encoding="utf-8").read()
    except OSError:
        conf = ""
    targets += [f"127.0.0.1:{p}" for p in re.findall(r'status\.adb_port="(\d+)"', conf)]
    targets = list(dict.fromkeys(targets))
    notes = []
    for t in targets:
        if f"{t}\toffline" in adb.host("devices", timeout=10):  # a dead connection left over: drop it first
            adb.host("disconnect", t, timeout=10)
        out = adb.connect(t)
        notes.append(f"adb connect {t}: {out}")
        if out.startswith(("connected", "already connected")):
            break
    end = time.time() + 6
    while not (devs := adb.devices()) and time.time() < end:
        time.sleep(1)
    if devs and adb.device not in devs:
        adb.device = next((t for t in targets if t in devs), devs[0])
    if not devs and 'enable_adb_access="0"' in conf:
        notes.append("BlueStacks has ADB turned off: BlueStacks Settings > Advanced > Android Debug Bridge "
                     "(ADB) > on, then press the reconnect button.")
    return devs, notes


_TOUCH = {}


def touch_device(adb):
    """(path, max_x, max_y) of the emulator's multi-touch input device (BlueStacks: 'Virtual Touch'), or None."""
    if "dev" not in _TOUCH:
        dev = None
        try:
            out = adb.shell("getevent -p", timeout=10)
        except ADBError:
            return None  # try again next time
        for block in out.split("add device")[1:]:
            mx = re.search(r"0035\s*:.*?max (\d+)", block)
            my = re.search(r"0036\s*:.*?max (\d+)", block)
            if mx and my:
                dev = (block.split(":", 1)[1].split()[0], int(mx.group(1)), int(my.group(1)))
                break
        _TOUCH["dev"] = dev
    return _TOUCH["dev"]


def touch_ev(adb):
    """Packs one raw input event for this emulator. Its size depends on the Android image: 24 bytes on a 64-bit
    one (BlueStacks Pie64), 16 on a 32-bit one - the wrong size and every touch is garbage."""
    if "ev" not in _TOUCH:
        try:
            abi = adb.shell("getprop ro.product.cpu.abi", timeout=10).strip()
        except ADBError:
            abi = ""
        fmt = "<qqHHI" if "64" in abi or not abi else "<llHHI"
        _TOUCH["ev"] = lambda t, c, v: struct.pack(fmt, 0, 0, t, c, v & 0xFFFFFFFF)
        log_file.info(f"touch events: abi {abi!r} -> {struct.calcsize(fmt)} bytes")
    return _TOUCH["ev"]


def touch_release(adb):
    """Lift every finger on the touch device - a pinch cut short can leave one 'down', and the game then ignores
    the next drag."""
    d = touch_device(adb)
    if not d:
        return
    ev = touch_ev(adb)
    b = b"".join(ev(3, 47, s) + ev(3, 57, -1) for s in range(2)) + ev(1, 330, 0) + ev(0, 0, 0)
    adb.shell(f"echo {base64.b64encode(b).decode()} | base64 -d > {d[0]}", timeout=10)


def zoom_out(adb, times=3, W=1920, H=1080, spread=((460, 900), (1460, 1020))):
    """Two-finger pinch (fingers moving together) = the game's zoom-out, sent straight to the touch device.
    Stops at the game's limit, so extra pinches are harmless. Raw input_event structs are written in one shell
    call per pinch (sendevent costs ~50 ms per event: 3 pinches took 16 s, longer than half the scout timer).
    spread: each finger's start -> end x (swap them to zoom in)."""
    d = touch_device(adb)
    if not d:
        return False
    dev, mx, my = d
    ev = touch_ev(adb)
    for _ in range(times):
        steps = []
        for i in range(9):
            f, b = i / 8, b""
            for slot, (x0, x1) in enumerate(spread):
                b += ev(3, 47, slot) + (ev(3, 57, 100 + slot) if i == 0 else b"")
                b += ev(3, 53, int((x0 + (x1 - x0) * f) / W * mx)) + ev(3, 54, int(480 / H * my))
            b += (ev(1, 330, 1) if i == 0 else b"") + ev(0, 0, 0)  # BTN_TOUCH down with the first frame
            steps.append(b)
        steps.append(ev(3, 47, 0) + ev(3, 57, -1) + ev(3, 47, 1) + ev(3, 57, -1) + ev(1, 330, 0) + ev(0, 0, 0))
        adb.shell("; sleep 0.02; ".join(f"echo {base64.b64encode(s).decode()} | base64 -d > {dev}" for s in steps),
                  timeout=30)
        time.sleep(0.3)
    return True


def fast_taps(adb, pts, gap=0.0, W=1920, H=1080):
    """Taps as raw touch events written straight to the touch device - the device opened once, each tap held
    20 ms (with no hold the game drops some). ~0.05 s a tap instead of ~0.19 s for `input tap`, which starts a
    Java process every time. False if there's no touch device (the caller falls back to `input tap`)."""
    d = touch_device(adb)
    if not d or not pts:
        return False
    dev, mx, my = d
    ev = touch_ev(adb)
    raw = lambda bs: "".join(f"\\{x:03o}" for x in bs)  # printf escapes: exactly 3 octal digits a byte
    up = raw(ev(3, 47, 0) + ev(3, 57, -1) + ev(1, 330, 0) + ev(0, 0, 0))
    cmds = [f"printf '{raw(ev(3, 47, 0) + ev(3, 57, 200 + i % 100) + ev(3, 53, int(x / W * mx)) + ev(3, 54, int(y / H * my)) + ev(1, 330, 1) + ev(0, 0, 0))}' >&3; sleep 0.02; printf '{up}' >&3"
            for i, (x, y) in enumerate(pts)]
    for i in range(0, len(cmds), 30):
        sep = f"; sleep {gap}; " if gap else "; "
        adb.shell(f"exec 3> {dev}; " + sep.join(cmds[i:i + 30]) + "; exec 3>&-", timeout=20 + gap * 30)
    return True


def battery():
    """(percent, plugged_in) from Windows, or None on a PC without a battery."""

    class SPS(ctypes.Structure):
        _fields_ = [("ac", ctypes.c_ubyte), ("flag", ctypes.c_ubyte), ("pct", ctypes.c_ubyte),
                    ("saver", ctypes.c_ubyte), ("life", ctypes.c_ulong), ("full", ctypes.c_ulong)]
    sps = SPS()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(sps)) or sps.pct == 255 or sps.flag & 128:
        return None
    return sps.pct, sps.ac == 1
