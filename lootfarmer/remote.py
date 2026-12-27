"""Phone control page and the Anywhere link (cloudflared tunnel)."""
import ctypes
import http.server
import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request

from lootfarmer.config import DATA_DIR, LOG_DIR, NO_WINDOW, SETTINGS, log_file
from lootfarmer.gamedata import WIKI_DIR


# ---------------------------------------------------------------------------
# Phone view: web page (live screen, stats, controls, settings), shared through the Anywhere link
# ---------------------------------------------------------------------------
PHONE_PAGE = """<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#121418"><title>Loot Farmer</title><style>
*{box-sizing:border-box}body{margin:0;background:#121418;color:#e9e9ec;font:15px system-ui,-apple-system,"Segoe UI",sans-serif}
.wrap{max-width:760px;margin:0 auto;padding:14px}
header{display:flex;align-items:center;gap:10px;margin-bottom:12px}header img{height:42px}
h1{font-size:19px;margin:0}.sub{color:#9a9a9a;font-size:12px}
.pill{margin-left:auto;padding:6px 12px;border-radius:999px;font-weight:600;font-size:13px;background:#1f3a2c;color:#4cc38a;
white-space:nowrap;max-width:46%;overflow:hidden;text-overflow:ellipsis}
.pill.off{background:#3a1f1f;color:#ff6b6b}.pill.idle{background:#2b2b2b;color:#9a9a9a}
#f{width:100%;border-radius:12px;background:#141414;min-height:140px;display:block}
.row{display:grid;gap:8px;margin:10px 0}.r3{grid-template-columns:repeat(3,1fr)}.r2{grid-template-columns:repeat(2,1fr)}
.r4{grid-template-columns:repeat(4,1fr)}
.c{background:#1c1f26;border:1px solid #262a33;border-radius:14px;padding:10px;display:flex;align-items:center;gap:8px;min-width:0}
.c img{height:28px;flex:none}.c .v{font-weight:700;font-size:17px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.c .l{color:#9a9a9a;font-size:11px;text-transform:uppercase;letter-spacing:.03em}
.s{flex-direction:column;align-items:flex-start;gap:2px;padding:8px 10px}.s .v{font-size:16px}
.gold{color:#f5c542}.elixir{color:#d77bff}.dark{color:#b9a3ff}
h2{font-size:12px;color:#9a9a9a;text-transform:uppercase;letter-spacing:.05em;margin:16px 2px 6px}
.card{background:#1c1f26;border:1px solid #262a33;border-radius:14px;padding:10px 12px}
.acc{display:flex;align-items:center;gap:6px;padding:6px 0;border-bottom:1px solid #353535;flex-wrap:wrap}.acc:last-child{border:0}
.acc b{flex:1 1 100%;font-size:14px}.acc span{display:flex;align-items:center;gap:3px;font-weight:600;font-size:13px;margin-right:8px}
.acc img{height:16px}
.wall{padding:6px 0;border-bottom:1px solid #353535}.wall:last-child{border:0}.wall b{font-size:14px}
.wall .n{color:#f5c542;font-weight:600;font-size:13px}.wall .ok{color:#4cc38a;font-weight:600;font-size:13px}
.wall .m{color:#9a9a9a;font-size:12px}
.ctl{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:10px 0}
.ctl select,.ctl button{font:inherit;font-size:14px;border:0;border-radius:10px;padding:10px 12px;background:#2a2f3a;color:#e9e9ec}
.ctl select{flex:1 1 140px}.ctl #accq{flex:1 1 100%;font:inherit;font-size:14px;border:0;border-radius:10px;padding:10px 12px;background:#2a2f3a;color:#e9e9ec}.ctl .go{background:#f5c542;color:#1b1405;font-weight:800;min-width:96px}
.ctl .go.stop{background:#a33a3a;color:#fff}
.opts{display:flex;flex-wrap:wrap;gap:6px 16px;flex-basis:100%;font-size:14px}.opts label{display:flex;align-items:center;gap:6px}
.opts input{width:18px;height:18px;accent-color:#f5c542}
.rot{flex-basis:100%;background:#171b24;border-radius:10px;padding:10px 12px}.rot summary{cursor:pointer;font-weight:600}
#rotl{display:grid;grid-template-columns:1fr 1fr;gap:6px 12px;margin-top:8px;font-size:14px}
#rotl label{display:flex;align-items:center;gap:6px;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#rotl input{width:18px;height:18px;accent-color:#f5c542;flex:none}
.ctl #cmsg{flex-basis:100%;color:#9a9a9a;font-size:12px}
.set summary{cursor:pointer;font-weight:600}.set h3{font-size:11px;color:#9a9a9a;text-transform:uppercase;
letter-spacing:.05em;margin:12px 0 4px}.set label{display:flex;align-items:center;justify-content:space-between;gap:10px;
padding:6px 0;font-size:14px;border-bottom:1px solid #262a33}.set input[type=checkbox]{width:20px;height:20px;
accent-color:#f5c542;flex:none}.set input[type=number],.set select{font:inherit;font-size:14px;border:0;border-radius:8px;
padding:6px 8px;background:#2a2f3a;color:#e9e9ec;width:130px;flex:none}
.tools{display:flex;gap:8px;margin-top:10px}.tools button{flex:1;font:inherit;font-size:14px;border:0;border-radius:10px;
padding:10px 12px;background:#2a2f3a;color:#e9e9ec}
#log{background:#141414;border-radius:12px;padding:10px;font:12px ui-monospace,Consolas,monospace;white-space:pre-wrap;
max-height:260px;overflow:auto}
@media(max-width:420px){.r4{grid-template-columns:repeat(2,1fr)}}
</style></head><body><div class="wrap">
<header><img id="logo"><div><h1>Loot Farmer</h1><div class="sub" id="mode">&hellip;</div><div class="sub" id="tune"></div></div>
<div class="pill idle" id="state">&hellip;</div></header>
<img id="f" alt="">
<div class="card ctl"><select id="m"></select><button id="go" class="go">Start</button>
<details id="rot" class="rot"><summary id="rots">Accounts in rotation</summary><div id="rotl"></div></details>
<div class="opts" id="opts"><label><input type="checkbox" id="o_rotate_accounts">Switch accounts when all busy</label>
<label><input type="checkbox" id="o_builder_base_enabled">Visit the Builder Base</label></div>
<select id="pz"><option value="">Pause&hellip;</option><option value="15">15 min</option><option value="30">30 min</option>
<option value="60">1 hour</option><option value="120">2 hours</option></select><button id="rg">Restart game</button>
<input id="accq" type="search" placeholder="Search accounts" autocomplete="off"><select id="acc"></select><button id="sw">Switch account</button><button id="rs" title="Read the account list again (new accounts)">&#8635; Rescan accounts</button>
<div id="cmsg"></div></div>
<details class="card set" id="set"><summary>Settings</summary><div id="setl"></div>
<div class="tools"><button id="scan">&#128269; Scan upgrades</button></div>
</details>
<div class="row r3" id="rates"></div>
<div class="row r2" id="store"></div>
<div class="row r4" id="g"></div>
<h2>Accounts this session</h2><div class="card" id="loot"></div>
<h2>Lifetime loot</h2><div class="card" id="life"></div>
<h2>Activity</h2><div id="log"></div>
</div><script>
const Q=location.search, ic=n=>"ui/"+n+".png"+Q, $=id=>document.getElementById(id);
$("logo").src=ic("king");
let RUN=false,MODE="";
async function cmd(o){$("cmsg").textContent="Sending…";try{const r=await fetch("cmd"+Q,{method:"POST",
headers:{"Content-Type":"application/json"},body:JSON.stringify(o)});$("cmsg").textContent=(await r.json()).msg||"";}
catch(e){$("cmsg").textContent="PC not reachable.";}setTimeout(tick,600);}
$("go").onclick=()=>RUN?confirm("Stop farming?")&&cmd({action:"stop"}):cmd({action:"start",mode:$("m").value});
$("m").onchange=()=>{$("opts").style.display=$("m").value==="farm"?"flex":"none";$("rot").style.display=["farm","loot_rotate"].includes($("m").value)?"block":"none";if(RUN&&$("m").value!==MODE){confirm("Switch to "+$("m").selectedOptions[0].text+"?")?
cmd({action:"start",mode:$("m").value}):($("m").value=MODE);}};
$("pz").onchange=()=>{const v=$("pz").value;$("pz").value="";if(v&&confirm("Pause for "+v+" minutes?"))cmd({action:"pause",minutes:+v});};
$("rg").onclick=()=>confirm("Restart Clash of Clans?")&&cmd({action:"restart_game"});
let ACCS=[];const esc=t=>t.replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
function fillAcc(){const q=$("accq").value.trim().toLowerCase(),keep=$("acc").value,
L=ACCS.filter(([k,l])=>!q||l.toLowerCase().includes(q));$("accq").placeholder="Search "+ACCS.length+" account"+(ACCS.length==1?"":"s");
$("acc").innerHTML=L.length?L.map(([k,l])=>`<option value="${esc(k)}">${esc(l)}</option>`).join(""):
`<option value="">${ACCS.length?"No match":"No accounts saved yet"}</option>`;if(L.some(([k])=>k===keep))$("acc").value=keep;}
$("accq").oninput=fillAcc;
$("rs").onclick=()=>confirm("Read the account list from the game again?")&&cmd({action:"load_accounts"});
$("sw").onclick=()=>{const a=$("acc").value;if(!a)return cmd({action:"load_accounts"});
if(confirm("Switch to "+a+"?"))cmd({action:"switch_account",account:a});};
const STATS=[["runtime","Runtime"],["attacks","Attacks","king"],["walls","Walls","wall"],["upgrades","Upgrades","hammer"],
["switches","Switches","builder_icon"],["skipped","Skipped","shield"],["errors","Errors"],["battery","Battery"]];
for(const k of ["rotate_accounts","builder_base_enabled"])$("o_"+k).onchange=e=>cmd({action:"set_option",key:k,value:e.target.checked});
$("scan").onclick=()=>confirm("Scan this account's upgrades in the game now?")&&cmd({action:"scan_upgrades"});
function fillSet(S){const L=$("setl"),K=JSON.stringify(S.map(([g,fs])=>[g,fs.map(f=>[f[0],f[1],f[2],f[4]])]));
if(L.dataset.k!==K){L.dataset.k=K;L.innerHTML=S.map(([g,fs])=>`<h3>${esc(g)}</h3>`+fs.map(([k,l,t,v,ch])=>
`<label>${esc(l)}`+(t=="bool"?`<input type="checkbox" data-k="${k}">`:t=="choice"?`<select data-k="${k}">`+
ch.map(c=>`<option>${esc(c)}</option>`).join("")+"</select>":`<input type="number" min="0" step="any" inputmode="decimal" data-k="${k}">`)
+"</label>").join("")).join("");
L.querySelectorAll("[data-k]").forEach(i=>i.onchange=()=>{let v=i.type=="checkbox"?i.checked:i.tagName=="SELECT"?i.value:Number(i.value);
if(i.type=="number"&&(i.value===""||!(v>=0)))return tick();cmd({action:"set_option",key:i.dataset.k,value:v});});}
for(const[,fs]of S)for(const[k,,t,v]of fs){const i=L.querySelector(`[data-k="${k}"]`);if(!i||document.activeElement===i)continue;
if(t=="bool")i.checked=!!v;else if(String(i.value)!==String(v))i.value=v;}}
async function tick(){try{const s=await (await fetch("status"+Q,{cache:"no-store"})).json();
const st=$("state");st.textContent=s.state;st.className="pill"+(/idle|stopped/i.test(s.state)?" idle":/recover/i.test(s.state)?" off":"");
$("mode").textContent=s.mode?"Mode: "+s.mode:"";$("tune").textContent=s.tune?"Smart farming "+s.tune:"";
$("tune").style.color=/^ON/.test(s.tune||"")?"#f5c542":"#9a9a9a";
if(s.modes&&!$("m").options.length)$("m").innerHTML=s.modes.map(([v,ms])=>`<optgroup label="${v}">`+
ms.map(([k,l])=>`<option value="${k}">${l}</option>`).join("")+"</optgroup>").join("");
fillSet(s.settings||[]);
const O=s.options||{};for(const k in O)if(document.activeElement!==$("o_"+k))$("o_"+k).checked=O[k];
const RA=s.accounts||[],RT=s.rotation||[],RK=JSON.stringify([RA,RT]);if($("rotl").dataset.k!==RK&&!$("rotl").contains(document.activeElement)){
$("rotl").dataset.k=RK;$("rots").textContent="Accounts in rotation: "+RT.length+" of "+RA.length;
$("rotl").innerHTML=RA.map(([k])=>`<label><input type="checkbox" value="${esc(k)}"${RT.includes(k)?" checked":""}>${esc(k)}</label>`).join("")
||'<span class="sub">Press Rescan accounts first.</span>';
$("rotl").querySelectorAll("input").forEach(i=>i.onchange=()=>cmd({action:"set_rotation",
accounts:[...$("rotl").querySelectorAll("input:checked")].map(x=>x.value)}));}
const A=s.accounts||[],AK=JSON.stringify(A);if($("acc").dataset.k!==AK){$("acc").dataset.k=AK;ACCS=A;fillAcc();}
$("sw").textContent=A.length?"Switch account":"Load accounts";if(s.current_acc&&$("acc").dataset.cur!==s.current_acc&&!$("accq").value){$("acc").dataset.cur=s.current_acc;$("acc").value=s.current_acc;}
RUN=!!s.running;MODE=s.mode_key||"";if($("m").dataset.cur!==MODE){$("m").dataset.cur=MODE;$("m").value=MODE;}
$("opts").style.display=$("m").value==="farm"?"flex":"none";
$("rot").style.display=["farm","loot_rotate"].includes($("m").value)?"block":"none";
$("go").textContent=RUN?"Stop":"Start";$("go").className="go"+(RUN?" stop":"");
if(s.resume_in>0)$("cmsg").textContent="Paused - starts again in "+Math.ceil(s.resume_in/60)+" min.";
const B=s.bb,I=k=>B&&k!="dark"?"b"+k:k;$("rates").className="row "+(B?"r2":"r3");
const R=s.rates||{};$("rates").innerHTML=[["gold","gold"],["elixir","elixir"]].concat(B?[]:[["dark","dark"]]).map(([k,c])=>
`<div class="c"><img src="${ic(I(k))}"><div style="min-width:0"><div class="v ${c}">${((R[k]||["—"])[0]).replace(" / h","").replace(/(\\.\\d)\\dM/,"$1M")}</div><div class="l">per hour</div><div class="l" style="text-transform:none">${((R[k]||["",""])[1]).replace(/^per hour$/,"")}</div></div></div>`).join("");
$("store").innerHTML=[["s_gold","gold","gold"],["s_elixir","elixir","elixir"]].map(([k,i,c])=>
`<div class="c"><img src="${ic(I(i))}"><div class="v ${c}">${s[k]??"—"}</div></div>`).join("");
$("g").innerHTML=STATS.map(([k,l,i])=>`<div class="c s"><div class="l">${i?`<img src="${ic(i)}" style="height:14px;vertical-align:-2px"> `:""}${l}</div><div class="v">${s[k]??"-"}</div></div>`).join("");
const L=s.loot||[];$("loot").innerHTML=L.length?L.map(r=>`<div class="acc"><b>${r[0]}</b>
<span class="gold"><img src="${ic(I("gold"))}">${r[1]}</span><span class="elixir"><img src="${ic(I("elixir"))}">${r[3]}</span>
${B?"":`<span class="dark"><img src="${ic("dark")}">${r[5]}</span>`}<span><img src="${ic("king")}">${r[7]}</span></div>`).join(""):'<div class="sub">Shows up once farming starts.</div>';
const LT=s.lifetime||[[],""];$("life").innerHTML=`<div class="acc">`+LT[0].map(([i,c,t])=>`<span><img src="${ic(i)}">${t}</span>`).join("")+`</div><div class="sub">${LT[1]}</div>`;
$("log").textContent=(s.log||[]).join("\\n");
$("f").src="frame.jpg"+Q+"&t="+Date.now();}catch(e){const st=$("state");st.textContent="PC not reachable";st.className="pill off";}}
tick();setInterval(tick,1500);</script></body></html>"""


