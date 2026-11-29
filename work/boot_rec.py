"""boot_rec.py -- the mouse's boot recorder (plan/32, fw/mouse/bootrec.c; in every mouse --trace source build).

  read  FILE         read what the recorder holds (after a boot and some movement), save it as JSON, print the timeline
  loop  N PREFIX     N boots: reset the mouse's radio core (the recorder's op 5), wait for the link, wait while you move the mouse until the recorder
                     is done, read it, save PREFIX_<k>.json. Keep moving the mouse the whole time
  show  FILE         print a saved boot's timeline
  diff  FILE...      what differs between saved boots: order, values, times (spread), the registers at each moment, the phases in the window

Times: TIMER022 at 32 MHz from the recorder's start (soc_early_init_hook, the first C after reset), in us.
"""
import argparse, collections, csv, json, os, statistics, struct, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, ROOT, os.path.join(ROOT, "out")]
REQ, REP, MARK, PAGE, MHZ = 11, 16, 0x42, 14, 32.0
TRN = {1: "read", 2: "burst", 3: "spi_end", 4: "decode", 5: "mcb_in", 6: "mcb_out", 7: "q_put", 8: "q_get", 9: "slot", 10: "frame", 11: "radio", 12: "plock", 13: "cal",
       14: "pl_why", 15: "pl_ph", 16: "pl_p", 17: "pl_fb", 18: "pl_cc", 19: "onset", 20: "onset_why", 21: "counts"}
BRN = {0x40: "boot", 0x41: "prio", 0x42: "irq_en", 0x43: "irq_dis", 0x44: "lr", 0x45: "thread_new", 0x46: "thread_prio", 0x47: "thread_run", 0x48: "thread_susp",
       0x49: "thread_res", 0x4A: "step", 0x4B: "isr", 0x4C: "snap", 0x4D: "reg", 0x4E: "motion", 0x4F: "end"}
STEPS = {1: "main", 2: "kernel clock init", 3: "usb enable", 4: "read timer set-up", 5: "link set-up", 6: "slot timer -> level 0", 7: "radio irq set-up", 8: "RF test: slot -> level 7"}
ISRS = {1: "kernel tick (GRTC)", 2: "USB", 3: "IPC", 4: "SAADC", 5: "PWM"}
MOMENTS = ["boot", "main", "link", "motion", "end", "asked"]
IRQS = [37, 40, 44, 96, 105, 109, 134, 308, 386, 418, 420, 421, 434, 454]
TMRS = ["TIMER020 slot", "TIMER021", "TIMER130 read", "TIMER131"]; TREG = ["MODE", "BITMODE", "PRESCALER", "SHORTS", "INTEN", "CC0", "CC1", "CC2", "CC3"]
LINKS = ["TIMER020", "TIMER021", "TIMER130", "TIMER131", "RADIO", "SPIM"]


def item_name(k):
    if k & 0x8000:
        return f"{LINKS[(k >> 12) & 7]}+{k & 0xFFF:#05x} (DPPI)"
    if k < len(IRQS): return f"irq{IRQS[k]} level/enable"
    k -= len(IRQS)
    if k == 0: return "BASEPRI"
    k -= 1
    if k < 4 * len(TREG): return f"{TMRS[k // len(TREG)]} {TREG[k % len(TREG)]}"
    return "DPPIC020 CHEN"


def item_val(k, v):
    if not k & 0x8000 and k < len(IRQS): return f"level {(v & 0xFF) >> 5}{' on' if v >> 8 & 1 else ' off'}"
    return f"{v:#x}"


_names = None
def fname(a):
    """a stock address (24 low bits as recorded) -> its function's name or address"""
    global _names
    if _names is None:
        import bisect
        Z = os.path.join(ROOT, "out", "analysis", "zmap"); fs = []
        for r in csv.DictReader(open(f"{Z}/functions_mouse.csv")): fs.append((int(r["addr"], 16), r["name"] or ""))
        th = {int(r["entry"], 16): r["name"] for r in csv.DictReader(open(f"{Z}/threads_mouse.csv"))}
        fs.sort(); _names = (fs, [x for x, _ in fs], th, bisect)
    fs, fa, th, bisect = _names
    full = a | 0x0E000000 if a >= 0x0E00000 else a | 0x23000000
    if full & ~1 in th: return f"{th[full & ~1]} ({full & ~1:#x})"
    i = bisect.bisect_right(fa, full & ~1) - 1
    if i >= 0 and fs[i][0] >= 0x0E000000:
        return f"{fs[i][1] or 'f'}+{(full & ~1) - fs[i][0]:#x} ({full & ~1:#x})" if (full & ~1) != fs[i][0] else f"{fs[i][1] or 'f'} ({fs[i][0]:#x})"
    return f"{full:#x}"


