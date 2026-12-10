#!/usr/bin/env python3
"""mouse_trace.py -- the mouse's hot-path timestamp trace (plan/27; a source build with --trace: fw/motion/trace.h, fw/mouse/trace.c), read live.

    python3 work/mouse_trace.py [--via auto|receiver|wired] [--captures N] [--json FILE]

Arms the trace (GET 0x96 length 11, 'T'), waits until its ring is full (1024 events, a few ms of reads), reads it back page by page and prints the
hot path's timing: per read, timer -> burst start -> SPI end -> decode -> motion callback (in / out) -> the motion queue; per motion entry, its wait in
the queue until the slot takes it; the slot and read periods and the read's phase in the slot. The timer's frequency is measured against the host's
clock (two status reads seconds apart), so no clock setting is assumed. Move the mouse while it captures.
"""
import argparse
import json
import os
import statistics
import struct
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT, os.path.join(ROOT, "out")]
NAMES = {1: "read", 2: "burst", 3: "spi_end", 4: "decode", 5: "mcb_in", 6: "mcb_out", 7: "q_put", 8: "q_get", 9: "slot", 10: "frame", 11: "radio", 12: "plock", 13: "cal", 14: "pl_why", 15: "pl_ph", 16: "pl_p", 17: "pl_fb", 18: "pl_cc", 19: "onset", 20: "onset_why", 21: "counts", 22: "usof", 23: "pulse", 24: "grid", 25: "tx", 26: "step", 27: "irq_in", 28: "irq_out"}
REQ, REP, MARK, PAGE, MOTION_Q = 11, 16, 0x54, 14, 2


def link_for(via):
    import ko1_cfg as kc, ko1_hid as kh
    if via == "auto":
        via = "wired" if kc.find_nodes(kc.PID_WIRED) else "receiver"
    t_end, said = time.monotonic() + 15, False
    while True:                                            # (a link switch soft-resets the mouse: its USB is gone ~2 s; wait until a read-only status gets through)
        try:
            dev, pid = kc.open_device(via)
            link, target = kc.Link(dev, 0.02), 0 if pid == kc.PID_WIRED else 2
            if via == "wired": link.xfer(kc.pkt(target, REQ, 1, 0x96, 1, MARK, 0, 0, 0), rounds=4, poll=30)
            return link, target
        except (OSError, SystemExit, kc.CfgError, kh.HidOpenError) as e:   # (HidOpenError: a node just re-created is root's until udev applies its rule)
            if time.monotonic() > t_end: raise SystemExit(f"mouse_trace: the mouse does not answer over {via}: {e}")
            if not said: print(f"waiting for the mouse on {via} (it resets when its link mode changes) ...", flush=True); said = True
            try: dev.close()
            except Exception: pass  # noqa: BLE001
            time.sleep(0.5)


def cmd(link, target, op, a=0, b=0, wait=20.0):
    """One trace command. Over the receiver, the dongle answers 0xA4 itself while the mouse is not linked (unplugged cable, asleep, just flashed):
    retried until `wait` seconds have passed."""
    import ko1_cfg as kc
    t_end, said, bad = time.monotonic() + wait, False, 0
    while True:
        try:
            n = link.xfer(kc.pkt(target, REQ, 1, 0x96, 1, MARK, op, a, b), rounds=4, poll=30)
            if n[3] == REP and n[6] == MARK and n[7] == (op if op != 2 else 0x80 | (a & 0x7F)):
                break
            bad += 1                                       # (over the radio: a late reply to the previous command; send again)
            if bad > 8:
                raise SystemExit(f"the mouse does not answer the trace command (op {op}; last reply {bytes(n[:12]).hex(' ')}): not a source build with --trace?")
            time.sleep(0.05)
            continue
        except kc.CfgError as e:
            if time.monotonic() > t_end:
                raise SystemExit(f"mouse_trace: {e}\n  (0xA4 is the dongle saying the mouse is not linked: unplug the mouse's cable, move it, and run again)")
            if not said:
                print("waiting for the mouse on the radio link (unplug its cable, move it) ...", flush=True); said = True
            time.sleep(0.5)
    return bytes(n)


