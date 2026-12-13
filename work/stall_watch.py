#!/usr/bin/env python3
"""stall_watch.py -- plan/61 section 7: catch the ~1 s motion stops live and say which side they are on, from outside the mouse.

    sudo python3 work/stall_watch.py [--gap-ms 40] [--minutes 30] [--elf builds/running/X.elf] [--log FILE.jsonl]

Nothing resident on the mouse, no new firmware. Three sources, each read where it already exists:
  * the host: every motion report as the kernel timestamps it (the receiver's mouse input device, evdev; passive). A STALL is a gap of at
    least --gap-ms between two motion reports with dense motion on both sides (the hand kept moving: not a stop of the user's own);
  * the receiver, once a second over its configuration interface: its link counters (frames received good / CRC, empty slots), the PLL
    (re-locks, frames used, its error range), the report endpoint (reports armed / collected by the host, microframes without a poll);
  * the mouse, only after a stall and only with --elf: its read-source counters (hw_slow_n, hw_sup_n, hw_watch_n, hw_link_n, hw_on/off_n,
    hw_reads), peeked through the receiver.
For each stall: the receiver's counters over the seconds around it against the seconds before, and a verdict:
  RADIO SILENT  the receiver got (almost) no frames during the stop: the mouse stopped sending, or the link dropped (upstream of the receiver);
  LINK UP, NO MOTION  frames kept arriving but fewer reports were armed: the mouse sent frames without motion (keep-alives: its reads or
                its motion stopped, the link did not); a receiver that dropped motion frames would look the same (U, rare);
  HOST          reports were collected but the input device saw none (the host stack);
  UNCLEAR       the 1 s counter windows cannot separate it (a short stall inside a busy second).
Every snapshot and stall goes to --log (JSONL) for later. Ctrl-C ends it with a summary.
"""
import argparse, glob, json, os, select, struct, sys, threading, time
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT, HERE, os.path.join(ROOT, "out")]

EV = struct.Struct("llHHi")                                 # (struct input_event on 64-bit Linux: timeval, type, code, value)
EV_SYN, EV_REL, SYN_REPORT, REL_X, REL_Y = 0, 2, 0, 0, 1
MOUSE_SYMS = ("hw_src", "hw_reads", "hw_on_n", "hw_off_n", "hw_slow_n", "hw_sup_n", "hw_watch_n", "hw_link_n")


def find_event():
    """the receiver's input device that carries relative motion"""
    for d in sorted(glob.glob("/sys/class/input/event*")):
        try:
            name = open(d + "/device/name").read()
            rel = int(open(d + "/device/capabilities/rel").read().split()[-1], 16)
        except (OSError, ValueError):
            continue
        if "KO-ONE" in name and rel & 3:
            return "/dev/input/" + os.path.basename(d)
    raise SystemExit("no KO-ONE receiver input device with motion (is the receiver plugged in?)")


class Receiver:
    """the receiver's counters, one snapshot a second, in a thread (the input reader never waits on it)"""

    def __init__(self, interval=1.0):
        import ko1_linkview as lv, ko1_cfg as kc
        self.r = lv.open_reader(); self.m = kc.Mouse(self.r.l, 0)
        self.interval, self.snaps, self.lock, self.stop, self.err = interval, [], threading.Lock(), False, None
        self.dev = threading.Lock()                        # (one handle to the receiver, one request at a time: the mouse's peeks go through it too;
                                                           #  two handles in two threads took each other's replies and hung, 2026-12-11 19:12)

    def snap(self):
        t0 = time.time()
        d = self.r.read(); p = self.m.pll(); u = self.m.usbdirect()
        good = sum(c["good"] for c in d["buckets"]); crc = sum(c["crc"] for c in d["buckets"])   # (per channel; "table" is the channel list)
        hp = u["host polls (empty endpoint, per microframe)"]
        ph = d["phases"]                                    # (per slot phase mod 16: good / bad / empty slots)
        return {"t": (t0 + time.time()) / 2, "slots": d["slots"], "good": good, "crc": crc, "b_good": sum(x["good"] for x in ph),
                "b_bad": sum(x["bad"] for x in ph), "b_empty": sum(x["empty"] for x in ph), "run": d["run"], "hops": d["hops"],
                "relocks": p["re-locks (after a pause or a jump)"], "pll_frames": p["frames"], "far": p["frames not used (far off)"],
                "err_min": p["error_us"]["min"], "err_max": p["error_us"]["max"], "locked": p["locked"],
                "armed": u["armed"], "collected": u["collected"], "nopoll": hp["without a poll"], "nopoll_run": hp["longest run without a poll"]}

    def run(self):
        while not self.stop:
            t = time.time()
            try:
                with self.dev: s = self.snap()
                with self.lock: self.snaps.append(s); del self.snaps[:-600]
            except Exception as e:                       # (a busy or replugged receiver: keep going, say so once per error kind)
                if str(e) != self.err: print(f"  [receiver read failed: {e}]", flush=True)
                self.err = str(e)
            time.sleep(max(0.05, self.interval - (time.time() - t)))

    def around(self, t0, t1):
        """the snapshot at or before t0 and the first at or after t1 (None until it exists)"""
        with self.lock: s = list(self.snaps)
        a = [x for x in s if x["t"] <= t0]; b = [x for x in s if x["t"] >= t1]
        return (a[-1] if a else None), (b[0] if b else None), s


