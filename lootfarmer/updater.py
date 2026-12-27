"""Publishing, self-update, share/update packages and the PC blocklist."""
import glob
import hashlib
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile

from lootfarmer import config
from lootfarmer.config import APP_VERSION, BASE_DIR, DEFAULTS, TEMPLATE_DIR, UPDATE_REPO, load_config, log_file
from lootfarmer.gamedata import WIKI_DIR


PACKAGES = ("opencv-python", "Pillow", "numpy", "sv-ttk", "pytesseract", "groq")


def bundle_python():
    """A portable copy of this PC's Python (a normal Windows install runs from any folder) with only the bot's
    modules in it, built in the temp folder. Returns its path."""
    out = os.path.join(tempfile.gettempdir(), "lootfarmer_python")
    shutil.rmtree(out, ignore_errors=True)
    skip = {"site-packages", "test", "idlelib", "__pycache__", "Doc", "Scripts", "include", "libs", "Tools",
            "ensurepip", "lib2to3", "tkinter/test", "turtledemo"}
    shutil.copytree(sys.base_prefix, out, ignore=lambda d, names: [n for n in names if n in skip])
    subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--no-warn-script-location", "--target",
                    os.path.join(out, "Lib", "site-packages"), "opencv-python-headless",  # no GUI/video: smaller
                    *(p for p in PACKAGES if p != "opencv-python")], check=True)
    for f in glob.glob(os.path.join(out, "Lib", "site-packages", "cv2", "opencv_videoio_ffmpeg*.dll")):
        os.remove(f)  # video decoding: never used (30 MB)
    return out


def make_package():
    """LootFarmer_share.zip for a friend: bot + templates + setup, with a config stripped of anything personal
    (API key, phone-link secret, device, paths, account names). Setup.bat fills the paths in on their PC."""
    cfg, _ = load_config()
    shared = {k: cfg.get(k, v) for k, v in DEFAULTS.items()}  # drops leftovers from the old bot
    shared.update(groq_api_key="", phone_view_key="", device="", accounts="", emulator_exe_path="",
                  adb_path="", tesseract_path="",  # -> the bundled copies in the folder
                  auto_connect_target=DEFAULTS["auto_connect_target"], watchdog_enabled=False)
    out = os.path.join(BASE_DIR, "LootFarmer_share.zip")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in ("bot.py", "setup.ps1", "Setup.bat", "README.txt"):
            z.write(os.path.join(BASE_DIR, f), f"LootFarmer/{f}")
        for folder in ("Tesseract-OCR", "platform-tools"):  # bundled tools: nothing to install
            for root, _, files in os.walk(os.path.join(BASE_DIR, folder)):
                for f in files:
                    full = os.path.join(root, f)
                    z.write(full, "LootFarmer/" + os.path.relpath(full, BASE_DIR).replace(os.sep, "/"))
        py = bundle_python()  # Python + the bot's modules inside the folder: no install, no pip on their PC
        for root, _, files in os.walk(py):
            for f in files:
                full = os.path.join(root, f)
                z.write(full, "LootFarmer/python/" + os.path.relpath(full, py).replace(os.sep, "/"))
        for f in sorted(os.listdir(TEMPLATE_DIR)):
            if f.endswith(".png") and not f.startswith("old_"):
                z.write(os.path.join(TEMPLATE_DIR, f), f"LootFarmer/templates/{f}")
        for f in published_files():
            if f.startswith(("wiki/", "lootfarmer/")):
                z.write(os.path.join(BASE_DIR, f), f"LootFarmer/{f}")
        z.writestr("LootFarmer/config.json", json.dumps(shared, indent=2))
    print(f"Created {out}")


PUBLISHED = ("bot.py", "setup.ps1", "Setup.bat", "README.txt", ".gitignore", ".gitattributes", "blocked.txt")
BLOCKED_PCS = ("elliots-macbook-air",)  # PCs not allowed to run Loot Farmer (also blocked.txt, here and on GitHub)


def pc_names():
    """This PC's names, normalised ('Elliots-MacBook-Air.local' -> 'elliots-macbook-air')."""
    names = {os.environ.get("COMPUTERNAME", ""), socket.gethostname(), platform.node()}
    return {re.sub(r"[\s_]+", "-", n.strip().lower()).removesuffix(".local") for n in names if n}


def pc_blocked(remote=True):
    """True if this PC is on the blocklist: the built-in one, blocked.txt in the folder, or blocked.txt on GitHub
    (so a name can be added without a new version). remote=False: local lists only (instant, before the window)."""
    lines = list(BLOCKED_PCS)
    try:
        lines += open(os.path.join(BASE_DIR, "blocked.txt"), encoding="utf-8").read().splitlines()
    except OSError:
        pass
    try:
        lines += fetch("blocked.txt", timeout=6).decode("utf-8", "replace").splitlines() if remote else []
    except Exception:
        pass
    blocked = {re.sub(r"[\s_]+", "-", ln.split("#")[0].strip().lower()).removesuffix(".local") for ln in lines}
    return bool(pc_names() & (blocked - {""}))


def published_files():
    """Everything an update carries: the code, setup files and templates. Never config.json / logs / tools."""
    files = [f for f in PUBLISHED if os.path.exists(os.path.join(BASE_DIR, f))]
    for root, _, names in os.walk(os.path.join(BASE_DIR, "lootfarmer")):  # the code
        files += sorted(os.path.relpath(os.path.join(root, n), BASE_DIR).replace(os.sep, "/")
                        for n in names if n.endswith(".py"))
    files += sorted(f"templates/{f}" for f in os.listdir(TEMPLATE_DIR) if f.endswith(".png"))
    if os.path.isdir(WIKI_DIR):  # the upgrade planner's wiki data + building pictures
        files += ["wiki/buildings.json"] * os.path.exists(os.path.join(WIKI_DIR, "buildings.json"))
        icons = os.path.join(WIKI_DIR, "icons")
        files += sorted(f"wiki/icons/{f}" for f in (os.listdir(icons) if os.path.isdir(icons) else [])
                        if f.endswith(".png"))
        ui = os.path.join(WIKI_DIR, "ui")  # the app's own Clash icons (sidebar, modes, tiles)
        files += sorted(f"wiki/ui/{f}" for f in (os.listdir(ui) if os.path.isdir(ui) else [])
                        if f.endswith((".png", ".ico")))
    return files