def decode(raw):
    """[(word0, word1)] -> events [{t, kind, ...}] (registers attached to their snapshot; LR attached to the event before it)"""
    ev, t0 = [], None
    for a, b in raw:
        i, arg = b & 0xFF, b >> 8
        if i == 0x4D:
            if ev and ev[-1]["kind"] == "snap": ev[-1]["regs"][str(arg)] = a
            continue
        if i == 0x44:
            if ev: ev[-1]["from"] = arg
            continue
        if t0 is None: t0 = a
        e = {"t": ((a - t0) & 0xFFFFFFFF) / MHZ, "kind": BRN.get(i) or TRN.get(i) or f"id{i}", "arg": arg}
        if i == 0x4C: e.update(moment=MOMENTS[arg & 0xFF] if (arg & 0xFF) < len(MOMENTS) else arg, regs={})
        ev.append(e)
    return ev


def label(e):
    k, a = e["kind"], e["arg"]
    if k in ("prio", "irq_en", "irq_dis"):
        irq = a & 0x1FF; s = f"irq{irq}"
        if k == "prio":
            p = (a >> 9) & 0xFF; p = p - 256 if p & 0x80 else p; fl = a >> 17
            lvl = 0 if fl & 1 else (p + 3) & 7
            s += f" prio {p} flags {fl} -> level {lvl}"
        return f"{k} {s}"
    if k in ("thread_new", "thread_run"): return f"{k} {fname(a)}"
    if k == "thread_prio":
        p = a & 0xFF; p = p - 256 if p & 0x80 else p; d = a >> 8
        return f"{k} {p} delay {'forever' if d == 0xFFFF else f'{d} ticks ({d / 31.25:.1f} ms)'}"
    if k in ("thread_susp", "thread_res"): return f"{k} thread {a | 0x23000000:#x}"
    if k == "step": return f"step {STEPS.get(a & 0x7F, a & 0x7F)}{' returns' if a & 0x80 else ''}"
    if k == "isr": return f"isr {ISRS.get(a, a)}"
    if k == "snap": return f"snapshot at {e['moment']} ({len(e['regs'])} registers)"
    return f"{k} {a}"


def sig(e):
    """what an event is, without its time (for matching across boots)"""
    if e["kind"] in TRN.values() or e["kind"] == "isr": return e["kind"] + (f" {ISRS.get(e['arg'], e['arg'])}" if e["kind"] == "isr" else "")
    return label(e) + (f" from {fname(e['from'])}" if "from" in e else "")


# ---- the device
def link_for(via):
    import mouse_trace
    return mouse_trace.link_for(via)


def cmd(link, target, op, a=0, b=0, wait=30.0, reply=True):
    import ko1_cfg as kc
    t_end, said, bad = time.monotonic() + wait, False, 0
    while True:
        try:
            n = link.xfer(kc.pkt(target, REQ, 1, 0x96, 1, MARK, op, a, b), rounds=4, poll=30)
            if not reply: return None
            if n[3] == REP and n[6] == MARK and n[7] == (op if op != 2 else 0x80 | (a & 0x7F)):
                return bytes(n)
            bad += 1
            if bad > 8: raise SystemExit(f"the mouse does not answer the boot recorder (op {op}; last reply {bytes(n[:12]).hex(' ')}): a --trace source build from 2026-11-29 on?")
            time.sleep(0.05)
        except kc.CfgError as e:
            if not reply: return None
            if time.monotonic() > t_end: raise SystemExit(f"boot_rec: {e}")
            if not said: print("waiting for the mouse on the radio link (move it) ...", flush=True); said = True
            time.sleep(0.5)