PHONE_ACTIONS = ("start", "stop", "pause", "restart_game", "switch_account", "load_accounts", "set_option",
                 "set_rotation", "scan_upgrades")
PHONE_OPTIONS = ("rotate_accounts", "builder_base_enabled")  # Farm & Upgrade's two switches, by the mode picker
# what the phone's Settings can change: gameplay only - never paths, keys, ports or anything that starts a program
PHONE_SETTINGS = ("smart_farm", "loot_force_attack", "loot_require_both", "loot_gold_threshold", "loot_elixir_threshold",
                  "deploy_spells", "realism", "deploy_speed", "hero_abilities", "surrender_damage_threshold", "battle_max_wait",
                  "builder_upgrades_enabled", "skip_town_hall", "lab_upgrades_enabled", "pets_upgrades_enabled",
                  "bank_spend_enabled", "bank_spend_threshold", "walls_trigger", "builder_base_enabled", "bb_attacks_enabled",
                  "bb_builder_upgrades", "bb_lab_upgrades", "bb_visit_hours", "rotate_accounts", "stop_when_all_busy")
SETTING_KIND = {k: (label, kind) for _, _, fs in SETTINGS for k, label, kind in fs}


def phone_value(key, v):
    """A setting sent from the phone, checked against its type (a yes/no, one of a list, a number 0..1e9) - or
    None when it isn't one the phone may set."""
    if key not in PHONE_SETTINGS:
        return None
    kind = SETTING_KIND[key][1]
    if kind is bool:
        return v if isinstance(v, bool) else None
    if isinstance(kind, tuple):
        return v if v in kind else None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 1e9:
        return None
    return int(v) if kind is int else float(v)


