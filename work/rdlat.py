#!/usr/bin/env python3
"""rdlat.py -- the read interrupt's latency on the mouse (plan/56 irqscope v1; firmware: fw/motion/mouse_motion.c rl_take, KO1_MOUSE_RDLAT=1).

    rdlat.py ELF --seconds 30 [--via wired|receiver|auto] [--synth AMP] [--label NAME] [--json OUT]
    rdlat.py ELF --alternate 8 --seconds 10 [--synth AMP]   (KO1_MOUSE_IDLEWFI builds: idle-WFI on / off alternated, the windows summed per state)
    rdlat.py ELF --spi --alternate 8 --seconds 8 --what es [--synth AMP]   (the SPI end's time since the read event, rl_s; the early SPI start
                                                     on / off alternated, KO1_MOUSE_EARLYSPI builds)
    rdlat.py --from-json A.json [B.json ...]          (summaries again, side by side)

The histogram (rl_h: reads by latency in 1/4 us bins, beyond, the longest, ticks per us) is read twice over the debug peek, by its address
in the build's ELF, and differenced: the window's distribution. Latency = the read timer's count at the interrupt's start (the timer clears
at its compare event): the interrupt's entry plus whatever held it. --via receiver reads it over the radio (the mouse on battery).
"""
import argparse, json, os, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, ROOT, os.path.join(ROOT, "out"), os.path.join(ROOT, "src")]
BINS = 128


def addr_of(elf, name="rl_h"):
    import relink
    for line in subprocess.run([relink.SDK + "nm", elf], capture_output=True, text=True, check=True).stdout.splitlines():
        p = line.split()
        if len(p) == 3 and p[2] == name:
            return int(p[0], 16)
    raise SystemExit(f"{name} not in {elf}: a build without KO1_MOUSE_RDLAT=1")


NW = BINS + 3                                            # (words read: rl_h's; --spi: rl_s's 66)
SCALE = 4.0                                              # (bins per us: rl_h 1/4 us, rl_s 1 us)


def snap(link, target, a):
    import ko1_dbg as kd
    w = kd.peek(link, target, a, NW)
    if any(v is None for v in w): raise SystemExit("rdlat: a peek failed or was refused (the address outside what the peek allows?)")
    return w


def summary(h, tpu):
    n = sum(h[:BINS + 1])
    if not n:
        return {"n": 0}
    def pct(f):
        k, acc = 0, 0
        for i, c in enumerate(h[:BINS + 1]):
            acc += c
            if acc >= f * n:
                return i / SCALE if i < BINS else float("inf")
        return float("inf")
    hi = max(i for i, c in enumerate(h[:BINS + 1]) if c)
    if SCALE == 1.0:                                     # (--spi: the SPI end since the read event; 15.5 us normal, the slot deadline near 22..26)
        return {"n": n, "p50_us": pct(0.5), "p90_us": pct(0.9), "p99_us": pct(0.99), "p999_us": pct(0.999),
                "max_bin_us": hi if hi < BINS else ">= 64", "over_32us": h[BINS], "share_over_2us": sum(h[24:BINS + 1]) / n,
                "share_over_5us": sum(h[30:BINS + 1]) / n}
    return {"n": n, "p50_us": pct(0.5), "p90_us": pct(0.9), "p99_us": pct(0.99), "p999_us": pct(0.999),
            "max_bin_us": hi / 4.0 if hi < BINS else ">= 32", "over_32us": h[BINS], "share_over_2us": sum(h[8:BINS + 1]) / n,
            "share_over_5us": sum(h[20:BINS + 1]) / n}