def status(link, target, op=0):
    """op 0 / 1 / 3 -> the status; a reply without the trace's version and ring size (a late or foreign one over the radio) is asked again."""
    for _ in range(8):
        n = cmd(link, target, op); t = time.monotonic()
        if n[16] in (1, 2, 3) and n[15] * 64 == 1024:
            return dict(state=n[8], head=n[9] | n[10] << 8, now=struct.unpack_from("<I", n, 11)[0], cap=n[15] * 64, version=n[16], host=t, onset_ch=n[17] if n[16] >= 2 else None, wrapped=bool(n[18]) if n[16] >= 3 else False)
        time.sleep(0.05)
    raise SystemExit(f"mouse_trace: no valid status reply (last {n[:18].hex(' ')})")


def read_ring(link, target, head, rot=0):
    """The ring's events. A page can arrive damaged over the radio (14 bytes, no checksum): an event with an unknown id or a time outside the capture's
    order marks its pages, which are read again until two reads agree (at most 6 times); what stays bad is dropped and counted."""
    npg = (8 * head + PAGE - 1) // PAGE
    page = lambda p: cmd(link, target, 2, p & 0xFF, p >> 8)[8:8 + PAGE]
    pages = [page(p) for p in range(npg)]
    evs = lambda: [(struct.unpack_from("<I", b"".join(pages), 8 * k)[0], b"".join(pages)[8 * k + 4], int.from_bytes(b"".join(pages)[8 * k + 5:8 * k + 8], "little")) for k in [(j + rot) % head for j in range(head)]]   # (rot: a wrapped ring, oldest first; the argument's 24 bits: TR_TX, TR_GRID and TR_USOF carry more than a byte)
    def bad_events(ev):
        t0, bad = ev[0][0] if ev else 0, set()
        prev = 0
        for k, (t, i, _) in enumerate(ev):
            d = (t - t0) & 0xFFFFFFFF
            if i not in NAMES or d < prev or d > 32_000_000:        # (a capture lasts milliseconds; 1 s at 32 MHz is far beyond it)
                bad.add(k)
            else:
                prev = d
        return bad
    fixed = 0
    for _ in range(4):
        bad = bad_events(evs())
        if not bad:
            break
        for p in sorted({(8 * k + o) // PAGE for k in bad for o in (0, 7)}):
            seen = [pages[p]]
            for _ in range(6):
                b = page(p)
                if b in seen:
                    pages[p] = b; fixed += 1; break
                seen.append(b)
    ev = evs(); bad = bad_events(ev)
    if fixed or bad:
        print(f"  readback: {fixed} damaged page(s) read again, {len(bad)} event(s) still bad and dropped")
    return [e for k, e in enumerate(ev) if k not in bad]


def q(xs):
    xs = sorted(xs)
    if not xs:
        return "-"
    pick = lambda f: xs[min(len(xs) - 1, int(f * len(xs)))]
    return f"n {len(xs):4d}  min {xs[0]:7.2f}  med {pick(.5):7.2f}  p90 {pick(.9):7.2f}  p99 {pick(.99):7.2f}  max {xs[-1]:7.2f} us"


PAUSE_MS = 3.0                                             # (an onset: the MOTION pin's first edge after this long without one)


def onsets(ev, mhz, usr):
    """The onset probe (trace version 2): each MOTION edge after a pause -> the first motion after it, step by step, from the edge."""
    import bisect
    out = {k: [] for k in ("onset -> read", "onset -> spi_end", "onset -> q_put (motion)", "onset -> frame build taking it", "onset -> radio after it")}
    edges = [t for t, i, _ in ev if i == 19]
    trig = {t: True for t, i, x in ev if i == 19 and x & 0x80}     # (the firmware's own trigger, trace v3: an edge after 3 ms without one)
    if not edges:
        return {}
    gap, t_first = PAUSE_MS * 1000 * mhz, ev[0][0]
    ts = [e[0] for e in ev]
    prev = None
    for t in edges:
        fresh = trig.get(t) or (prev is None and t - t_first >= gap) or (prev is not None and t - prev >= gap)
        prev = t
        if not fresh:
            continue
        j = bisect.bisect_right(ts, t)
        first = {}
        x = next(a_ for tt, i, a_ in ev if tt == t and i == 19)
        if x >> 4 & 7 == 1:                                # (the v3 build of 2026-11-27: the edge recorded after its action, and the extra read preempts the
            back = bisect.bisect_left(ts, t - 80 * mhz)    #  handler at once: the read's events come first; the edge's time is then late, its read path)
            rd = [k for k in range(back, j) if ev[k][1] == 1]
            if rd: first["r"] = ev[rd[-1]][0]; t = ev[rd[-1]][0]; j = rd[-1] + 1
        for tt, i, arg in ev[j:j + 400]:
            if i == 1 and "r" not in first: first["r"] = tt
            elif i == 3 and "r" in first and "s" not in first: first["s"] = tt
            elif i == 7 and arg == (0x10 | MOTION_Q) and "p" not in first: first["p"] = tt
            elif i == 8 and arg == (0x10 | MOTION_Q) and "p" in first and "g" not in first: first["g"] = tt
            elif i == 11 and "g" in first and "x" not in first: first["x"] = tt; break
        for k, n in (("r", "onset -> read"), ("s", "onset -> spi_end"), ("p", "onset -> q_put (motion)"), ("g", "onset -> frame build taking it"), ("x", "onset -> radio after it")):
            if k in first: out[n].append(usr(first[k] - t))
    out["onsets (pauses >= %g ms)" % PAUSE_MS] = [1.0] * len(out["onset -> read"])
    return out


def timeline(ev, mhz):
    """From 1 ms before the onset trigger to the end: reads, the sensor's motion byte (decode), motion_cb's flags (bit 0 motion, bit 1 lifted, trace v3
    after 2026-11-28), motion puts, MOTION edges and the onset read's action."""
    tr = [k for k, e in enumerate(ev) if e[1] == 19 and e[2] & 0x80] or [k for k, e in enumerate(ev) if e[1] == 19]
    if not tr:
        print("  timeline: no onset in this capture"); return
    T = ev[tr[0]][0]
    print("  timeline (us from the onset):")
    for t, i, x in ev:
        d = ((t - T) & 0xFFFFFFFF if t >= T else -((T - t) & 0xFFFFFFFF)) / mhz
        if d < -1000 or i not in (1, 4, 5, 7, 19, 20, 11): continue
        what = {1: "read", 4: f"sensor motion byte {x:#04x}" + (" (motion)" if x & 0x80 else ""), 5: "motion_cb" + (" motion" if x & 1 else "") + (" LIFTED" if x & 2 else ""),
                7: f"queue put {'ok' if x & 0x10 else 'refused'}", 19: "MOTION edge" + (" (trigger)" if x & 0x80 else "") + (" armed" if x & 1 else ""),
                20: "onset read: " + {1: "extra read", 2: "next read close", 3: "deferred", 4: "timer stopped"}.get(x, str(x)), 11: "radio"}[i]
        print(f"    {d:9.1f}  {what}")


def analyse(ev, mhz):
    cal = [((b[0] - a[0]) & 0xFFFFFFFF) for a, b in zip(ev, ev[1:]) if a[1] == 13 and b[1] == 13]
    over = sorted(cal)[len(cal) // 2] if cal else 0           # (one point's own cost, in ticks: each stage below spans one point more than its code)
    us = lambda d: max(0, (d & 0xFFFFFFFF) - over) / mhz
    usr = lambda d: (d & 0xFFFFFFFF) / mhz                   # (periods and phases: points on both ends, nothing to subtract)
    out, stages = {}, {k: [] for k in ("read->burst", "burst->spi_end", "spi_end->decode", "decode->mcb_in", "mcb_in->mcb_out", "read->q_put (motion)", "q_put->q_get (motion queue wait)",
                                       "read period", "slot period", "read phase in slot (from slot boundary)")}
    reads = [k for k, e in enumerate(ev) if e[1] == 1]
    for a, b in zip(reads, reads[1:] + [len(ev)]):
        seg = ev[a:b]; t0 = seg[0][0]; first = {}
        for t, i, arg in seg[1:]:
            if i == 7 and (arg & 0xF) != MOTION_Q:
                continue
            first.setdefault(i, t)
        for x, y, name in ((None, 2, "read->burst"), (2, 3, "burst->spi_end"), (3, 4, "spi_end->decode"), (4, 5, "decode->mcb_in"), (5, 6, "mcb_in->mcb_out"), (None, 7, "read->q_put (motion)")):
            if y in first and (x is None or x in first):
                stages[name].append(us(first[y] - (t0 if x is None else first[x])))
    rt = [ev[k][0] for k in reads]
    stages["read period"] = [usr(b - a) for a, b in zip(rt, rt[1:])]
    cn = [x for t, i, x in ev if i == 21]                  # (each read's |dx| + |dy|, in order: how evenly the sensor's counts come out read by read)
    if len(cn) >= 5:
        dev, zero, mv = [], 0, 0
        for k in range(2, len(cn) - 2):
            nb = (cn[k - 2] + cn[k - 1] + cn[k + 1] + cn[k + 2]) / 4
            if nb >= 2:                                    # (moving: the neighbours carry counts)
                mv += 1; zero += cn[k] == 0; dev.append(cn[k] / nb)
        stages.setdefault("counts per read while moving", []).extend(c for c, k in zip(cn[2:-2], range(2, len(cn) - 2)) if (cn[k - 2] + cn[k - 1] + cn[k + 1] + cn[k + 2]) / 4 >= 2)
        stages.setdefault("a read's counts / its 4 neighbours' mean (1 = even)", []).extend(dev)
        out["empty reads while moving"] = f"{zero} of {mv}"
        d = [c - (a_ + b_) / 2 for a_, c, b_ in zip(cn, cn[1:], cn[2:])]
        if len(d) > 3:
            import statistics as _s
            m = _s.mean(d); v = sum((x - m) ** 2 for x in d)
            out["read-to-read alternation (lag-1 correlation of the detrended counts; strongly negative = high / low / high)"] = round(sum((x - m) * (y - m) for x, y in zip(d, d[1:])) / v, 3) if v else 0
    st = [t for t, i, x in ev if i == 9 and x & 1] or [t for t, i, _ in ev if i == 9]   # (slot starts: the boundary compare; older builds record no mask)
    stages["slot period"] = [usr(b - a) for a, b in zip(st, st[1:])]
    import bisect
    for t in rt:
        j = bisect.bisect_right(st, t) - 1
        if 0 <= j:
            stages["read phase in slot (from slot boundary)"].append(usr(t - st[j]))
    fb = [t for t, i, x in ev if i == 9 and x & 8]           # (the slot interrupt's CC6: this slot's frame is built and sent)
    for t in fb:
        j = bisect.bisect_right(st, t) - 1
        if 0 <= j: stages.setdefault("frame build in slot (from slot boundary)", []).append(usr(t - st[j]))
    puts = [t for t, i, arg in ev if i == 7 and arg == (0x10 | MOTION_Q)]
    for t in puts:                                         # (+: the motion entry was in the queue before the next frame build; -: it missed the one just before)
        j = bisect.bisect_left(fb, t)
        if j < len(fb): stages.setdefault("motion put -> next frame build (margin)", []).append(usr(fb[j] - t))
        if j > 0: stages.setdefault("motion put after the last frame build", []).append(usr(t - fb[j - 1]))
    # (the motion entries that waited past their first frame build: what each slot in between did instead)
    slots = [t for t, i, x in ev if i == 9 and x & 1]
    why = {}
    gi = 0
    for t in puts:
        nb = [f for f in fb if f > t]
        g = [tt for tt, i, x in ev if i == 8 and x == (0x10 | MOTION_Q) and tt > t]
        if not nb or not g or g[0] < nb[0] + 30 * mhz:      # (taken at its first frame build: nothing to explain)
            continue
        for f in nb:
            if f >= g[0] - 1: break                       # (the build that took it)
            j = bisect.bisect_right([tt for tt, *_ in ev], f)
            took = [x & 0xF for tt, i, x in ev[j:j + 12] if i == 8 and x & 0x10 and tt - f < 30 * mhz]
            built = [x for tt, i, x in ev[j:j + 12] if i == 10 and tt - f < 30 * mhz]
            k = "a frame from queue " + ",".join(map(str, sorted(set(took)))) if took else "no frame built (a resend or nothing to send)" if not built or built[0] == 0 else "a frame, no queue taken"
            why[k] = why.get(k, 0) + 1
    if why: out["skipped builds"] = why
    pl = [x - 128 for t, i, x in ev if i == 12]
    if pl: stages["phase lock error (read phase - target)"] = pl
    if cal: stages["trace point cost (subtracted from the stages)"] = [c / mhz for c in cal]
    from collections import Counter
    diag = {n: Counter(x for t, i, x in ev if i == k) for k, n in ((14, "phase lock left early, reason (1 radio off, 2 no period, 3 no slot timer, 4 phase >= slot, 5 frame build >= slot)"),
                                                                   (15, "slot timer count captured (CC7)"), (16, "slot period (CC3)"), (17, "frame build (CC6)"), (18, "read period (read timer CC0)"))}
    out["diag"] = {n: dict(c.most_common(6)) for n, c in diag.items() if c}
    gets = [t for t, i, arg in ev if i == 8 and arg == (0x10 | MOTION_Q)]
    gi = 0                                                 # (FIFO: each motion entry put is taken by the first take after it not yet matched)
    for t in puts:
        while gi < len(gets) and gets[gi] < t:
            gi += 1
        if gi < len(gets):
            stages["q_put->q_get (motion queue wait)"].append(us(gets[gi] - t)); gi += 1
    lift = [t for t, i, x in ev if i == 5 and x & 2]
    if lift: out["reads with the sensor's lift flag"] = len(lift)
    for k, v in onsets(ev, mhz, usr).items():
        stages[k] = v
    out["stages"] = stages
    out["counts"] = {NAMES.get(i, str(i)): sum(1 for e in ev if e[1] == i) for i in sorted({e[1] for e in ev})}
    out["refused motion puts"] = sum(1 for e in ev if e[1] == 7 and e[2] == MOTION_Q)
    WHY = {1: "extra read", 2: "next read close", 3: "deferred to the read in flight", 4: "read timer stopped"}
    armed = Counter(WHY.get(x, str(x)) for t, i, x in ev if i == 20) or Counter(WHY.get(x >> 4 & 7, str(x >> 4 & 7)) for t, i, x in ev if i == 19 and x & 1)
    if armed: out["onset read (armed edges)"] = dict(armed)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="mouse_trace.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--via", choices=("auto", "receiver", "wired"), default="receiver", help="receiver (default: the hot path is the radio one), wired, auto")
    ap.add_argument("--captures", type=int, default=5, help="captures to take (each one ring, a few ms of reads); default 5")
    ap.add_argument("--json", help="write the raw events and the analysis here")
    ap.add_argument("--sampler", action="store_true", help="the long-term sampler (trace builds after 2026-11-29): a record per 64 reads (16 ms at 4 kHz) for up to "
                    "512 records: the motion queue wait, read -> queue, the read's phase in the slot and the counts, as time series. Move the mouse the whole time")
    ap.add_argument("--no-poll", action="store_true", help="with --sampler: no progress polls while it records (a request runs in the USB interrupt in "
                    "--usb-isr-debug builds, above the reads: it moves them); waits 10 s, then reads")
    ap.add_argument("--wait-resend", type=int, metavar="SECONDS", help="each capture: the ring wraps until the mouse resends a frame (TR_TX kind 2, "
                    "a lost one), then keeps half a ring after it (trace builds with TR_TX, plan/38); gives up after SECONDS")
    ap.add_argument("--wait-stall", type=int, metavar="SECONDS", help="each capture: the ring wraps until a link stall (4 resends in a row, or no frame sent for 1 ms: arm mode 5, plan/50), "
                    "then holds half a ring after it; up to SECONDS per capture")
    ap.add_argument("--wait-late-read", type=int, metavar="SECONDS", help="each capture: the ring wraps until a read comes over 150 us and 1.5x the last "
                    "interval late (a read-cadence stall; trace builds from 2026-12-05), then keeps half a ring after it; gives up after SECONDS")
    ap.add_argument("--onset", action="store_true", help="each capture waits for an onset (trace v3): hold the mouse still for a moment, then move; the ring keeps the "
                                                         "pause before it and stops half a ring after it (--captures onsets)"),
    ap.add_argument("--after", type=int, choices=range(1, 8), default=None, metavar="1..7", help="with --onset: how much of the ring follows the onset, in eighths (default 4)")
    ap.add_argument("--quiet-radio", action="store_true", help="leave out the radio's per-slot events (slot, frame build, queue takes): a capture spans ~4x the reads")
    ap.add_argument("--timeline", action="store_true", help="with --onset: print the reads, the sensor's motion byte, motion / lift flags, queue puts and MOTION edges "
                                                            "from 1 ms before each onset to the capture's end"),
    ap.add_argument("--wired-readback", action="store_true", help="capture over the radio, then read the ring over the mouse's cable (plug it in when asked): "
                                                                   "seconds instead of minutes, no damaged pages. One capture")
    ap.add_argument("--read-only", action="store_true", help="with --wired-readback: no new capture, read what the ring holds (the cable already in)")
    ap.add_argument("--from-json", metavar="FILE", help="analyse a saved run again (no device)")
    ap.add_argument("--mhz", type=float, help="the timer's frequency instead of the measured one (with --from-json: instead of the saved one)")
    a = ap.parse_args(argv)
    if a.from_json and a.sampler:
        return sampler_report(json.load(open(a.from_json)))
    if a.from_json:
        d = json.load(open(a.from_json)); mhz = a.mhz or d["mhz"]
        if not 20 < mhz < 40 and not a.mhz:
            print(f"the saved timer frequency {mhz:.3f} MHz is not plausible (TIMER022 runs at 32 MHz): using 31.91; give --mhz to choose"); mhz = 31.91
        caps = []
        for ev in d["captures"]:                           # (a saved run cannot be read again: its impossible events are dropped)
            ev = [tuple(e) for e in ev]; keep, prev = [], 0
            for t, i, x in ev:
                dd = (t - ev[0][0]) & 0xFFFFFFFF
                if i in NAMES and prev <= dd <= 32_000_000:
                    keep.append((t, i, x)); prev = dd
            if len(keep) < len(ev): print(f"  {len(ev) - len(keep)} impossible event(s) dropped (damaged in the readback)")
            caps.append(keep)
        report(caps, mhz)
        return 0
    if a.wired_readback:
        return wired_run(a)
    link, target = link_for(a.via)
    if a.sampler:
        return sampler_run(link, target, a)
    s0 = status(link, target, 1)                            # (arm once: starts the timer)
    time.sleep(2.0)
    s1 = status(link, target, 3)
    mhz = ((s1["now"] - s0["now"]) & 0xFFFFFFFF) / (s1["host"] - s0["host"]) / 1e6
    print(f"trace v{s1['version']}, ring {s1['cap']} events; timer {mhz:.3f} MHz (measured over {s1['host'] - s0['host']:.2f} s)")
    if a.mhz:
        mhz = a.mhz
    elif not 30 < mhz < 34:                                # (TIMER022 runs at 32 MHz; the host's two reads carry the radio's latency)
        print(f"  not plausible: TIMER022 runs at 32 MHz; using 32.0 (give --mhz to choose)"); mhz = 32.0
    allev, res = [], None
    if a.onset and s1["version"] < 3:
        raise SystemExit("--onset: this build's trace is v%d, the onset trigger needs v3 (a source build with --trace, after 2026-11-27)" % s1["version"])
    for c in range(a.captures):
        wl = getattr(a, "wait_late_read", None); ws = getattr(a, "wait_stall", None)
        wr = getattr(a, "wait_resend", None) or wl or ws
        cmd(link, target, 1, 5 if ws else 4 if wl else 3 if wr else 1 if a.onset else 0, (a.after or 0) | (8 if a.quiet_radio else 0))
        t_end = time.monotonic() + (wr if wr else 60 if a.onset else 3)
        if a.onset: print(f"capture {c + 1}: hold the mouse still, then flick it ...", flush=True)
        if wr: print(f"capture {c + 1}: waiting for a {'link stall' if ws else 'late read' if wl else 'resend'} (up to {wr} s) ...", flush=True)
        while True:
            s = status(link, target)
            if s["state"] == 2 or time.monotonic() > t_end:
                break
            time.sleep(2.0 if wr else 0.05)                # (a request moves the reads in --usb-isr-debug builds: few while waiting)
        status(link, target, 3)
        if (a.onset or wr) and s["state"] != 2:
            print(f"capture {c + 1}: no {'link stall' if ws else 'late read' if wl else 'resend' if wr else 'onset'} within the wait"); continue
        n = 1024 if s["wrapped"] else s["head"]
        ev = read_ring(link, target, n, s["head"] % 1024 if s["wrapped"] else 0)
        allev.append(ev)
        if a.json: json.dump({"mhz": mhz, "captures": allev}, open(a.json, "w"))   # (after every capture: a long run that is stopped keeps what it has)
        print(f"capture {c + 1}: {len(ev)} events over {((ev[-1][0] - ev[0][0]) & 0xFFFFFFFF) / mhz / 1000:.2f} ms" if ev else f"capture {c + 1}: empty (is the mouse moving and on the radio?)")
    report(allev, mhz)
    if a.timeline:
        for ev in allev: timeline(ev, mhz)
    if a.json:
        json.dump({"mhz": mhz, "captures": allev}, open(a.json, "w"))
        print("wrote", a.json)
    return 0


def wired_run(a):
    """Arm and capture over the receiver (the radio hot path), then read the frozen ring over the cable: the mouse keeps its RAM when the cable goes in."""
    if not a.read_only:
        link, target = link_for("receiver")
        status(link, target, 1)
        t_end = time.monotonic() + 3
        while True:
            s = status(link, target)
            if s["state"] == 2 or time.monotonic() > t_end:
                break
            time.sleep(0.05)
        print(f"captured {s['head']} events over the radio (the ring stops itself when full). Plug the mouse's USB cable in now ...", flush=True)
    import ko1_cfg as kc
    t_end = time.monotonic() + 60
    while not kc.find_nodes(kc.PID_WIRED):
        if time.monotonic() > t_end:
            raise SystemExit("mouse_trace: no cable within 60 s")
        time.sleep(0.3)
    time.sleep(1.0)
    wl, wt = link_for("wired")
    s = status(wl, wt)
    head = s["head"] if s["state"] else 1024                 # (stopped: the count is not reported, the events are still there; the checks catch garbage)
    ev = read_ring(wl, wt, head)
    if len(ev) < 16:
        raise SystemExit("mouse_trace: no valid events on the cable side (did the mouse restart when the cable went in?)")
    mhz = a.mhz or 31.91
    print(f"{len(ev)} events over {((ev[-1][0] - ev[0][0]) & 0xFFFFFFFF) / mhz / 1000:.2f} ms (timer taken as {mhz} MHz; give --mhz to change)")
    report([ev], mhz)
    if a.json:
        json.dump({"mhz": mhz, "captures": [ev]}, open(a.json, "w")); print("wrote", a.json)
    return 0


def sampler_run(link, target, a):
    """Arm the sampler, wait for its ring, read it twice page by page (a page damaged over the radio: read again until two reads agree)."""
    cmd(link, target, 1, 2, 0)
    t_end, last = time.monotonic() + 30, -1
    print("sampling: move the mouse the whole time (steady circles, then your normal motion) ...", flush=True)
    if getattr(a, "no_poll", False):                       # (no request while it records: in a --usb-isr-debug build each one runs in the USB interrupt, above the reads)
        time.sleep(10)
    while True:
        s_ = status(link, target)
        if s_["state"] == 2 or time.monotonic() > t_end: break
        if s_["head"] // 64 != last: last = s_["head"] // 64; print(f"  {s_['head'] // 2} records", flush=True)
        time.sleep(0.3)
    if s_["state"] not in (2, 5):
        raise SystemExit(f"the sampler did not run (state {s_['state']}): a trace build from before 2026-11-29?")
    status(link, target, 3)
    n = s_["head"] * 8; npg = (n + PAGE - 1) // PAGE
    page = lambda p: cmd(link, target, 2, p & 0xFF, p >> 8)[8:8 + PAGE]
    raw = [page(p) for p in range(npg)]                    # (once; a record that does not look like one marks its pages, which are read again)
    def bad_recs(blob):
        R = [struct.unpack_from("<8H", blob, 16 * k) for k in range(n // 16)]
        bad = set()
        for k, r in enumerate(R):
            dt = (r[7] - R[k - 1][7]) & 0xFFFF if k else 0
            if (r[0] != 64 and not r[0] & 0x8000) or r[1] > 64 or r[3] < r[2] or (k and not 0 < dt < 200): bad.add(k)
        return R, bad
    for _ in range(4):
        R, bad = bad_recs(b"".join(raw)[:n])
        pages_ = sorted({p for k in bad for p in range((16 * k) // PAGE, (16 * k + 15) // PAGE + 1)})
        if not pages_: break
        print(f"  re-reading {len(pages_)} pages ({len(bad)} records looked damaged)", flush=True)
        for p in pages_: raw[p] = page(p)
    R, bad = bad_recs(b"".join(raw)[:n])
    if bad: print(f"  {len(bad)} records still damaged: left out")
    recs = [list(r) for k, r in enumerate(R) if k not in bad]
    d = {"sampler": recs}
    if a.json: json.dump(d, open(a.json, "w")); print("wrote", a.json)
    return sampler_report(d)


def sampler_report(d):
    import statistics as st_
    R = d["sampler"]; mov = [r for r in R if r[1] >= 8]       # (windows with motion: at least 8 entries queued)
    print(f"sampler: {len(R)} records of 64 reads, {len(mov)} with motion")
    if not mov: return 0
    q4 = lambda v: v / 4
    def s(name, xs):
        xs = sorted(xs); n = len(xs); p = lambda f: xs[min(n - 1, int(f * n))]
        print(f"  {name:44s} min {xs[0]:7.2f}  p10 {p(.1):7.2f}  med {p(.5):7.2f}  p90 {p(.9):7.2f}  max {xs[-1]:7.2f} us")
    s("queue wait, window mean", [q4(r[2]) for r in mov]); s("queue wait, window max", [q4(r[3]) for r in mov])
    s("read -> queue, window mean", [q4(r[4]) for r in mov]); s("read phase in the slot, window mean", [q4(r[5]) for r in mov])
    if all(r[0] & 0x8000 for r in R):                     # (newer records: the read interval's range per window instead of the read count)
        rg = [q4(r[0] & 0x7FFF) for r in mov]
        s("read interval range in a window (max - min)", rg)
        print(f"  windows with a read interval off by more than 5 us: {sum(1 for x in rg if x > 5)} of {len(rg)}; by more than 15 us: {sum(1 for x in rg if x > 15)}")
    w = [q4(r[2]) for r in mov]
    dif = [abs(b - a_) for a_, b in zip(w, w[1:])]
    print(f"  queue wait: change from one window to the next  med {st_.median(dif):.2f}  max {max(dif):.2f} us   (a slow drift: small steps, a wide range)")
    print("  time series (one character per window, queue wait mean, 0 .. 250 us; '.' = no motion):")
    line = "".join(".!" [0] if r[1] < 8 else " 123456789ABCDEFGHIJKLMNOP"[min(25, int(q4(r[2]) / 10))] for r in R)
    for k in range(0, len(line), 100): print("   ", line[k:k + 100])
    return 0


def report(allev, mhz):
    merged, res, per = {}, None, []
    for ev in allev:
        r = analyse(ev, mhz)
        for k, v in r["stages"].items():
            merged.setdefault(k, []).extend(v)
        res = r
        per.append({k: v for k, v in r.items() if k.startswith(("empty reads", "read-to-read"))})
    for k, v in merged.items():
        print(f"  {k:38s} {q(v)}")
    for c, x in enumerate(per):
        if x: print(f"  counts, capture {c + 1}: " + "; ".join(f"{k}: {v}" for k, v in x.items()))
    if res:
        print("  events (last capture):", ", ".join(f"{k} {v}" for k, v in res["counts"].items()), f"; refused motion puts {res['refused motion puts']}")
        for n, c in res.get("diag", {}).items(): print(f"  {n}: {c}")
        if res.get("reads with the sensor's lift flag"):
            print("  reads with the sensor's lift flag set (last capture):", res["reads with the sensor's lift flag"])
        if res.get("onset read (armed edges)"):
            print("  onset read, what each armed edge did (last capture):", res["onset read (armed edges)"])
        if res.get("skipped builds"):
            print("  frame builds a queued motion entry waited past, and what they did instead (last capture):", res["skipped builds"])


if __name__ == "__main__":
    sys.exit(main())