def status(link, target, op=0, wait=30.0):
    for _ in range(8):
        n = cmd(link, target, op, wait=wait)
        if n[15] * 64 == 1536 and n[16] >= 1:
            return dict(state=n[8], head=n[9] | n[10] << 8, now=struct.unpack_from("<I", n, 11)[0], version=n[16], t_motion=(n[17] | n[18] << 8 | n[19] << 16) << 8)
        time.sleep(0.05)
    raise SystemExit(f"boot_rec: no valid status reply (last {n[:20].hex(' ')})")


def read_raw(link, target, head):
    npg = (8 * head + PAGE - 1) // PAGE; pages = []
    for p in range(npg):
        got = [cmd(link, target, 2, p & 0xFF, p >> 8)[8:8 + PAGE] for _ in range(2)]
        for _ in range(4):                                 # (over the radio a page can arrive damaged: two reads that agree)
            if got[-1] == got[-2]: break
            got.append(cmd(link, target, 2, p & 0xFF, p >> 8)[8:8 + PAGE])
        pages.append(got[-1])
        if p % 50 == 49: print(f"  {p + 1}/{npg} pages", flush=True)
    b = b"".join(pages)[:8 * head]
    return [struct.unpack_from("<II", b, 8 * k) for k in range(head)]


def take(link, target, path, wait_done=60.0):
    t_end = time.monotonic() + wait_done
    while True:
        s = status(link, target)
        if s["state"] == 2 or time.monotonic() > t_end: break
        if s["state"] == 0: raise SystemExit("boot_rec: the recorder is off (not a trace build, or never started)")
        print(f"  recording ({s['head']} records{', motion seen' if s['t_motion'] else ': move the mouse'}) ...", flush=True); time.sleep(1.0)
    if s["state"] != 2: print("  not done in time: reading what it has")
    cmd(link, target, 4); s = status(link, target)                # (a snapshot now: the state after the window)
    raw = read_raw(link, target, s["head"])
    d = {"status": s, "raw": raw, "taken": time.time()}
    json.dump(d, open(path, "w")); print(f"  wrote {path} ({len(raw)} records)")
    return d


# ---- reports
def show(d, full=False):
    ev = decode(d["raw"]); tm = next((e["t"] for e in ev if e["kind"] == "motion"), None)
    for e in ev:
        if e["kind"] in TRN.values() and not full and tm is not None and e["t"] > tm: continue
        line = f"{e['t']:12.1f} us  {label(e)}" + (f"   (called from {fname(e['from'])})" if "from" in e else "")
        print(line)
        if e["kind"] == "snap":
            for k, v in sorted(e["regs"].items(), key=lambda kv: int(kv[0])):
                print(f"{'':18s}{item_name(int(k)):28s} {item_val(int(k), v)}")
    w = window(ev)
    if w: print("window after the first motion:", ", ".join(f"{k} {v}" for k, v in w.items()))


def window(ev):
    """the phases in the window after the first motion: read and slot periods, the read's phase after the slot, the level-4 interrupts' phase in the read period"""
    tm = next((e["t"] for e in ev if e["kind"] == "motion"), None)
    if tm is None: return {}
    W = [e for e in ev if e["t"] >= tm]
    rd = [e["t"] for e in W if e["kind"] == "read"]; sl = [e["t"] for e in W if e["kind"] == "slot"]
    out = {}
    if len(rd) > 2: out["read period"] = f"{statistics.median(b - a for a, b in zip(rd, rd[1:])):.2f} us"
    if len(sl) > 2: out["slot period"] = f"{statistics.median(b - a for a, b in zip(sl, sl[1:])):.2f} us"
    if rd and sl:
        import bisect
        ph = [r - sl[bisect.bisect_right(sl, r) - 1] for r in rd if bisect.bisect_right(sl, r) > 0]
        if ph: out["read after slot"] = f"median {statistics.median(ph):.1f} us, range {min(ph):.1f}..{max(ph):.1f}"
    if len(rd) > 2:
        import bisect
        per = statistics.median(b - a for a, b in zip(rd, rd[1:]))
        for k, n in ISRS.items():
            xs = [e["t"] for e in W if e["kind"] == "isr" and e["arg"] == k]
            ph = [x - rd[bisect.bisect_right(rd, x) - 1] for x in xs if bisect.bisect_right(rd, x) > 0]
            if ph: out[f"{n} after read"] = f"{len(ph)}x, " + " ".join(f"{p:.0f}" for p in ph[:12]) + f" us (of {per:.0f})"
    return out