def show(label, s):
    if not s.get("n"):
        print(f"{label}: no reads in the window"); return
    if SCALE == 1.0:
        print(f"{label}: {s['n']} SPI ends  p50 {s['p50_us']:.0f}  p90 {s['p90_us']:.0f}  p99 {s['p99_us']:.0f}  p99.9 {s['p999_us']:.0f}  max {s['max_bin_us']} us"
              f"  >=24us {100 * s['share_over_2us']:.3f}%  >=30us {100 * s['share_over_5us']:.4f}%  >=64us {s['over_32us']}")
        return
    print(f"{label}: {s['n']} reads  p50 {s['p50_us']:.2f}  p90 {s['p90_us']:.2f}  p99 {s['p99_us']:.2f}  p99.9 {s['p999_us']:.2f}  max {s['max_bin_us']} us"
          f"  >2us {100 * s['share_over_2us']:.3f}%  >5us {100 * s['share_over_5us']:.4f}%  >32us {s['over_32us']}")


def wfi(link, target, v):
    import ko1_cfg as kc
    for _ in range(8):
        r = link.xfer(kc.pkt(target, 13, 1, 0x96, 1, 0x49, v), rounds=4, poll=30)
        if r[3] == 16 and r[6] == 0x49:
            if r[7] == 0xEE: raise SystemExit("this build has no idle-WFI switch (KO1_MOUSE_IDLEWFI=1)")
            return r[7]
        time.sleep(0.05)
    raise SystemExit("no answer to 'I'")


def spin(link, target, v):
    """'K': 1 = the keep-alive spin off (WFI), 0 = stock's spin"""
    import ko1_cfg as kc
    for _ in range(8):
        r = link.xfer(kc.pkt(target, 13, 1, 0x96, 1, 0x4B, v), rounds=4, poll=30)
        if r[3] == 16 and r[6] == 0x4B:
            if r[7] == 0xEE: raise SystemExit("this build has no keep-alive switch")
            return r[7]
        time.sleep(0.05)
    raise SystemExit("no answer to 'K'")


def es(link, target, v):
    """'E': the early SPI start, 1 on / 0 off"""
    import ko1_cfg as kc
    for _ in range(8):
        r = link.xfer(kc.pkt(target, 13, 1, 0x96, 1, 0x45, v), rounds=4, poll=30)
        if r[3] == 16 and r[6] == 0x45:
            if r[7] == 0xEE: raise SystemExit("this build has no early SPI start (KO1_MOUSE_EARLYSPI=1)")
            return r[7]
        time.sleep(0.05)
    raise SystemExit("no answer to 'E'")


def rtail(link, target, v):
    """'R': the read interrupt's tail at a lower level, 1 on / 0 off"""
    import ko1_cfg as kc
    for _ in range(8):
        r = link.xfer(kc.pkt(target, 13, 1, 0x96, 1, 0x52, v), rounds=4, poll=30)
        if r[3] == 16 and r[6] == 0x52:
            if r[7] == 0xEE: raise SystemExit("this build has no read tail switch (KO1_MOUSE_RTAIL=1)")
            return r[7]
        time.sleep(0.05)
    raise SystemExit("no answer to 'R'")


def plgain(link, target, v):
    """'J': the phase lock's 2..8 us zone, 1 halved / 0 a tick a read"""
    import ko1_cfg as kc
    for _ in range(8):
        r = link.xfer(kc.pkt(target, 13, 1, 0x96, 1, 0x4A, v), rounds=4, poll=30)
        if r[3] == 16 and r[6] == 0x4A:
            if r[7] == 0xEE: raise SystemExit("this build has no phase lock switch")
            return r[7]
        time.sleep(0.05)
    raise SystemExit("no answer to 'J'")