class PhoneView:
    """Serves PHONE_PAGE, the latest frame and a status JSON, and takes the page's commands (POST /cmd: start /
    stop / pause / restart the game - nothing that taps the game or spends anything). The link's key is the only
    lock, so the link is as good as the controls."""

    def __init__(self, port, key, on_cmd=None):
        self.jpeg, self.status, self.last_seen = b"", {"state": "Idle", "log": []}, 0
        view = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                path, _, query = self.path.partition("?")
                if f"k={key}" not in query.split("&") or path != "/cmd" or not on_cmd:
                    self.send_error(403)
                    return
                try:
                    cmd = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 2000)))
                    ok = isinstance(cmd, dict) and cmd.get("action") in PHONE_ACTIONS and (
                        cmd["action"] != "set_option" or phone_value(cmd.get("key"), cmd.get("value")) is not None)
                except (ValueError, TypeError):
                    ok = False
                if ok:
                    on_cmd(cmd)
                body = json.dumps({"ok": ok, "msg": "Sent to the PC." if ok else "Unknown command."}).encode()
                self.send_response(200 if ok else 400)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                path, _, query = self.path.partition("?")
                if f"k={key}" not in query.split("&"):
                    self.send_error(403, "Missing or wrong access key - use the full link shown in the app.")
                    return
                view.last_seen = time.time()  # someone has the page open (the idle view only runs then)
                if path == "/frame.jpg":
                    body, ctype = view.jpeg, "image/jpeg"
                elif re.fullmatch(r"/ui/[a-z_]+\.png", path):  # the page's Clash icons (wiki/ui)
                    try:
                        with open(os.path.join(WIKI_DIR, "ui", path[4:]), "rb") as fh:
                            body, ctype = fh.read(), "image/png"
                    except OSError:
                        self.send_error(404)
                        return
                elif path == "/status":
                    body, ctype = json.dumps(view.status).encode(), "application/json"
                else:
                    body, ctype = PHONE_PAGE.encode(), "text/html; charset=utf-8"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.server = http.server.ThreadingHTTPServer(("0.0.0.0", port), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


def _pid_image(pid):
    """Full exe path of a running process, or None if it isn't running (Windows)."""
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    try:
        code = ctypes.c_ulong()
        if not k32.GetExitCodeProcess(h, ctypes.byref(code)) or code.value != 259:  # STILL_ACTIVE
            return None
        buf, n = ctypes.create_unicode_buffer(1024), ctypes.c_ulong(1024)
        return buf.value if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)) else None
    finally:
        k32.CloseHandle(h)


