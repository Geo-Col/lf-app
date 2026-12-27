"""Windows helpers: processes, cloudflared, shortcuts, single instance."""
import ctypes
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

from lootfarmer.config import APP_ID, LAUNCHER, NO_WINDOW, log_file
from lootfarmer.gamedata import WIKI_DIR


def process_running(exe):
    try:
        out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {os.path.basename(exe)}", "/NH"], capture_output=True,
                             text=True, timeout=15, creationflags=NO_WINDOW).stdout
    except Exception:
        return True  # can't tell: assume it's running rather than kill a working emulator
    return os.path.basename(exe).lower() in out.lower()


def get_cloudflared(exe):
    """Download cloudflared (Cloudflare's own release on GitHub) and keep it only if Windows says it's validly
    signed by Cloudflare - the same check Setup does. True when it's in place."""
    url = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"
    tmp = exe + ".download"
    log_file.info("cloudflared.exe is missing (needed for the Anywhere link) - downloading it from Cloudflare.")
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "LootFarmer"}),
                                    timeout=120) as r, open(tmp, "wb") as f:
            shutil.copyfileobj(r, f)
        ps = ("$s = Get-AuthenticodeSignature -LiteralPath $env:LF_EXE; "
              "if ($s.Status -eq 'Valid' -and $s.SignerCertificate.Subject -like '*Cloudflare*') { 'ok' }")
        ok = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                            timeout=60, creationflags=NO_WINDOW, env=dict(os.environ, LF_EXE=tmp)).stdout.strip()
        if ok != "ok":
            os.remove(tmp)
            log_file.warning("The downloaded cloudflared.exe isn't signed by Cloudflare - deleted it. The Anywhere "
                             "link stays off.")
            return False
        os.replace(tmp, exe)
        log_file.info("cloudflared.exe downloaded (signed by Cloudflare).")
        return True
    except Exception as e:
        try:
            os.remove(tmp)
        except OSError:
            pass
        log_file.warning(f"Couldn't download cloudflared.exe ({e}) - the Anywhere link stays off. Run Setup.bat to "
                         "install it, or check that antivirus isn't removing it.")
        return False


SHORTCUT_PS = r"""
param([string]$Bot, [string]$PyW, [string]$Ico, [string]$AppId)
Add-Type -TypeDefinition @'
using System; using System.Runtime.InteropServices;
[ComImport, Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IPropertyStore { int GetCount(out uint c); int GetAt(uint i, out PROPERTYKEY k);
  int GetValue(ref PROPERTYKEY k, out PROPVARIANT v); int SetValue(ref PROPERTYKEY k, ref PROPVARIANT v); int Commit(); }
[StructLayout(LayoutKind.Sequential, Pack = 4)] public struct PROPERTYKEY { public Guid fmtid; public uint pid; }
[StructLayout(LayoutKind.Explicit)] public struct PROPVARIANT { [FieldOffset(0)] public ushort vt; [FieldOffset(8)] public IntPtr p; }
public static class Aumid {
  [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
  static extern int SHGetPropertyStoreFromParsingName(string path, IntPtr bc, int flags, ref Guid iid, out IPropertyStore ps);
  public static void Set(string lnk, string id) {
    Guid iid = new Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"); IPropertyStore ps;
    if (SHGetPropertyStoreFromParsingName(lnk, IntPtr.Zero, 2, ref iid, out ps) != 0) return;
    PROPERTYKEY k = new PROPERTYKEY { fmtid = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"), pid = 5 };
    PROPVARIANT v = new PROPVARIANT { vt = 31, p = Marshal.StringToCoTaskMemUni(id) };
    ps.SetValue(ref k, ref v); ps.Commit(); Marshal.ReleaseComObject(ps); } }
'@
$ws = New-Object -ComObject WScript.Shell
$pinned = Join-Path $env:APPDATA "Microsoft\Internet Explorer\Quick Launch\User Pinned\TaskBar"
$links = @((Join-Path ([Environment]::GetFolderPath("Desktop")) "Loot Farmer.lnk"),
           (Join-Path ([Environment]::GetFolderPath("Programs")) "Loot Farmer.lnk"))
if (Test-Path $pinned) { $links += Get-ChildItem $pinned -Filter *.lnk | ForEach-Object { $_.FullName } }
foreach ($l in $links) {
  $isOurs = $false
  if (Test-Path $l) { $s = $ws.CreateShortcut($l); $isOurs = ($s.Arguments -like "*bot.py*") -or ($s.TargetPath -like "*bot.py") }
  elseif ($l -notlike "$pinned*") { $isOurs = $true }  # desktop / Start menu: create it
  if (-not $isOurs) { continue }
  $s = $ws.CreateShortcut($l); $s.TargetPath = $PyW; $s.Arguments = '"' + $Bot + '"'
  $s.WorkingDirectory = Split-Path $Bot; $s.IconLocation = $Ico; $s.Description = "Loot Farmer"; $s.Save()
  [Aumid]::Set($l, $AppId); "ok $l"
}
"""


def fix_shortcuts():
    """Desktop + Start menu + pinned taskbar shortcuts that start this bot.py: the King icon and the app's taskbar
    identity (so the running window groups under it, not under Python). Windows only; quietly does nothing else."""
    pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    ico = os.path.join(WIKI_DIR, "ui", "app.ico")
    if os.name != "nt" or not os.path.isfile(pyw) or not os.path.isfile(ico):
        return False
    ps1 = os.path.join(tempfile.gettempdir(), "lootfarmer_shortcuts.ps1")
    with open(ps1, "w", encoding="utf-8-sig") as f:
        f.write(SHORTCUT_PS)
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps1, "-Bot",
                        LAUNCHER, "-PyW", pyw, "-Ico", ico, "-AppId", APP_ID],
                       capture_output=True, text=True, timeout=90, creationflags=NO_WINDOW)
    log_file.info("shortcuts: " + (" | ".join(r.stdout.split()) or r.stderr.strip()[-300:]))
    return r.returncode == 0


def single_instance():
    """A machine-wide lock so only one Loot Farmer drives the emulator. Waits a few seconds first, so the
    Restart / Update buttons (new copy starts while the old one closes) still work. None = another is running."""
    if os.name != "nt":
        return True
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype = ctypes.c_void_p
    k32.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p)
    k32.CloseHandle.argtypes = (ctypes.c_void_p,)
    for _ in range(20):
        h = k32.CreateMutexW(None, False, "Local\\LootFarmerBot")
        if h and ctypes.get_last_error() != 183:  # 183 = ERROR_ALREADY_EXISTS
            return h
        if h:
            k32.CloseHandle(h)
        time.sleep(0.5)
    return None