def window(link, target, ad, seconds):
    h0 = snap(link, target, ad); time.sleep(seconds); h1 = snap(link, target, ad)
    return [(y - x) & 0xFFFFFFFF for x, y in zip(h0[:BINS + 1], h1[:BINS + 1])], h1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("elf", nargs="?"); ap.add_argument("--seconds", type=float, default=30); ap.add_argument("--via", default="wired")
    ap.add_argument("--synth", type=int, default=0); ap.add_argument("--label", default=""); ap.add_argument("--json")
    ap.add_argument("--from-json", nargs="+"); ap.add_argument("--alternate", type=int, default=0)
    ap.add_argument("--pl", action="store_true", help="the phase lock's error per read (rl_p, us -32..31) instead")
    ap.add_argument("--spi", action="store_true", help="the SPI end's time since the read event (rl_s) instead of the read interrupt's latency")
    ap.add_argument("--what", choices=("wfi", "spin", "es", "rt", "pl"), default="wfi", help="--alternate: idle-WFI on / off, or the keep-alive spin off / on (idle-WFI on)")
    a = ap.parse_args(argv)
    if a.from_json:
        for f in a.from_json:
            d = json.load(open(f)); show(d["label"], d["summary"])
        return
    import mouse_trace as mt, e2e_age as ea
    global BINS, NW, SCALE
    if a.spi or a.pl: BINS, NW, SCALE = 64, 66, 1.0
    link, target = mt.link_for(a.via)
    ad = addr_of(a.elf, "rl_p" if a.pl else "rl_s" if a.spi else "rl_h")
    if a.alternate:
        tot = {1: [0] * (BINS + 1), 0: [0] * (BINS + 1)}
        if a.synth: ea.synth(link, target, a.synth, a.alternate * 2 * (a.seconds + 1) + 10, 0); time.sleep(0.5)
        for k in range(a.alternate * 2):
            st = (k + (k // 2)) % 2                          # (on off off on on off ...: ABBA, so drift does not favour either)
            if a.what == "wfi": wfi(link, target, st)
            elif a.what == "es": es(link, target, st)
            elif a.what == "rt": rtail(link, target, st)
            elif a.what == "pl": plgain(link, target, st)
            else: wfi(link, target, 1); spin(link, target, st)   # (st 1 = no spin)
            time.sleep(0.3)
            d, _ = window(link, target, ad, a.seconds)
            tot[st] = [x + y for x, y in zip(tot[st], d)]
            show(f"  {'on ' if st else 'off'} #{k}", summary(d, 16))
        if a.synth: ea.synth(link, target, 0, 0, 0)
        wfi(link, target, 1)
        if a.what == "spin": spin(link, target, 0)          # (back to the build's default: stock's spin)
        if a.what == "es": es(link, target, 1)
        if a.what == "rt": rtail(link, target, 1)
        if a.what == "pl": plgain(link, target, 0)          # (back to the default: the old law)
        name = {"wfi": "idle-WFI", "spin": "keep-alive spin removed", "es": "early SPI start", "rt": "read tail lowered", "pl": "lock zone halved"}[a.what]
        for st in (0, 1):
            show(f"{a.label} {name} {'yes' if st else 'no'} (sum)", summary(tot[st], 16))
        if a.json: json.dump({"label": a.label, "on": tot[1], "off": tot[0]}, open(a.json, "w"))
        if a.pl:                                         # (the lock's error: reads outside the dead band, by size)
            for st in (0, 1):
                h = tot[st]; n = sum(h[:64]) or 1
                out = {f">{k}us": sum(h[32 + k + 1:64]) + sum(h[:32 - k]) for k in (2, 3, 5, 8)}
                print(f"  lock error, {'halved' if st else 'a tick a read'}: n {n}  " + "  ".join(f"|e|{k} {v} ({100 * v / n:.3f}%)" for k, v in out.items()))
        return
    if a.synth:
        ea.synth(link, target, a.synth, a.seconds + 5, 0); time.sleep(0.5)
    h0 = snap(link, target, ad); t0 = time.time()
    time.sleep(a.seconds)
    h1 = snap(link, target, ad); t1 = time.time()
    if a.synth:
        ea.synth(link, target, 0, 0, 0)
    d = [(y - x) & 0xFFFFFFFF for x, y in zip(h0[:BINS + 1], h1[:BINS + 1])]
    tpu = (h1[BINS + 2] if not a.spi else 16) or 16
    s = summary(d, tpu); s["max_since_boot_us"] = h1[BINS + 1] / tpu; s["window_s"] = t1 - t0
    show(a.label or "rdlat", s); print(f"  longest since boot {s['max_since_boot_us']:.2f} us")
    if a.json:
        json.dump({"label": a.label, "via": a.via, "synth": a.synth, "hist": d, "summary": s}, open(a.json, "w"))


if __name__ == "__main__":
    main()
