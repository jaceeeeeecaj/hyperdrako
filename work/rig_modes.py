#!/usr/bin/env python3
"""rig_modes.py RIG_LOG.txt -- plan/61 s9: the frame lock's steering modes A/B'd on the servo rig, at run time on one boot (no reflash):
each block sets the lock's v3 mode over the receiver ('Q', work/flock.py: bit 0 the learned rate (the feed-forward steps: the 67 <-> 68
dither), bit 1 proportional steps (the far jumps 63 / 71), bit 2 observe only (no writes)) and holds it --block minutes; the blocks in a
random order, --rounds times. Afterwards (or with --count-only) each block's freezes are counted from work/rig_watch.py's text log
(a FREEZE line >= --min-ms; the legs in the block's window, the first --settle s skipped; a block where the rig lost the mouse -- 5+ gappy
legs in a row or > 20 % gappy, 2026-12-12 13:38 -- is INVALID, not counted). Log: out/rig/rig_modes_*.jsonl.

    python3 work/rig_modes.py out/rig/X_rig.txt [--modes 3,2,1,7] [--block 6] [--rounds 1] [--min-ms 400]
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
    ap.add_argument("--seed", type=int); ap.add_argument("--count-only", help="a JSONL from an earlier run: recount it")
    a = ap.parse_args(argv)
    if a.count_only:
        blocks = [json.loads(l) for l in open(a.count_only)]
    else:
        import flock, mouse_trace as mt
        rnd = random.Random(a.seed)
        sched = []
        for _ in range(a.rounds):
            m = [int(x) for x in a.modes.split(",")]; rnd.shuffle(m); sched += m
        out = os.path.join(os.path.dirname(HERE), "out", "rig", f"rig_modes_{time.strftime('%Y%m%d_%H%M%S')}.jsonl")
        print(f"schedule {sched}, {a.block} min a block -> {out}", flush=True)
        blocks = []
        for mode in sched:
            for k in range(5):
                try:
                    link, target = mt.link_for("receiver"); st = flock.q(link, target, 1, 0, mode); break
                except SystemExit as e:
                    print("  set failed:", e, flush=True); time.sleep(3)
            else:
                raise SystemExit("could not set the mode")
            t0 = time.time()
            print(f"{time.strftime('%H:%M:%S')} mode {mode}: {st}", flush=True)
            time.sleep(a.block * 60)
            b = dict(mode=mode, t0=t0 + a.settle, t1=time.time(), state=st); blocks.append(b)
            open(out, "a").write(json.dumps(b) + "\n")
            print(f"{time.strftime('%H:%M:%S')}   block done: legs / freezes {count(a.rig_log, b['t0'], b['t1'], a.min_ms)}", flush=True)
        link, target = mt.link_for("receiver"); print("back to mode 3:", flock.q(link, target, 1, 0, 3), flush=True)
    tot = {}
    for b in blocks:
        l, f = count(a.rig_log, b["t0"], b["t1"], a.min_ms)
        if isinstance(f, str): print(f"  block mode {b['mode']} at {time.strftime('%H:%M:%S', time.localtime(b['t0']))}: {f}; not counted"); continue
        t = tot.setdefault(b["mode"], [0, 0, 0.0]); t[0] += l; t[1] += f; t[2] += (b["t1"] - b["t0"]) / 60
    for m, (l, f, mins) in sorted(tot.items()):
        print(f"mode {m}: {mins:.1f} min, {l} legs, {f} freezes (>= {a.min_ms:g} ms) -> {f / mins if mins else 0:.2f} a minute")
    return 0


if __name__ == "__main__":
    sys.exit(main())
