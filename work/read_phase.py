#!/usr/bin/env python3
"""read_phase.py -- where the mouse's sensor reads and radio slots sit on the host's microframe clock, boot by boot (plan/37).

    sudo python3 work/read_phase.py [--boots 6] [--captures 3] [--json FILE]       (the mouse on its cable, `ko1_dbg.py --via wired link wireless` set)
    python3 work/read_phase.py --from-json FILE

Each boot: a software reset through the USB interrupt's debug channel (work/ko1_usbdbg.py reset; the link-mode request is in RAM that a software
reset keeps), the mouse back on its cable, synthetic motion on (the octagon: reads at the polling rate), trace captures over the cable. Every read
(TR_READ) and radio slot (TR_SLOT) is put on the host's microframes through the mouse's SOF grid (TR_USOF, fw/mouse/usbdbg.c; work/e2e_age.py
fit_grid). Printed per boot: the read's place in the host's report period (us after a microframe the poll falls in, modulo the read period) and the
slot's place in the microframe, median and spread; across boots, how far those move. The receiver is not involved.

Needs a mouse source build with --trace --usb-isr-debug (from 2026-12-01).
"""
import argparse, json, os, statistics, struct, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, ROOT, os.path.join(ROOT, "out")]
import e2e_age as ea  # noqa: E402
M_READ, M_SLOT, M_USOF = 1, 9, 22


def phases(ev, mhz):
    g = ea.fit_grid([(a, t) for t, i, a in ev if i == M_USOF], mhz)
    if not g: return None
    reads = [ea.to_uf(g, t) for t, i, a in ev if i == M_READ]
    slots = [ea.to_uf(g, t) for t, i, a in ev if i == M_SLOT and a == 8]         # (the slot timer's boundary, CC3: arg 8; the other compares carry 1, 2, 4)
    per = statistics.median([b - a for a, b in zip(reads, reads[1:])]) if len(reads) > 2 else 2.0
    per = max(1, round(per))                               # (the read period in microframes: 1 at 8 kHz, 2 at 4 kHz, ...)
    return dict(read=[(r % per) * ea.UF for r in reads], slot=[(s % 1) * ea.UF for s in slots], period_uf=per, jit=g["jit"], ppm=(g["k"] / (mhz * ea.UF) - 1) * 1e6)


def circ_med(xs, mod):
    """median of a phase (us) on a circle of `mod` us, unwrapped around its densest point"""
    if not xs: return None
    ref = max(xs, key=lambda x: sum(1 for y in xs if abs(((y - x + mod / 2) % mod) - mod / 2) < 10))
    un = [ref + (((x - ref + mod / 2) % mod) - mod / 2) for x in xs]
    un.sort(); m = statistics.median(un)
    return m % mod, (un[int(.95 * (len(un) - 1))] - un[int(.05 * (len(un) - 1))]) if len(un) > 1 else 0.0     # (the spread: 5 % .. 95 %)


def report(boots):
    rows = []
    for k, caps in enumerate(boots):
        allr, alls, per, ppm = [], [], None, []
        for c in caps:
            if not c: continue
            allr += c["read"]; alls += c["slot"]; per = c["period_uf"]; ppm.append(c["ppm"])
        if not allr: print(f"boot {k}: no data"); continue
        rm = circ_med(allr, per * ea.UF); sm = circ_med(alls, ea.UF)
        rows.append((rm, sm))
        print(f"boot {k}: reads {len(allr)} at {rm[0]:6.1f} us into the {per * ea.UF:.0f} us period (5..95 % {rm[1]:5.1f}); "
              f"slots {len(alls)} at {sm[0] if sm else float('nan'):6.1f} us into the microframe (5..95 % {sm[1] if sm else 0:5.1f}); mouse clock {statistics.mean(ppm):+.1f} ppm")
    if len(rows) > 1:
        r = circ_med([x[0][0] for x in rows], per * ea.UF); s = circ_med([x[1][0] for x in rows if x[1]], ea.UF)
        rr = [x[0][0] for x in rows]; ss = [x[1][0] for x in rows if x[1]]
        print(f"across {len(rows)} boots: the read's place {min(rr):.1f}..{max(rr):.1f} us, the slot boundary's {min(ss) if ss else 0:.1f}..{max(ss) if ss else 0:.1f} us")


def reset_and_wait(t=20.0):
    import subprocess, ko1_cfg as kc
    subprocess.run([sys.executable, os.path.join(HERE, "ko1_usbdbg.py"), "reset"], capture_output=True, text=True, timeout=20)
    time.sleep(1.0); end = time.time() + t
    while time.time() < end:
        try:
            if kc.find_nodes(kc.PID_WIRED): time.sleep(1.5); return True
        except Exception: pass  # noqa: BLE001
        time.sleep(0.3)
    return False


def capture(link, target, mhz):
    import mouse_trace as mt
    mt.cmd(link, target, 1, 0, 0)
    for _ in range(150):
        s = mt.status(link, target)
        if s["state"] == 2: break
        time.sleep(0.02)
    mt.status(link, target, 3)
    return phases(ea.ring_full(link, target, mt.cmd, s["head"]), mhz)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="read_phase.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--boots", type=int, default=6); ap.add_argument("--captures", type=int, default=3); ap.add_argument("--settle", type=float, default=4.0)
    ap.add_argument("--no-reset", action="store_true", help="measure the running boot only"); ap.add_argument("--json"); ap.add_argument("--from-json")
    a = ap.parse_args(argv)
    if a.from_json:
        return report(json.load(open(a.from_json))["boots"])
    import mouse_trace as mt
    boots = []
    for k in range(1 if a.no_reset else a.boots):
        if not a.no_reset and not reset_and_wait():
            print(f"boot {k}: the mouse did not come back on its cable"); break
        link, target = mt.link_for("wired")
        s0 = mt.status(link, target, 1); time.sleep(1.5); s1 = mt.status(link, target, 3)
        mhz = ((s1["now"] - s0["now"]) & 0xFFFFFFFF) / (s1["host"] - s0["host"]) / 1e6; mhz = mhz if 30 < mhz < 34 else 32.0
        ea.synth(link, target, 1, 60, 0)
        time.sleep(a.settle)                               # (the link up and the phase lock in)
        caps = [capture(link, target, mhz) for _ in range(a.captures)]
        ea.synth(link, target, 0, 0, 0)
        boots.append(caps); report([caps])
    if a.json:
        json.dump(dict(boots=boots), open(a.json, "w")); print("wrote", a.json)
    report(boots)


if __name__ == "__main__":
    sys.exit(main())
