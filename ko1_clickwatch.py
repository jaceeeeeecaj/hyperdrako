#!/usr/bin/env python3
"""ko1_clickwatch.py -- `ko1 clickwatch`: a background click logger for debugging (Linux).

It listens to the mouse's input events as the host sees them (evdev, /dev/input/event*: every button press / release, wheel steps, the motion
around them) and keeps a long rolling window. Next to it, it reads the mouse's own click counters (`ko1 cfg eagerstat` page 2 / 3, builds with
eager-wake.stats=on + click-core) and compares the two, so a click lost on the way shows up as an event:
  * STUCK   the host has had a button down for --stuck-ms while the mouse says that button is released (its contacts and click-core)
  * MISSED  over a poll interval the mouse reported more presses of a button than the host received
  * RESENT  the mouse re-sent button reports (its delivery counter moved)
  * PHANTOM? a press shorter than 2 ms (no finger does that: a report that came and went)
  * MARK    you said "weirdness happened" (the page's button, M on the page, or Enter in the terminal): the --mark-s seconds before it are saved
            on their own (mark-*.csv / .json) with the mouse's counters read at that moment
Everything goes to a JSON-lines log as it happens (--log-dir), and a small local page (http://127.0.0.1:PORT) shows a live timeline, the
anomalies and the counters, with CSV / JSON export of the window. Ctrl-C writes a final export.

    sudo ./ko1 clickwatch [--window-min 60] [--stuck-ms 1500] [--poll-s 5] [--port 8777] [--no-mouse] [--log-dir clickwatch_logs]
"""
import argparse
import collections
import csv
import io
import json
import os
import select
import struct
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VENDOR = "373e"
EV_SYN, EV_KEY, EV_REL = 0, 1, 2
BUTTONS = {0x110: "left", 0x111: "right", 0x112: "middle", 0x113: "side", 0x114: "extra", 0x115: "forward", 0x116: "back", 0x117: "task"}
REL_X, REL_Y, REL_HWHEEL, REL_WHEEL, REL_WHEEL_HI, REL_HWHEEL_HI = 0, 1, 6, 8, 0xB, 0xC
EVENT = struct.Struct("llHHi")                 # struct input_event: timeval (long, long), type, code, value
BIN_MS = 50                                    # motion is kept as 50 ms bins (sum of |dx| + |dy|, reports)


def find_event_nodes(text=None):
    """-> [(path, name)] of /dev/input/event* that belong to the KO-ONE (vendor 373e) and carry mouse buttons (text: /proc/bus/input/devices)."""
    out = []
    if text is None:
        try:
            text = open("/proc/bus/input/devices").read()
        except OSError:
            return out
    blocks = text.split("\n\n")
    for b in blocks:
        lines = b.splitlines()
        ident = next((l for l in lines if l.startswith("I:")), "")
        if f"Vendor={VENDOR}" not in ident:
            continue
        name = next((l.split("=", 1)[1].strip('"') for l in lines if l.startswith("N:")), "?")
        handlers = next((l for l in lines if l.startswith("H:")), "")
        keybits = next((l.split("=", 1)[1] for l in lines if l.startswith("B: KEY=")), "")
        has_btn = False
        if keybits:                            # bit 0x110 (BTN_LEFT) of the KEY bitmap (words of 64 bits, most significant first)
            words = keybits.split()
            idx = 0x110 // 64
            if len(words) > idx:
                has_btn = bool(int(words[-1 - idx], 16) >> (0x110 % 64) & 1)
        for h in handlers.split("=", 1)[-1].split():
            if h.startswith("event") and (has_btn or "mouse" in handlers):
                out.append((f"/dev/input/{h}", name))
    return out