def rates(a, b):
    dt = b["t"] - a["t"]
    return {k: (b[k] - a[k]) / dt for k in ("good", "crc", "b_empty", "armed", "collected", "nopoll", "relocks", "far", "slots")}, dt


def verdict(during, before, host):
    """rates per s over the receiver window around the stall against the window before it. A 1 s stop inside a ~1 s window shows as a
    drop of most of the rate; a 40 ms one as a few percent: UNCLEAR, the stall's own length says how much drop to expect"""
    if before["good"] <= 0 or before["collected"] <= 0: return "UNCLEAR"
    f, r = during["good"] / before["good"], during["collected"] / before["collected"]
    if f < 0.6: return "RADIO SILENT"
    if r < 0.6: return "LINK UP, NO MOTION"
    if host < 0.6 * during["collected"]: return "HOST"
    return "UNCLEAR"


def live_words(elf):
    """(name, address) of the read / link state worth reading mid-freeze (work/freeze_snap.py's list)"""
    import sensor_sample as ss, stockaddr as sa
    S = _SYMS.setdefault(elf, ss.syms(elf)); mp = sa.Map(elf)
    W = [(n, S[n]) for n in ("hw_reads", "hw_on_n", "hw_off_n", "hw_link_n", "hw_slow_n", "hw_sup_n", "hw_watch_n", "fl_writes") if n in S]
    if "hw_src" in S: W.append(("hw_src(word)", S["hw_src"] & ~3))
    W += [("radio_on/link(B20C)", mp(0x2300B20C)), ("T130.INTEN", 0x5F9A2300), ("grtc_us", 0x5F99C770)]
    return W


def live_snap(elf, rx):
    """the mouse's words and the receiver's counters, twice ~0.5 s apart -> {name: [first, change]}"""
    import ko1_dbg as kd
    W = live_words(elf)
    def one():
        out = {}
        with rx.dev:
            for n, a in W:
                try:
                    w, err, refused = kd.peek3(rx.r.l, 2, a, 1, wait=2.0); out[n] = None if refused or err & 1 else w[0]
                except SystemExit: out[n] = None
            try: r = rx.snap()
            except Exception: r = None
        for k in ("good", "armed"): out["rx_" + k] = r[k] if r else None
        out["t"] = time.time()
        return out
    a = one(); time.sleep(0.5); b = one(); dt = b["t"] - a["t"]
    res = {}
    for k in a:
        if k == "t": continue
        x, y = a[k], b[k]
        res[k] = [x, None if x is None or y is None else ((y - x) & 0xFFFFFFFF) if k.startswith(("hw_", "fl_", "grtc")) else round((y - x) / dt)]
    return res