class Tunnel:
    """Cloudflare quick tunnel: a public https://....trycloudflare.com link to the phone view, no account.
    cloudflared runs DETACHED and is reused by the next app start (tunnel.json), so restarting the app keeps
    the same link. It only changes after a PC reboot or if the tunnel drops (then a new one starts)."""
    STATE = os.path.join(DATA_DIR, "tunnel.json")
    LOG = os.path.join(LOG_DIR, "cloudflared.log")

    def __init__(self, exe, port, on_url):
        self.exe, self.port, self.on_url = exe, port, on_url
        threading.Thread(target=self._run, daemon=True).start()

    def _alive(self, st):
        img = _pid_image(st.get("pid", 0)) if st else None
        return bool(img and img.lower().endswith("cloudflared.exe") and st.get("port") == self.port)

    def _start(self):
        """Start cloudflared; the link only counts once the tunnel has REGISTERED with Cloudflare - the address is
        printed before that, and a PC whose network blocks the connection would hand out a dead link. HTTP/2 over
        TCP 443 gets through routers / firewalls / VPNs that block QUIC (UDP), cloudflared's default."""
        self._kill_strays()  # earlier tunnels this app lost track of (closed mid-start, replaced): one at a time
        if not self._local_ok():
            log_file.warning(f"Phone view server isn't answering on port {self.port} - the Anywhere link would show "
                             "a Cloudflare error. Is another program using that port?")
        with open(self.LOG, "w") as lf:
            proc = subprocess.Popen([self.exe, "tunnel", "--no-autoupdate", "--protocol", "http2",
                                     "--url", f"http://localhost:{self.port}"],
                                    stdout=lf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                    creationflags=0x00000008 | 0x00000200)  # DETACHED | NEW_PROCESS_GROUP
        url = None
        for _ in range(90):
            time.sleep(1)
            try:
                text = open(self.LOG, errors="replace").read()
            except OSError:
                text = ""
            m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", text)
            url = m.group() if m else url
            if url and "Registered tunnel connection" in text:
                st = {"pid": proc.pid, "url": url, "port": self.port}
                with open(self.STATE, "w") as f:
                    json.dump(st, f)
                return st
            if proc.poll() is not None:
                break
        log_file.warning(("cloudflared got a link but never connected (network blocking it?): " if url else
                          "cloudflared didn't give a link: ") + open(self.LOG, errors="replace").read()[-500:])
        proc.kill()
        return None

    def _local_ok(self):
        """The phone view server answers (403 without the key still means it's up)."""
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{self.port}/status", timeout=5).close()
            return True
        except urllib.error.HTTPError:
            return True
        except Exception:
            return False

    def _run(self):
        unconfirmed = 0  # new links in a row that never answered a check
        try:
            st = json.load(open(self.STATE))
        except Exception:
            st = None
        while True:
            try:
                if self._alive(st) and self._link_works(st["url"]) is False:
                    # e.g. a saved tunnel Cloudflare has deleted: cloudflared keeps running ('Tunnel not found')
                    log_file.warning(f"Anywhere link {st['url']} is dead - starting a new one.")
                    self._kill(st)
                if not self._alive(st):
                    self.on_url(None)
                    try:
                        st = self._start()
                    except OSError as e:
                        log_file.warning(f"cloudflared failed: {e}")
                        st = None
                    # a brand-new name takes a few seconds to exist; opening it before that gets 'site can't be
                    # reached' cached in the browser, so only hand the link out once it answers
                    if st:
                        for _ in range(24):  # up to ~2 min
                            if self._link_works(st["url"]):
                                unconfirmed = 0
                                break
                            time.sleep(5)
                        else:  # never answered: don't post a dead link - a fresh tunnel (twice), then give up
                            unconfirmed += 1
                            if unconfirmed <= 2:
                                log_file.warning(f"New Anywhere link {st['url']} never answered - starting another.")
                                self._kill(st)
                                st = None
                            else:  # our own check may be what's failing (no internet?): hand it out anyway
                                log_file.warning(f"Anywhere link {st['url']} couldn't be confirmed - posting it "
                                                 "anyway.")
                                unconfirmed = 0
                    if not st:
                        time.sleep(30)
                        continue
                self.on_url(st["url"])
                checked = time.time()
                while self._alive(st):
                    time.sleep(10)
                    if time.time() - checked > 60:
                        checked = time.time()
                        if self._link_works(st["url"]) is False and self._link_works(st["url"]) is False:
                            log_file.warning(f"Anywhere link {st['url']} stopped working - starting a new one.")
                            self._kill(st)
                            break
            except Exception as e:  # the tunnel thread must never die
                log_file.warning(f"Tunnel: {e}")
                st = None
                time.sleep(30)

    def _kill_strays(self):
        """Stop every cloudflared started from OUR copy (same exe path) - only one tunnel is ever in use."""
        try:
            out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq cloudflared.exe", "/FO", "CSV", "/NH"],
                                 capture_output=True, text=True, creationflags=NO_WINDOW, timeout=15).stdout
        except Exception:
            return
        mine = os.path.normcase(os.path.abspath(self.exe))
        for pid in re.findall(r'^"cloudflared\.exe","(\d+)"', out, re.M | re.I):
            if os.path.normcase(_pid_image(pid) or "") == mine:
                self._kill({"pid": pid})

    @staticmethod
    def _kill(st):
        subprocess.run(["taskkill", "/PID", str(st["pid"]), "/F"], capture_output=True, creationflags=NO_WINDOW)
        time.sleep(1)

    @staticmethod
    def _link_works(url):
        """True: our server answers through the tunnel. False: Cloudflare says it's gone (name doesn't exist /
        530). None: can't tell (no internet, VPN reconnecting...) - never a reason to throw a working link away."""
        import socket
        host = url.split("//", 1)[-1].split("/")[0]
        try:  # ask Cloudflare's DNS directly: a lookup through Windows would cache 'no such name' for minutes
            r = json.load(urllib.request.urlopen(urllib.request.Request(
                f"https://cloudflare-dns.com/dns-query?name={host}&type=A",
                headers={"accept": "application/dns-json"}), timeout=10))
            if r.get("Status") == 3 or (r.get("Status") == 0 and not r.get("Answer")):  # 3 = no such name
                return False
        except Exception:
            pass  # that lookup service is blocked on some networks / antivirus: just try the link itself
        try:
            urllib.request.urlopen(url + "/status", timeout=15).close()
            return True
        except urllib.error.HTTPError as e:
            return e.code not in (502, 530, 1033)
        except urllib.error.URLError as e:
            return False if isinstance(e.reason, socket.gaierror) else None  # name doesn't exist = dead link
        except Exception:
            return None

    @staticmethod
    def kill_saved():
        """Stop a background tunnel left running (used when the public link is turned off)."""
        try:
            st = json.load(open(Tunnel.STATE))
            if (_pid_image(st["pid"]) or "").lower().endswith("cloudflared.exe"):
                subprocess.run(["taskkill", "/PID", str(st["pid"]), "/F"], capture_output=True,
                               creationflags=NO_WINDOW)
        except Exception:
            pass
