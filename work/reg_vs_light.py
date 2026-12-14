#!/usr/bin/env python3
"""reg_vs_light.py -- plan/66: what a sensor register does against the real frames. The mouse reads BANK:REG back to back (the lab's 'Z' 4:
paw_rd, one chip select each, values + GRTC us in zs_buf); the Teensy captures the light (every frame's flash) and the chip-select falls
on one clock. The sample pulses are told from the 4 kHz reads (an exact 250 us grid), mapped to the samples in order (checked against the
GRTC stamps), and each change of the register is placed against the flash before it.

    python3 work/reg_vs_light.py --elf ELF [--bank 1 --reg 0x53] [--runs 6] [--p 67] [--json F]
"""
import argparse, json, os, re, statistics as st, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]
import sensor_lab as sl

NM = "/root/.platformio/packages/toolchain-gccarmnoneeabi-teensy/bin/arm-none-eabi-nm"


def sym(elf, name):
    for ln in subprocess.run([NM, elf], capture_output=True, text=True).stdout.splitlines():
        p = ln.split()
        if len(p) == 3 and p[2] == name: return int(p[0], 16)
    raise SystemExit(f"{name} not in {elf}")


def swd_words(light, a, n):
    s = light.s; s.reset_input_buffer(); s.write(f"dump {a:08X} {n:X}\r".encode()); out, t0 = b"", time.time()
    while time.time() - t0 < 60:
        out += s.read(65536)
        if b"DUMP END" in out: break
    w = {}
    for m in re.finditer(r"^([0-9A-F]{8}): ([0-9A-F ]+?)\s*$", out.decode("latin1").replace("\r", ""), re.M):
        for k, x in enumerate(m.group(2).split()): w[int(m.group(1), 16) + 4 * k] = int(x, 16)
    return [w.get(a + 4 * i) for i in range(n)]


