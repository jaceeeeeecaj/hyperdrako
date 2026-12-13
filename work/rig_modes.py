#!/usr/bin/env python3
"""rig_modes.py RIG_LOG.txt -- plan/61 s9: the frame lock's steering modes A/B'd on the servo rig, at run time on one boot (no reflash):
each block sets the lock's v3 mode over the receiver ('Q', work/flock.py: bit 0 the learned rate (the feed-forward steps: the 67 <-> 68
dither), bit 1 proportional steps (the far jumps 63 / 71), bit 2 observe only (no writes)) and holds it --block minutes; the blocks in a
random order, --rounds times. Afterwards (or with --count-only) each block's freezes are counted from work/rig_watch.py's text log
(a FREEZE line >= --min-ms; the legs in the block's window, the first --settle s skipped; a block where the rig lost the mouse -- 5+ gappy
legs in a row or > 20 % gappy, 2026-12-12 13:38 -- is INVALID, not counted). Log: out/rig/rig_modes_*.jsonl.

    python3 work/rig_modes.py out/rig/X_rig.txt [--modes 3,2,1,7] [--block 6] [--rounds 1] [--min-ms 400]
    --modes 11s-64:65,11k8s-64:65   s<N>: the learned rate seeded at N / 128 step (--reseed S: again every S s), k<N>: clamped within
                        N / 64 step of the nominal (plan/61 s12)
    --modes 11c2:65     c<N>: the frame lock's far step capped at N (1..4; plan/61 s11, 'A' [12] = 2); without it the build's 4
    --modes 3:65,3:30   a block's mode and the lock's target (us after the read, 'Q' [9]; 2026-12-13: where the frame edge sits against
                        the P write, ~60..65 us after the read); without ':' the target is left as it is
"""
import argparse, json, os, random, re, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE)]