def diff(paths):
    boots = [(os.path.basename(p), decode(json.load(open(p))["raw"])) for p in paths]
    print(f"{len(boots)} boots")
    # boot events (before the first motion, trace points and interrupts left out): occurrence k of each signature, its order and time
    occ = []
    for name, ev in boots:
        tm = next((e["t"] for e in ev if e["kind"] == "motion"), float("inf")); n = collections.Counter(); seq = []
        for e in ev:
            if e["t"] > tm or e["kind"] in TRN.values() or e["kind"] == "isr" or e["kind"] == "snap": continue
            s = sig(e); seq.append(((s, n[s]), e["t"])); n[s] += 1
        occ.append(dict(seq))
    keys = set().union(*occ); order = [[k for k in o] for o in occ]
    print("\n== boot events present in some boots only")
    for k in sorted(keys, key=lambda k: statistics.median([o[k] for o in occ if k in o])):
        have = sum(k in o for o in occ)
        if have != len(occ): print(f"  {have}/{len(occ)}  {k[0]}" + (f" (#{k[1] + 1})" if k[1] else ""))
    print("\n== order: events whose rank differs between boots")
    common = [k for k in keys if all(k in o for o in occ)]
    ranks = [{k: i for i, k in enumerate(sorted(common, key=lambda k: o[k]))} for o in occ]
    moved = [(k, sorted({r[k] for r in ranks})) for k in common if len({r[k] for r in ranks}) > 1]
    for k, rs in sorted(moved, key=lambda x: x[1][0]): print(f"  ranks {rs}  {k[0]}" + (f" (#{k[1] + 1})" if k[1] else ""))
    if not moved: print("  none: the same order in every boot")
    print("\n== times (us after the recorder's start): spread across boots, largest first")
    sp = sorted(((max(o[k] for o in occ) - min(o[k] for o in occ), k) for k in common), reverse=True)
    for s, k in sp[:25]:
        ts = [o[k] for o in occ]
        print(f"  spread {s:10.1f}  median {statistics.median(ts):12.1f}  {k[0]}" + (f" (#{k[1] + 1})" if k[1] else ""))
    print("\n== registers at each moment that differ between boots")
    for m in MOMENTS:
        vals = collections.defaultdict(list)
        for name, ev in boots:
            regs, seen = {}, False
            for e in ev:                                   # (snapshots after the first list changes only: carry the values forward)
                if e["kind"] == "snap":
                    regs.update(e["regs"])
                    if e["moment"] == m: seen = True; break
            if seen:
                for k, v in regs.items(): vals[k].append(v)
        if not vals: continue
        dif = {k: v for k, v in vals.items() if len(set(v)) > 1 and not item_name(int(k)).split()[-1].startswith("CC")}
        print(f"  at {m}: {len(dif)} differ" + "".join(f"\n      {item_name(int(k)):28s} " + " ".join(item_val(int(k), x) for x in v) for k, v in sorted(dif.items(), key=lambda kv: int(kv[0]))))
    print("\n== the window after the first motion, per boot")
    for name, ev in boots:
        print(f"  {name}: " + "; ".join(f"{k} {v}" for k, v in window(ev).items()))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="boot_rec.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=("read", "loop", "show", "diff"))
    ap.add_argument("args", nargs="+")
    ap.add_argument("--via", choices=("auto", "receiver", "wired"), default="receiver")
    ap.add_argument("--full", action="store_true", help="show: also the trace points after the first motion")
    a = ap.parse_args(argv)
    if a.what == "show": show(json.load(open(a.args[0])), a.full); return 0
    if a.what == "diff": diff(a.args); return 0
    link, target = link_for(a.via)
    if a.what == "read":
        show(take(link, target, a.args[0])); return 0
    n, prefix = int(a.args[0]), a.args[1]
    for k in range(n):
        print(f"== boot {k + 1}/{n}: resetting the mouse's radio core", flush=True)
        cmd(link, target, 5, reply=False); time.sleep(1.5)
        take(link, target, f"{prefix}_{k}.json")
    diff([f"{prefix}_{k}.json" for k in range(n)])
    return 0


if __name__ == "__main__":
    sys.exit(main())