def run_once(link, target, light, zbuf, zn, bank, reg, n):
    def act():
        time.sleep(0.008); sl.z(link, target, 4, bank, reg, n // 4)
    R, E = light.capture(8000, edges=True, during=act)
    run_once.R = R
    cnt = swd_words(light, zn, 1)[0] or 0
    raw = swd_words(light, zbuf, cnt) if cnt else []
    samples = [(w >> 24, w & 0xFFFFFF) for w in raw if w is not None]
    ncs = sorted(t for t, g in E if g == 0); fl = sl.dips(R)
    # the reads' grid: the phase (mod 250 us) most falls share
    best = max(range(0, 2500), key=lambda p10: sum(1 for t in ncs if abs(((t - p10 / 10) % 250.0) - 0) < 1.5 or abs(((t - p10 / 10) % 250.0) - 250) < 1.5))
    g = best / 10
    other = [t for t in ncs if not (abs((t - g) % 250.0) < 1.5 or abs((t - g) % 250.0) > 248.5)]
    return samples, other, fl, ncs


def place(samples, other, fl, ncs=()):
    """-> (matched fraction, [(teensy t, value)], predicted flashes). The samples' GRTC stamps (1 us) are shifted onto the Teensy's clock by
    the offset that puts the most of them within 3 us of a non-read chip-select fall; the flashes inside the sampling window (the SPI
    pulses couple into the probe) are predicted from the clean ones outside it (P is fixed: the frames are regular)"""
    if len(samples) < 10 or not other: return None
    gs = [us for _, us in samples]
    best = (0, None)
    for t in other:                                    # (candidate: the first sample at this fall)
        off = t - gs[0]
        hits = sum(1 for g in gs if any(abs(g + off - x) < 3.0 for x in other[max(0, 0):]))
        if hits > best[0]: best = (hits, off)
        if hits == len(gs): break
    hits, off = best
    if off is None: return None
    tv = []
    for (v, g) in samples:
        near = min(other, key=lambda x: abs(x - (g + off)))
        tv.append((near if abs(near - (g + off)) < 3.0 else g + off, v))
    w0, w1 = tv[0][0] - 100, tv[-1][0] + 100
    # the clean flashes: outside the sampling window and > 8 us from any chip-select fall (an SPI pulse couples into the probe: a false dip)
    import bisect
    def far(f):
        i = bisect.bisect_left(ncs, f)
        return all(abs(f - ncs[j]) > 8.0 for j in (i - 1, i) if 0 <= j < len(ncs))
    clean = [f for f in fl if (f < w0 or f > w1) and far(f)]
    if len(clean) < 30: return None
    # the period by circular coherence (robust to stray dips), then the phase and a least-squares refinement on the dips within 4 us of the grid
    R0, T0 = sl.fit(clean, 60, 120, 0.05)
    R0, T0 = sl.fit(clean, T0 - 0.1, T0 + 0.1, 0.002)
    w = 2 * 3.141592653589793 / T0
    import math
    ph0 = (math.atan2(sum(math.sin(w * f) for f in clean), sum(math.cos(w * f) for f in clean)) / w) % T0
    idx, ff = [], []
    for f in clean:
        k = round((f - ph0) / T0)
        if abs(f - (ph0 + k * T0)) < 4.0: idx.append(k); ff.append(f)
    if len(ff) < 20: return None
    n = len(ff); mi, mf = sum(idx) / n, sum(ff) / n
    T = sum((i - mi) * (f - mf) for i, f in zip(idx, ff)) / sum((i - mi) ** 2 for i in idx); ph = mf - T * mi
    res = [f - (ph + T * i) for i, f in zip(idx, ff)]
    pred = [ph + T * k for k in range(int((w0 - ph) / T) - 1, int((w1 - ph) / T) + 2)]
    return hits / len(gs), tv, pred, T, st.pstdev(res)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--elf", required=True); ap.add_argument("--bank", type=lambda x: int(x, 0), default=1); ap.add_argument("--reg", type=lambda x: int(x, 0), default=0x53)
    ap.add_argument("--runs", type=int, default=6); ap.add_argument("--n", type=int, default=128); ap.add_argument("--p", type=int, default=67)
    ap.add_argument("--json"); a = ap.parse_args()
    import mouse_trace as mt
    link, target = mt.link_for("auto"); light = sl.Light()
    zbuf, zn = sym(a.elf, "zs_buf"), sym(a.elf, "zs_n")
    print("lab on:", sl.z(link, target, 1), "P", a.p, sl.z(link, target, 2, 7, 0x42, a.p))
    out = []
    try:
        for k in range(a.runs):
            samples, other, fl, ncs = run_once(link, target, light, zbuf, zn, a.bank, a.reg, a.n)
            pl = place(samples, other, fl, ncs)
            if not pl:
                print(f"run {k}: {len(samples)} samples, {len(other)} non-read falls, {len(fl)} flashes: not placed")
                if os.environ.get("RVL_DUMP"): json.dump(dict(R=run_once.R, ncs=ncs, samples=samples), open(f"{os.environ['RVL_DUMP']}_{k}.json", "w"))
                continue
            frac, tv, pred, T, fres = pl
            iv = [b[0] - a_[0] for a_, b in zip(tv, tv[1:])]
            ch = []                                        # (change window start, end after the predicted flash before, old, new)
            for (t0, v0), (t1, v1) in zip(tv, tv[1:]):
                if v1 != v0:
                    prev = [f for f in pred if f <= t1]
                    if prev: ch.append((round(t0 - prev[-1], 1), round(t1 - prev[-1], 1), v0, v1))
            nch = len(ch); frames = (tv[-1][0] - tv[0][0]) / T
            print(f"run {k}: {len(tv)} samples, {frac:.0%} on a chip-select fall; spacing {st.median(iv):.1f} us; frame {T:.3f} us (fit residual "
                  f"{fres:.2f} us); {nch} changes over {frames:.1f} frames", flush=True)
            out.append(dict(ncs=ncs, k=k, frac=frac, frame=T, fres=fres, spacing=st.median(iv), changes=ch, series=tv, pred=pred))
    finally:
        print("lab off:", sl.z(link, target, 0))
    if a.json: json.dump(out, open(a.json, "w"))
    allc = [c for r in out for c in r["changes"]]
    if allc:
        import collections
        h = collections.Counter()
        for c in allc:                                     # (each change's window, spread over 2 us bins of its phase after the flash)
            for b in range(int(c[0]) // 2, int(c[1]) // 2 + 1): h[b * 2] += 1.0 / (int(c[1]) // 2 - int(c[0]) // 2 + 1)
        tot = sum(h.values())
        print(f"{len(allc)} changes; where in the frame (us after the flash: share of changes):")
        for b in sorted(h): print(f"  {b:4d}..{b + 2:<4d} {'#' * int(60 * h[b] / tot)} {100 * h[b] / tot:.1f} %")
        steps = [(c[3] - c[2]) & 0xFF for c in allc]
        print("value steps (new - old mod 256):", {s_: steps.count(s_) for s_ in sorted(set(steps))})


if __name__ == "__main__":
    main()