_SYMS = {}
def mouse_counters(elf, rx):
    """the mouse's read-source counters, peeked through the receiver's handle (target 2) under its lock; a word that does not answer -> None"""
    import sensor_sample as ss, ko1_dbg as kd
    S = _SYMS.setdefault(elf, ss.syms(elf))
    out = {}
    with rx.dev:
        for n in MOUSE_SYMS:
            if n in S:
                try: w, err, refused = kd.peek3(rx.r.l, 2, S[n] & ~3, 1, wait=3.0)
                except SystemExit: out[n] = None; continue
                v = None if refused or err & 1 else w[0]
                out[n] = None if v is None else (v >> 8 * (S[n] & 3) & 0xFF) if n == "hw_src" else v
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--gap-ms", type=float, default=40.0, help="a stall: at least this long between two motion reports (default 40)")
    ap.add_argument("--dense", type=int, default=8, help="motion reports needed in the 20 ms before and after (default 8: the hand moving)")
    ap.add_argument("--speed", type=int, default=40, help="counts (|dx| + |dy|) needed in the 20 ms before and after (default 40): a hand "
                    "reversing slows to ~0 around its own gap, a stall cuts off a moving hand")
    ap.add_argument("--long-ms", type=float, default=150.0, help="a gap out of full motion at least this long is logged even when the hand does "
                    "not move right after (as STOP; default 150)")
    ap.add_argument("--minutes", type=float, default=0, help="stop after this long (default: until Ctrl-C)")
    ap.add_argument("--elf", help="the mouse's ELF: peek its read-source counters after each stall (through the receiver)")
    ap.add_argument("--log", help="JSONL of every receiver snapshot and every stall")
    ap.add_argument("--event", help="the input device (default: found by name)")
    a = ap.parse_args(argv)
    dev = a.event or find_event()
    fd = os.open(dev, os.O_RDONLY | os.O_NONBLOCK)
    rx = Receiver(); th = threading.Thread(target=rx.run, daemon=True); th.start()
    log = open(a.log, "a") if a.log else None
    t_end = time.time() + 60 * a.minutes if a.minutes else None
    gap = a.gap_ms / 1000.0
    import collections
    recent, frame_rel, pending, stalls, n_reports, logged_t, mag = [], False, [], [], 0, 0.0, 0
    live, live_for, live_busy = {}, [None], [False]              # (mid-gap snapshots, by the gap's start)
    hist = collections.deque(maxlen=200000)     # (report times, the last ~25 s at 8 kHz: the host's rate in a receiver window)
    m0 = mouse_counters(a.elf, rx) if a.elf else None
    print(f"watching {dev} (stall: >= {a.gap_ms:g} ms between motion reports, {a.dense} reports in 20 ms on both sides); receiver counters 1/s"
          + (f"; mouse counters now: {m0}" if m0 else ""), flush=True)
    try:
        while t_end is None or time.time() < t_end:
            r, _, _ = select.select([fd], [], [], 0.2)
            if r:
                try: buf = os.read(fd, EV.size * 256)
                except BlockingIOError: buf = b""
                for i in range(0, len(buf) - EV.size + 1, EV.size):
                    sec, usec, typ, code, val = EV.unpack_from(buf, i)
                    if typ == EV_REL and code in (REL_X, REL_Y) and val: frame_rel = True; mag += abs(val)
                    elif typ == EV_SYN and code == SYN_REPORT:
                        if frame_rel:
                            t = sec + usec / 1e6; n_reports += 1
                            if recent and t - recent[-1][0] >= gap:
                                before = [x for x in recent if x[0] >= recent[-1][0] - 0.020]
                                pending.append({"t0": recent[-1][0], "t1": t, "n_before": len(before), "c_before": sum(x[1] for x in before),
                                                "after": [t], "c_after": mag})
                            for p in pending:
                                if t - p["t1"] <= 0.020 and t != p["after"][-1]: p["after"].append(t); p["c_after"] += mag
                            recent.append((t, mag)); del recent[:-64]; hist.append(t)
                        frame_rel = False; mag = 0
            now = time.time()
            if a.elf and recent and not live_busy[0] and now - recent[-1][0] >= 0.3 and recent[-1][0] != live_for[0]:
                before = [x for x in recent if x[0] >= recent[-1][0] - 0.020]
                if len(before) >= a.dense and sum(x[1] for x in before) >= a.speed:   # (motion stopped out of steady motion: a freeze, or the hand)
                    live_for[0] = recent[-1][0]; live_busy[0] = True
                    def take(t0=recent[-1][0]):
                        try: live[t0] = live_snap(a.elf, rx)
                        except Exception as e: live[t0] = {"error": str(e)}
                        live_busy[0] = False
                    threading.Thread(target=take, daemon=True).start()
            # judge pending gaps once the receiver has a snapshot past them
            for p in list(pending):
                if now - p["t1"] < 0.03: continue
                moving_before = p["n_before"] >= a.dense and p["c_before"] >= a.speed
                moving_after = len(p["after"]) >= a.dense and p["c_after"] >= a.speed
                if not moving_before or (not moving_after and p["t1"] - p["t0"] < a.long_ms / 1000.0):
                    pending.remove(p); continue                # (the hand stopped, started or reversed: not a stall)
                p["kind"] = "STALL" if moving_after else "STOP"   # (a long gap out of full motion that the hand did not resume at once: the user
                                                                    #  stopping to say so, or a real stall: logged, marked)
                sa, sb, snaps = rx.around(p["t0"], p["t1"])
                if sb is None:
                    if now - p["t1"] > 5: pending.remove(p)
                    continue
                pending.remove(p)
                prev = [x for x in snaps if x["t"] <= (sa["t"] if sa else p["t0"]) - 1.5]
                st = {"t0": p["t0"], "t1": p["t1"], "ms": round(1000 * (p["t1"] - p["t0"]), 1), "when": time.strftime("%H:%M:%S", time.localtime(p["t0"]))}
                if sa and prev:
                    during, dt = rates(sa, sb); base, _ = rates(prev[-1], sa)
                    host = sum(1 for x in hist if sa["t"] <= x <= sb["t"]) / dt if dt > 0 else 0.0
                    during["host"] = host
                    st.update(during={k: round(v, 1) for k, v in during.items()}, before={k: round(v, 1) for k, v in base.items()},
                              window_s=round(dt, 2), relocks=sb["relocks"] - sa["relocks"], err=(sb["err_min"], sb["err_max"]),
                              nopoll_run=sb["nopoll_run"], v=verdict(during, base, host))
                else:
                    st["v"] = "UNCLEAR (no receiver snapshot before it yet)"
                if a.elf:
                    try:
                        m1 = mouse_counters(a.elf, rx)
                        if m0 and m1.get("hw_reads", 0) < m0.get("hw_reads", 0):
                            st["mouse_restarted"] = True; m0 = None   # (its counters start again from zero: a reset since the last read)
                        st["mouse"] = {k: (None if m1[k] is None or (m0 or {}).get(k, 0) is None else m1[k] - (m0 or {}).get(k, 0)) if k != "hw_src" else m1[k] for k in m1}; m0 = m1
                    except SystemExit as e:
                        st["mouse"] = f"no answer ({e})"
                stalls.append(st)
                st["kind"] = p["kind"]
                print(f"{st['when']}  {p['kind']} {st['ms']:.0f} ms  -> {st['v']}" + ("   (no motion right after: the hand may have stopped)" if p["kind"] == "STOP" else ""), flush=True)
                if "during" in st:
                    d, b = st["during"], st["before"]
                    print(f"    receiver, the {st['window_s']} s around it vs before (per s): frames good {d['good']:.0f} vs {b['good']:.0f}, CRC "
                          f"{d['crc']:.0f} vs {b['crc']:.0f}, empty slots {d['b_empty']:.0f} vs {b['b_empty']:.0f}; reports armed {d['armed']:.0f} vs "
                          f"{b['armed']:.0f}, collected {d['collected']:.0f} vs {b['collected']:.0f}, at the host {d['host']:.0f}; PLL re-locks +{st['relocks']}, error "
                          f"{'none' if st['err'][0] is None else format(st['err'][0], '+.0f') + '..' + format(st['err'][1], '+.0f') + ' us'}; longest run without a host poll {st['nopoll_run']}", flush=True)
                if p["t0"] in live:
                    st["live"] = live.pop(p["t0"])
                    print("    mid-gap (0.3 s in, then +0.5 s): " + ", ".join(f"{k} {v[0] if v[0] is None or k.startswith('rx_') else hex(v[0])} {'' if v[1] is None else ('+' if v[1] >= 0 else '') + str(v[1])}" for k, v in st["live"].items() if isinstance(v, list)), flush=True)
                if st.get("mouse_restarted"):
                    print("    MOUSE RESTARTED since the last read (its counters are since its boot): work/mouse_bootlog.py --via receiver", flush=True)
                if "mouse" in st: print(f"    mouse counters since the last read: {st['mouse']}", flush=True)
                if log: log.write(json.dumps({"stall": st}) + "\n"); log.flush()
            if log:
                with rx.lock: new = [x for x in rx.snaps if x["t"] > logged_t]
                for s in new: log.write(json.dumps({"snap": s}) + "\n")
                if new: logged_t = new[-1]["t"]; log.flush()
    except KeyboardInterrupt:
        pass
    rx.stop = True
    kinds = {}
    for s in stalls: kinds[s["v"]] = kinds.get(s["v"], 0) + 1
    print(f"\n{n_reports} motion reports, {len(stalls)} stalls" + (f": {kinds}" if kinds else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