class Watch:
    def __init__(self, a):
        self.a = a
        self.lock = threading.Lock()
        self.seq = 0
        self.events = collections.deque()      # (seq, t, kind, data)
        self.bins = collections.deque()        # (t0, motion, reports)
        self.held = {}                         # button -> (t down, stuck reported)
        self.host_presses = collections.Counter()
        self.mouse = None
        self.mouse_err = None
        self.scan = find_event_nodes             # (the device scan: a test gives its own)
        self.mlock = threading.Lock()          # (one transaction at a time on the config interface)
        self.deficit = {"left": [0, 0], "right": [0, 0]}   # per button: (mouse presses - host presses) seen, reported
        self.last_click = None                 # the mouse's last counters (page 2/3)
        self.t0 = time.time()
        os.makedirs(a.log_dir, exist_ok=True)
        self.log_path = os.path.join(a.log_dir, time.strftime("clickwatch-%Y%m%d-%H%M%S.jsonl"))
        self.log = open(self.log_path, "a", buffering=1)

    # ------------------------------------------------------------------ the window
    def add(self, t, kind, **data):
        with self.lock:
            self.seq += 1
            ev = (self.seq, t, kind, data)
            self.events.append(ev)
            cut = t - self.a.window_min * 60
            while self.events and self.events[0][1] < cut:
                self.events.popleft()
            while self.bins and self.bins[0][0] < cut:
                self.bins.popleft()
        self.log.write(json.dumps({"seq": ev[0], "t": round(t, 6), "kind": kind, **data}) + "\n")
        if kind in ("STUCK", "MISSED", "RESENT", "mouse", "MARK", "PHANTOM?"):
            print(f"{time.strftime('%H:%M:%S', time.localtime(t))} {kind} {data}", flush=True)

    def motion(self, t, d):
        b0 = t - (t * 1000 % BIN_MS) / 1000
        with self.lock:
            if self.bins and abs(self.bins[-1][0] - b0) < 1e-6:
                t_, m, n = self.bins[-1]
                self.bins[-1] = (t_, m + d, n + 1)
            else:
                self.bins.append((b0, d, 1))

    # ------------------------------------------------------------------ the host side (evdev)
    def reader(self, nodes):
        """Reads every KO-ONE input node; re-scans for nodes every 2 s (the cable makes the mouse another device: 2026-11-19, a session went
        blind after a switch to wired), and drops a node that went away."""
        fds, warned = {}, set()

        def open_new(found):
            have = {p for p, _ in fds.values()}
            for path, name in found:
                if path in have:
                    continue
                try:
                    fds[os.open(path, os.O_RDONLY | os.O_NONBLOCK)] = (path, name)
                    if self.seq or len(fds) > len(found):
                        self.add(time.time(), "device", note=f"listening on {path} ({name})")
                except OSError as x:
                    if path not in warned:
                        warned.add(path)
                        print(f"cannot open {path}: {x} (run with sudo)", file=sys.stderr)
        open_new(nodes)
        if not fds:
            print("no KO-ONE input device to read yet; waiting for one", file=sys.stderr)
        acc, next_scan = {}, time.time() + 2
        while True:
            if time.time() >= next_scan:
                next_scan = time.time() + 2
                open_new(self.scan())
            r, _, _ = select.select(list(fds), [], [], 1.0) if fds else (time.sleep(1.0) or [], [], [])
            for fd in r:
                try:
                    data = os.read(fd, EVENT.size * 64)
                except BlockingIOError:
                    continue
                except OSError:                            # (the device went away: unplugged, switched)
                    path, name = fds.pop(fd)
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                    self.add(time.time(), "device", note=f"{path} ({name}) went away")
                    continue
                for off in range(0, len(data) - EVENT.size + 1, EVENT.size):
                    sec, usec, typ, code, val = EVENT.unpack_from(data, off)
                    t = sec + usec / 1e6
                    dev = fds.get(fd, ("?", "?"))[1]           # (which device: the receiver or the mouse on its cable)
                    if typ == EV_KEY and code in BUTTONS and val in (0, 1):
                        b = BUTTONS[code]
                        if val:
                            self.held[b] = (t, False)
                            self.host_presses[b] += 1
                            self.add(t, "down", button=b, dev=dev)
                        else:
                            t_down = self.held.pop(b, (None, False))[0]
                            self.add(t, "up", button=b, held_ms=round((t - t_down) * 1000, 2) if t_down else None, dev=dev)
                            if t_down and t - t_down < 0.002:  # (no finger presses for under 2 ms: a report that came and went)
                                self.add(t, "PHANTOM?", button=b, held_ms=round((t - t_down) * 1000, 2), dev=dev)
                    elif typ == EV_REL and code in (REL_X, REL_Y):
                        acc[fd] = acc.get(fd, 0) + abs(val)
                    elif typ == EV_REL and code in (REL_WHEEL, REL_HWHEEL):
                        self.add(t, "wheel", axis="v" if code == REL_WHEEL else "h", delta=val)
                    elif typ == EV_SYN and code == 0 and acc.get(fd):
                        self.motion(t, acc.pop(fd))

    # ------------------------------------------------------------------ the mouse side (its counters)
    def open_mouse(self):
        try:
            import ko1_cfg as kc
            dev, pid = kc.open_device("auto")
            target = 0 if pid == kc.PID_WIRED else 2
            self.mouse = (kc, kc.Mouse(kc.Link(dev, 0.02, False), target, None))
            self.mouse_err = None
        except Exception as x:  # noqa: BLE001
            self.mouse, self.mouse_err = None, str(x)

    def read_mouse(self):
        with self.mlock:
            return self._read_mouse()

    def _read_mouse(self):
        if not self.mouse:
            self.open_mouse()
        if not self.mouse:
            return None
        kc, m = self.mouse
        try:
            d = kc.eagerstat_stats(m)
        except Exception as x:  # noqa: BLE001
            self.mouse, self.mouse_err = None, str(x)
            return None
        if d is None or not d.get("click"):
            self.mouse_err = "this build has no click counters (eager-wake.stats=on with click-core)"
            return None
        return d["click"]

    def poller(self):
        if self.a.no_mouse:
            return
        base_host = None
        while True:
            c = self.read_mouse()
            now = time.time()
            if c:
                if self.last_click is None:
                    self.add(now, "mouse", note="counters connected", press=c["press"], release=c["release"])
                    base_host = dict(self.host_presses)
                elif self._reset(self.last_click, c):     # the mouse restarted or changed transport: compare from here on
                    self.add(now, "mouse", note="the mouse's counters restarted or it switched wired / wireless: comparing from here",
                             press=c["press"], release=c["release"], transport=(c.get("delivery") or {}).get("transport"))
                    self.deficit = {"left": [0, 0], "right": [0, 0]}
                    base_host = dict(self.host_presses)
                else:
                    p0 = self.last_click
                    for i, b in enumerate(("left", "right")):
                        dm = (c["press"][i] - p0["press"][i]) & 0xFF
                        dh = self.host_presses[b] - base_host.get(b, 0)
                        self.missed_step(now, b, dm, dh)
                    dl0, dl1 = p0.get("delivery") or {}, c.get("delivery") or {}
                    if dl1 and dl0 and (dl1["resent"] - dl0["resent"]) & 0xFF:
                        self.add(now, "RESENT", count=(dl1["resent"] - dl0["resent"]) & 0xFF,
                                 still_full=(dl1["still_full"] - dl0["still_full"]) & 0xFF)
                    base_host = dict(self.host_presses)
                if c.get("delivery") is None and self.last_click and self.last_click.get("delivery"):
                    c = dict(c, delivery=self.last_click["delivery"])   # (keep the last good delivery page for the next comparison)
                self.last_click = c
            self._stuck_scan(c)
            time.sleep(self.a.poll_s)

    @staticmethod
    def _reset(p0, c):
        """A restart (the counters went backwards: a jump of more than 128 mod 256 is not 5 s of clicking) or a transport change."""
        d0, d1 = p0.get("delivery") or {}, c.get("delivery") or {}
        t0_, t1_ = d0.get("transport"), d1.get("transport")
        if t0_ is not None and t1_ is not None and t0_ != t1_:   # (a page that did not answer this once is not a switch)
            return True
        jumps = [(c["press"][i] - p0["press"][i]) & 0xFF for i in (0, 1)] + [(c["release"][i] - p0["release"][i]) & 0xFF for i in (0, 1)]
        if d0 and d1:
            jumps.append((d1["resent"] - d0["resent"]) & 0xFF)
        return any(j > 128 for j in jumps)

    def missed_step(self, now, b, dm, dh):
        """One poll: the mouse reported dm presses of b, the host received dh. A deficit counts once it outlives a poll (a press can reach the
        mouse's counter just before its host event)."""
        cur, rep_ = self.deficit[b]
        prev = cur
        cur = max(0, cur + dm - dh)
        if cur > rep_ and prev > rep_ and cur >= prev:
            ev, _ = self.snapshot()                        # holds over 300 ms just before: missed presses inside one = clicks merged into a long press
            long_ = [round(e["held_ms"]) for e in ev if e["kind"] == "up" and e.get("button") == b and (e.get("held_ms") or 0) > 300
                     and now - 3 * self.a.poll_s <= e["t"] <= now]
            self.add(now, "MISSED", button=b, count=min(cur, prev) - rep_, long_holds_ms=long_,
                     note="the mouse reported presses the host never received" + ("; merged into the long press(es)" if long_ else ""))
            rep_ = min(cur, prev)
        self.deficit[b] = [cur, min(rep_, cur)]

    def _stuck_scan(self, c=None):
        now = time.time()
        for b, (t_down, told) in list(self.held.items()):
            if told or (now - t_down) * 1000 < self.a.stuck_ms:
                continue
            if c is None and not self.a.no_mouse:
                c = self.read_mouse()
            i = {"left": 0, "right": 1}.get(b)
            if c is not None and i is not None:
                rel = c["state"][i] == "released" and c["contacts"][i].startswith("released")
                if rel:
                    self.add(now, "STUCK", button=b, held_ms=round((now - t_down) * 1000), mouse_state=c["state"][i],
                             contacts=c["contacts"][i], mouse_press=c["press"][i], mouse_release=c["release"][i],
                             delivery=c.get("delivery"), note="host holds it, the mouse says released")
                    self.held[b] = (t_down, True)
                    continue
            if c is None:
                self.add(now, "long-hold", button=b, held_ms=round((now - t_down) * 1000), note="no mouse counters to compare")
                self.held[b] = (t_down, True)

    def stuck_loop(self):
        while True:
            time.sleep(0.2)
            if self.held:
                self._stuck_scan()

    # ------------------------------------------------------------------ "weirdness happened"
    def mark(self, note="", span=None):
        """A marker at now covering the span before it (default --mark-s): the mouse's counters read right away, the clip [now - span, now]
        saved on its own (CSV + JSON next to the log)."""
        now = time.time()
        span = float(span or self.a.mark_s)
        c = None if self.a.no_mouse else self.read_mouse()
        if c is not None:
            self.last_click = c
        self.add(now, "MARK", span_s=span, note=note or "", mouse=c)
        base = os.path.join(self.a.log_dir, time.strftime("mark-%Y%m%d-%H%M%S", time.localtime(now)))
        open(base + ".csv", "w").write(self.export_csv(now - span, now + 0.001))
        open(base + ".json", "w").write(self.export_json(now - span, now + 0.001, extra={"mark": {"t": now, "span_s": span, "note": note}}))
        return base

    def stdin_marks(self):
        """Enter in the terminal = a mark (whatever was typed before it is the note)."""
        for line in sys.stdin:
            base = self.mark(line.strip())
            print(f"  marked ({self.a.mark_s:g} s before now): {base}.csv / .json", flush=True)

    # ------------------------------------------------------------------ export
    def snapshot(self, since=0):
        with self.lock:
            ev = [{"seq": s, "t": t, "kind": k, **d} for s, t, k, d in self.events if s > since]
            bins = [(t, m, n) for t, m, n in self.bins]
        return ev, bins

    def export_csv(self, t_from=None, t_to=None):
        ev, _ = self.snapshot()
        if t_from is not None:
            ev = [e for e in ev if t_from <= e["t"] <= t_to]
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["seq", "time", "iso", "kind", "button", "held_ms", "delta", "details"])
        for e in ev:
            rest = {k: v for k, v in e.items() if k not in ("seq", "t", "kind", "button", "held_ms", "delta")}
            w.writerow([e["seq"], f"{e['t']:.6f}", time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(e["t"])) + f".{int(e['t'] * 1e6) % 1000000:06d}",
                        e["kind"], e.get("button", ""), e.get("held_ms", ""), e.get("delta", ""), json.dumps(rest) if rest else ""])
        return out.getvalue()

    def export_json(self, t_from=None, t_to=None, extra=None):
        ev, bins = self.snapshot()
        if t_from is not None:
            ev = [e for e in ev if t_from <= e["t"] <= t_to]
            bins = [b for b in bins if t_from - BIN_MS / 1000 <= b[0] <= t_to]
        return json.dumps(dict({"started": self.t0, "window_min": self.a.window_min, "events": ev,
                                "motion_bins_ms": BIN_MS, "motion": bins, "mouse_counters": self.last_click}, **(extra or {})), indent=1)


PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Click Watch</title><style>
:root{--bg:#fff;--fg:#1d1d1f;--mut:#6e6e73;--grid:#e5e5ea;--l:#0a84ff;--r:#ff9f0a;--o:#8e8e93;--w:#30b0c7;--bad:#ff3b30;--mot:#34c759;--card:#f5f5f7}
@media (prefers-color-scheme:dark){:root{--bg:#111;--fg:#f2f2f7;--mut:#98989d;--grid:#2c2c2e;--card:#1c1c1e}}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.4 system-ui,sans-serif}main{max-width:1100px;margin:0 auto;padding:16px}
h1{font-size:18px;margin:0 0 8px}.row{display:flex;gap:12px;flex-wrap:wrap;align-items:center}.card{background:var(--card);border-radius:10px;padding:10px 12px}
.k{color:var(--mut);font-size:12px}.v{font-size:20px;font-variant-numeric:tabular-nums}canvas{width:100%;height:220px;display:block}
table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}td,th{padding:4px 6px;border-bottom:1px solid var(--grid);text-align:left;font-size:13px}
.bad{color:var(--bad);font-weight:600}button,select{font:inherit;padding:4px 10px;border-radius:8px;border:1px solid var(--grid);background:var(--card);color:var(--fg)}
</style></head><body><main>
<h1>Click Watch</h1>
<div class="row" id="stats"></div>
<div class="row" style="margin:10px 0"><label class="k">span <select id="span"><option>10</option><option selected>30</option><option>120</option><option>600</option></select> s</label>
<button id="mark" style="background:var(--bad);color:#fff;border-color:var(--bad)">weirdness happened (M)</button>
<input id="note" placeholder="note (optional)" style="font:inherit;padding:4px 8px;border-radius:8px;border:1px solid var(--grid);background:var(--card);color:var(--fg);min-width:160px">
<label class="k">last <select id="mspan"><option>10</option><option selected>20</option><option>30</option><option>60</option></select> s</label>
<button id="pause">pause</button><a href="/export.csv"><button>export CSV</button></a><a href="/export.json"><button>export JSON</button></a><span class="k" id="log"></span></div>
<div class="card"><canvas id="tl"></canvas><div class="k">lanes: left (blue), right (orange), other buttons (grey); wheel (teal ticks); motion (green, 50 ms); red: anomaly; shaded: a mark's span</div></div>
<h1 style="margin-top:14px">Anomalies</h1><div class="card"><table id="anom"><tr><th>time</th><th>kind</th><th>button</th><th>details</th></tr></table></div>
<h1 style="margin-top:14px">Recent clicks</h1><div class="card"><table id="recent"><tr><th>time</th><th>button</th><th>event</th><th>held ms</th></tr></table></div>
</main><script>
let ev=[],bins=[],since=0,paused=false,info={};
const css=n=>getComputedStyle(document.documentElement).getPropertyValue(n).trim();
document.getElementById('pause').onclick=e=>{paused=!paused;e.target.textContent=paused?'resume':'pause'};
async function mark(){const note=document.getElementById('note').value;const span=+document.getElementById('mspan').value;
 const r=await fetch('/mark',{method:'POST',body:JSON.stringify({note,span})});const j=await r.json();document.getElementById('note').value='';
 document.getElementById('log').textContent='marked: '+j.saved+'.csv / .json'}
document.getElementById('mark').onclick=mark;
document.addEventListener('keydown',e=>{if((e.key==='m'||e.key==='M')&&document.activeElement.id!=='note'){e.preventDefault();mark()}});
const fmt=t=>{const d=new Date(t*1000);return d.toLocaleTimeString()+'.'+String(d.getMilliseconds()).padStart(3,'0')};
async function poll(){try{const r=await fetch('/data?since='+since);const j=await r.json();info=j.info;
 for(const e of j.events){ev.push(e);since=e.seq}bins=j.motion;const cut=Date.now()/1000-info.window_min*60;while(ev.length&&ev[0].t<cut)ev.shift();
 if(!paused)draw();tables();stats()}catch(e){}setTimeout(poll,250)}
function stats(){const s=document.getElementById('stats');const c=info.counters;const n=k=>ev.filter(e=>e.kind===k).length;
 const card=(k,v,b)=>`<div class="card"><div class="k">${k}</div><div class="v ${b?'bad':''}">${v}</div></div>`;
 s.innerHTML=card('left presses',ev.filter(e=>e.kind==='down'&&e.button==='left').length)+card('right presses',ev.filter(e=>e.kind==='down'&&e.button==='right').length)
 +card('stuck',n('STUCK'),n('STUCK'))+card('missed',n('MISSED'),n('MISSED'))+card('re-sent (mouse)',ev.filter(e=>e.kind==='RESENT').reduce((a,e)=>a+e.count,0))
 +card('marks',ev.filter(e=>e.kind==='MARK').length)+card('mouse',c?`L ${c.press[0]}/${c.release[0]} R ${c.press[1]}/${c.release[1]}`:(info.mouse_err||'—'));
 document.getElementById('log').textContent='log: '+info.log}
function tables(){const a=document.getElementById('anom');const bad=ev.filter(e=>/^[A-Z]/.test(e.kind)&&e.kind!=='RESENT'||e.kind==='long-hold').slice(-50).reverse();
 const markN=ev.filter(e=>e.kind==='MARK').length;
 a.innerHTML='<tr><th>time</th><th>kind</th><th>button</th><th>details</th></tr>'+bad.map(e=>{const {seq,t,kind,button,...r}=e;
 return `<tr><td>${fmt(t)}</td><td class="bad">${kind}</td><td>${button||''}</td><td>${JSON.stringify(r)}</td></tr>`}).join('');
 const rc=document.getElementById('recent');const cl=ev.filter(e=>e.kind==='down'||e.kind==='up').slice(-40).reverse();
 rc.innerHTML='<tr><th>time</th><th>button</th><th>event</th><th>held ms</th></tr>'+cl.map(e=>`<tr><td>${fmt(e.t)}</td><td>${e.button}</td><td>${e.kind}</td><td>${e.held_ms??''}</td></tr>`).join('')}
function draw(){const cv=document.getElementById('tl'),dpr=devicePixelRatio||1,W=cv.clientWidth,H=cv.clientHeight;cv.width=W*dpr;cv.height=H*dpr;
 const g=cv.getContext('2d');g.scale(dpr,dpr);g.clearRect(0,0,W,H);const span=+document.getElementById('span').value,now=Date.now()/1000,t0=now-span;
 const X=t=>(t-t0)/span*W;const lanes={left:30,right:60};const other=90;g.strokeStyle=css('--grid');
 for(let i=0;i<=10;i++){const x=i*W/10;g.beginPath();g.moveTo(x,0);g.lineTo(x,H);g.stroke()}
 const mx=Math.max(1,...bins.filter(b=>b[0]>t0).map(b=>b[1]));g.fillStyle=css('--mot');
 for(const [t,m] of bins){if(t<t0)continue;const h=m/mx*60;g.fillRect(X(t),H-h,Math.max(1,BIN/1000/span*W),h)}
 const open={};for(const e of ev){if(e.kind==='down')open[e.button]=e.t;else if(e.kind==='up'&&open[e.button]!==undefined){bar(e.button,open[e.button],e.t);delete open[e.button]}}
 for(const b in open)bar(b,open[b],now,true);
 function bar(b,a,z,live){const y=lanes[b]??other;g.fillStyle=css(b==='left'?'--l':b==='right'?'--r':'--o');if(live&&now-a>1.5)g.fillStyle=css('--bad');
  g.fillRect(X(a),y,Math.max(2,X(z)-X(a)),18)}
 g.fillStyle=css('--w');for(const e of ev)if(e.kind==='wheel'&&e.t>t0)g.fillRect(X(e.t),118,2,e.delta>0?-14:14);
 for(const e of ev)if(e.kind==='MARK'&&e.t>t0-(e.span_s||20)){g.globalAlpha=.15;g.fillStyle=css('--bad');g.fillRect(X(e.t-(e.span_s||20)),0,X(e.t)-X(e.t-(e.span_s||20)),H);g.globalAlpha=1}
 g.fillStyle=css('--bad');for(const e of ev)if(/^[A-Z]/.test(e.kind)&&e.kind!=='RESENT'&&e.t>t0)g.fillRect(X(e.t)-1,0,3,H);
 g.fillStyle=css('--mut');g.font='11px system-ui';g.fillText('left',4,26);g.fillText('right',4,56);g.fillText('other',4,86);g.fillText('wheel',4,114);g.fillText('motion',4,H-4)}
const BIN=50;poll();
</script></body></html>"""


def serve(w, port):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, body, ctype, name=None):
            b = body.encode()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            if name:
                self.send_header("Content-Disposition", f'attachment; filename="{name}"')
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_POST(self):
            if self.path.startswith("/mark"):
                n = int(self.headers.get("Content-Length") or 0)
                try:
                    body = json.loads(self.rfile.read(n) or b"{}")
                except ValueError:
                    body = {}
                base = w.mark(str(body.get("note", ""))[:500], body.get("span"))
                self.send(json.dumps({"saved": base}), "application/json")
            else:
                self.send_response(404)
                self.end_headers()

        def do_GET(self):
            stamp = time.strftime("%Y%m%d-%H%M%S")
            if self.path.startswith("/data"):
                since = int(self.path.split("since=")[-1]) if "since=" in self.path else 0
                ev, bins = w.snapshot(since)
                self.send(json.dumps({"events": ev, "motion": bins[-4000:], "info": {"window_min": w.a.window_min, "log": w.log_path, "mark_s": w.a.mark_s,
                                                                                     "counters": w.last_click, "mouse_err": w.mouse_err}}), "application/json")
            elif self.path == "/export.csv":
                self.send(w.export_csv(), "text/csv", f"clickwatch-{stamp}.csv")
            elif self.path == "/export.json":
                self.send(w.export_json(), "application/json", f"clickwatch-{stamp}.json")
            else:
                self.send(PAGE, "text/html; charset=utf-8")
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def main(argv=None):
    ap = argparse.ArgumentParser(prog="ko1 clickwatch", description=__doc__.split("\n\n")[0])
    ap.add_argument("--window-min", type=float, default=60, help="rolling window, minutes (default 60)")
    ap.add_argument("--stuck-ms", type=float, default=1500, help="a button held this long is compared with the mouse (default 1500)")
    ap.add_argument("--poll-s", type=float, default=5, help="seconds between reads of the mouse's counters (default 5)")
    ap.add_argument("--port", type=int, default=8777, help="local page port (default 8777; 0 = no page)")
    ap.add_argument("--no-mouse", action="store_true", help="host events only (no reads of the mouse's counters)")
    ap.add_argument("--log-dir", default="clickwatch_logs", help="where the JSON-lines log, the marks and the final export go")
    ap.add_argument("--mark-s", type=float, default=20, help="a mark covers this many seconds before it (default 20)")
    a = ap.parse_args(argv)
    nodes = find_event_nodes()
    if not nodes:
        print("no KO-ONE input device (vendor 373e) in /proc/bus/input/devices: is the receiver or the cable plugged in?", file=sys.stderr)
        return 1
    w = Watch(a)
    print("listening on " + ", ".join(f"{p} ({n})" for p, n in nodes))
    print(f"log: {w.log_path}")
    for fn, args_ in ((w.reader, (nodes,)), (w.poller, ()), (w.stuck_loop, ()), (w.stdin_marks, ())):
        threading.Thread(target=fn, args=args_, daemon=True).start()
    if a.port:
        serve(w, a.port)
        print(f"page: http://127.0.0.1:{a.port}  (Ctrl-C stops and writes the export)")
    print(f"weirdness? press Enter here (type a note first if you like), the page's button or M on the page: marks the last {a.mark_s:g} s")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        base = os.path.join(a.log_dir, time.strftime("clickwatch-export-%Y%m%d-%H%M%S"))
        open(base + ".csv", "w").write(w.export_csv())
        open(base + ".json", "w").write(w.export_json())
        print(f"\nexported {base}.csv and {base}.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