def file_hash(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def fetch(path, timeout=20, ref="main"):
    url = f"https://raw.githubusercontent.com/{UPDATE_REPO}/{ref}/{path}?t={int(time.time())}"
    with urllib.request.urlopen(urllib.request.Request(url, headers={"Cache-Control": "no-cache"}),
                                timeout=timeout) as r:
        return r.read()


def check_update():
    """The published manifest if GitHub has a newer version than this copy, else None."""
    try:
        man = json.loads(fetch("manifest.json"))
        return man if int(man.get("version", 0)) > APP_VERSION else None
    except Exception as e:
        log_file.info(f"Update check failed: {e}")
        return None


def apply_update(man):
    """Download only the files whose hash differs, check each against the manifest, then swap them in.
    config.json and anything not in the manifest are left alone. Returns the number of files updated."""
    changed = {}
    for path, digest in man["files"].items():
        if ".." in path or path.startswith(("/", "\\")) or path == "config.json":
            continue  # never write outside the bot folder or over the user's settings
        local = os.path.join(BASE_DIR, path)
        if os.path.exists(local) and file_hash(local) == digest:
            continue
        data = fetch(path.replace(" ", "%20"), ref=man.get("ref", "main"))
        if hashlib.sha256(data).hexdigest() != digest:
            raise RuntimeError(f"{path}: download didn't match the published file - try again")
        changed[path] = data
    for path, data in changed.items():  # all downloaded and verified first, then written
        local = os.path.join(BASE_DIR, path)
        os.makedirs(os.path.dirname(local), exist_ok=True)
        tmp = local + ".new"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, local)
    return len(changed)


def list_versions(limit=30):
    """Published versions, newest first: [(version, date, message, commit)]. Every publish commits manifest.json,
    so its history is the version history."""
    url = f"https://api.github.com/repos/{UPDATE_REPO}/commits?path=manifest.json&per_page={limit}"
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "LootFarmer"}), timeout=20) as r:
        commits = json.load(r)
    out = []
    for c in commits:
        try:
            man = json.loads(fetch("manifest.json", ref=c["sha"]))
        except Exception:
            continue
        out.append((int(man.get("version", 0)), c["commit"]["committer"]["date"][:10],
                    c["commit"]["message"].splitlines()[0][:60], c["sha"]))
    return out


def install_version(sha):
    """Put this folder's files back to a published snapshot (settings untouched). Returns files changed."""
    man = json.loads(fetch("manifest.json", ref=sha))
    man["ref"] = sha
    return apply_update(man)


def publish(message):
    """Bump APP_VERSION, write manifest.json and push the published files to GitHub (git must be signed in)."""
    src = open(config.__file__, encoding="utf-8").read()  # APP_VERSION lives in config.py
    new_version = APP_VERSION + 1
    src = re.sub(r"^APP_VERSION = \d+", f"APP_VERSION = {new_version}", src, count=1, flags=re.M)
    with open(config.__file__, "w", encoding="utf-8") as f:
        f.write(src)
    man = {"version": new_version, "files": {p: file_hash(os.path.join(BASE_DIR, p)) for p in published_files()}}
    with open(os.path.join(BASE_DIR, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(man, f, indent=1)
    git = lambda *a: subprocess.run(["git", *a], cwd=BASE_DIR, check=True)
    if not os.path.isdir(os.path.join(BASE_DIR, ".git")):
        git("init", "-b", "main")
        git("remote", "add", "origin", f"https://github.com/{UPDATE_REPO}.git")
    git("add", "manifest.json", *published_files())
    git("commit", "-m", message or f"Update to version {new_version}")
    git("push", "-u", "origin", "main")
    print(f"Published version {new_version} ({len(man['files'])} files). Friends will see an Update button.")


def make_update():
    """LootFarmer_update.zip for a friend who's already set up: only the code + templates. No config.json (keeps
    their drop lines, settings and account setup; new settings get their defaults) and no bundled tools."""
    out = os.path.join(BASE_DIR, "LootFarmer_update.zip")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in ("bot.py", "setup.ps1", "Setup.bat", "README.txt"):
            z.write(os.path.join(BASE_DIR, f), f"LootFarmer/{f}")
        for f in sorted(os.listdir(TEMPLATE_DIR)):
            if f.endswith(".png") and not f.startswith("old_"):
                z.write(os.path.join(TEMPLATE_DIR, f), f"LootFarmer/templates/{f}")
        for f in published_files():
            if f.startswith(("wiki/", "lootfarmer/")):
                z.write(os.path.join(BASE_DIR, f), f"LootFarmer/{f}")
        z.writestr("LootFarmer/HOW TO UPDATE.txt", "\r\n".join([
            "1. Close Loot Farmer.",
            "2. Copy everything in this LootFarmer folder into your existing LootFarmer folder, and choose",
            "   'Replace the files in the destination'.",
            "   Your settings, drop lines and accounts (config.json) are NOT in this update, so they're kept.",
            "3. Open Loot Farmer again. New settings appear with sensible defaults - check the Settings tab.", ""]))
    print(f"Created {out}")