def count(rig_log, t0, t1, min_ms):
    """(legs, freezes): a freeze = a run of consecutive legs with a FREEZE line, at least one of them >= min_ms (one stop spans 2..3 legs)"""
    legs = fr = 0; inrun = False; run = longest = gappy = 0; day = time.strftime("%Y-%m-%d ", time.localtime(t0))
    for line in open(rig_log):
        m = re.match(r"^(\d\d:\d\d:\d\d) (FREEZE )?leg \d+: (\d+)", line)
        if not m: continue
        t = time.mktime(time.strptime(day + m.group(1), "%Y-%m-%d %H:%M:%S"))
        if not t0 <= t < t1: continue
        legs += 1
        gappy += bool(m.group(2)); run = run + 1 if m.group(2) else 0; longest = max(longest, run)
        big = bool(m.group(2)) and float(m.group(3)) >= min_ms
        if big and not inrun: fr += 1
        inrun = big
    if legs and (longest >= 5 or gappy > 0.2 * legs): return legs, f"INVALID: the rig lost the mouse ({gappy} of {legs} legs with gaps, {longest} in a row)"
    return legs, fr


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("rig_log"); ap.add_argument("--modes", default="3,2,1,7"); ap.add_argument("--block", type=float, default=6)
    ap.add_argument("--rounds", type=int, default=1); ap.add_argument("--min-ms", type=float, default=400); ap.add_argument("--settle", type=float, default=10)
    ap.add_argument("--guard", default="14,12,0,20", help="a 'g' after a block's mode (3g, 3g:65): the lock's write guard on with lo,hi,every,off "
                    "(us before / after the edge, every write 1 / shortening 0, the write's offset; plan/61 s11); a block without 'g' turns it off")
    ap.add_argument("--reseed", type=float, default=0, help="s<N> blocks: re-apply the seed every this many s (0: once)")
    ap.add_argument("--elf", help="the build's ELF: the learned rate read at each block's end")
    ap.add_argument("--via", default="receiver", help="receiver / auto (the cable when it is in)")
    ap.add_argument("--seed", type=int); ap.add_argument("--count-only", help="a JSONL from an earlier run: recount it")
    a = ap.parse_args(argv)
    if a.count_only:
        blocks = [json.loads(l) for l in open(a.count_only)]
    else:
        import flock, mouse_trace as mt
        rnd = random.Random(a.seed)
        sched = []
        for _ in range(a.rounds):
            m = [x for x in a.modes.split(",")]; rnd.shuffle(m); sched += m
        out = os.path.join(os.path.dirname(HERE), "out", "rig", f"rig_modes_{time.strftime('%Y%m%d_%H%M%S')}.jsonl")
        print(f"schedule {sched}, {a.block} min a block -> {out}", flush=True)
        blocks = []
        for spec in sched:
            mode, _, tg = spec.partition(":"); tg = int(tg) if tg else 0
            mm = re.match(r"^(\d+)(g?)(?:c(\d))?(?:k(\d+))?(?:s(-?\d+))?$", mode)
            mode, gd, cap = int(mm.group(1)), bool(mm.group(2)), int(mm.group(3) or 0)
            clamp, seed = int(mm.group(4) or 0), (int(mm.group(5)) if mm.group(5) else None)
            for k in range(5):
                try:
                    link, target = mt.link_for(a.via); st = flock.q(link, target, 1, tg, mode)
                    try: st["guard"] = flock.guard(link, target, *([int(x) for x in a.guard.split(",")] if gd else [0, 0, 0, 0]))
                    except SystemExit:
                        if gd: raise
                    try: st["far_cap"] = flock.far_cap(link, target, cap)   # (c<N>: the far step's cap; none: back to the build's 4)
                    except SystemExit:
                        if cap: raise
                    try: st["clamp"] = flock.rate_clamp(link, target, clamp)   # (k<N>: the learned rate's clamp, N / 64 step; none: off)
                    except SystemExit:
                        if clamp: raise
                    if seed is not None: flock.q(link, target, 1, tg, mode, rate=seed / 128)   # (s<N>: the learned rate seeded at N / 128)
                    break
                except SystemExit as e:
                    print("  set failed:", e, flush=True); time.sleep(3)
            else:
                raise SystemExit("could not set the mode")
            t0 = time.time()
            print(f"{time.strftime('%H:%M:%S')} mode {spec}: {st}", flush=True)
            t_end = t0 + a.block * 60
            while time.time() < t_end:
                time.sleep(min(a.reseed or 60, max(0.1, t_end - time.time())))
                if seed is not None and a.reseed and time.time() < t_end:
                    try: link, target = mt.link_for(a.via); flock.q(link, target, 1, tg, mode, rate=seed / 128)
                    except SystemExit as e: print("  reseed failed:", e, flush=True)
            try:
                import sensor_sample as ss, ko1_dbg as kd
                if a.elf:
                    S = ss.syms(a.elf); link, target = mt.link_for(a.via); v = kd.peek3(link, target, S["fl_r"] & ~3, 1, wait=3)[0][0]
                    st["rate_end"] = round((v - 2**32 if v >= 2**31 else v) / 65536, 3)
            except Exception as e: st["rate_end"] = f"? {e}"
            try: link, target = mt.link_for(a.via); st["guard_end"] = flock.guard(link, target)
            except SystemExit: pass
            b = dict(mode=spec, t0=t0 + a.settle, t1=time.time(), state=st); blocks.append(b)
            open(out, "a").write(json.dumps(b) + "\n")
            print(f"{time.strftime('%H:%M:%S')}   block {spec} done: legs / freezes {count(a.rig_log, b['t0'], b['t1'], a.min_ms)}"
                  + (f"; rate at the end {st['rate_end']}" if "rate_end" in st else ""), flush=True)
        link, target = mt.link_for(a.via); print("back to mode 3, target 65:", flock.q(link, target, 1, 65, 3), flush=True)
    tot = {}
    for b in blocks:
        l, f = count(a.rig_log, b["t0"], b["t1"], a.min_ms)
        if isinstance(f, str): print(f"  block mode {b['mode']} at {time.strftime('%H:%M:%S', time.localtime(b['t0']))}: {f}; not counted"); continue
        t = tot.setdefault(b["mode"], [0, 0, 0.0]); t[0] += l; t[1] += f; t[2] += (b["t1"] - b["t0"]) / 60
    for m, (l, f, mins) in sorted(tot.items(), key=lambda kv: str(kv[0])):
        print(f"mode {m}: {mins:.1f} min, {l} legs, {f} freezes (>= {a.min_ms:g} ms) -> {f / mins if mins else 0:.2f} a minute")
    return 0


if __name__ == "__main__":
    sys.exit(main())
