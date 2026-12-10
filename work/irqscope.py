#!/usr/bin/env python3
"""irqscope.py -- every interrupt on the mouse's radio core on one timeline (plan/56 irqscope v2; firmware fw/mouse/irqscope.c, trace builds).

    irqscope.py [--via wired|receiver] [--trigger late-spi|none] [--wait 30] [--synth AMP] [--json OUT] [--perfetto OUT.json]
    irqscope.py --from-json FILE

Arms the trace with irqscope on (every external interrupt's entry and exit recorded with the trace's 32 MHz timer, which runs through sleep)
and, by default, the SPI-end-late trigger (arm mode 6: a read whose SPI end comes over 24 us after it stops the ring half a ring later). Then:
  * the window around the late read: every event in time order, interrupts indented by their nesting;
  * per interrupt over the whole capture: count, total time, longest run (its own time, nested handlers subtracted), and the longest gap
    between a timer interrupt's (read, slot) entries;
  * --perfetto: Chrome / Perfetto trace JSON (ui.perfetto.dev: one lane per interrupt, the read path's points as instants).
The recording costs ~1.4 us per interrupt (two trace points): timings are this build's, with the instrument in it.
"""
import argparse, json, os, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, ROOT, os.path.join(ROOT, "out")]
IRQ_NAMES = {40: "slot timer (TIMER020)", 44: "radio", 37: "EGU020", 96: "irq96", 105: "GPIOTE130", 109: "GRTC (kernel clock)", 134: "USBHS",
             308: "buttons (308)", 386: "irq386", 418: "read timer", 420: "irq420", 421: "SPI end", 434: "irq434", 454: "irq454"}
IN, OUT = 27, 28


def irq_name(x):
    return IRQ_NAMES.get(x - 16, f"irq{x - 16}")


def analyse(ev, mhz, late_us=24.0):
    import mouse_trace as mt
    t0 = ev[0][0]
    us = lambda t: ((t - t0) & 0xFFFFFFFF) / mhz
    # per interrupt: own time (nested ones subtracted)
    stack, stats = [], {}
    for t, i, a in ev:
        if i == IN:
            stack.append([a, us(t), 0.0])
        elif i == OUT and stack and stack[-1][0] == a:
            x, ts, child = stack.pop(); d = us(t) - ts
            s = stats.setdefault(x, {"n": 0, "total": 0.0, "max": 0.0, "max_at": 0.0})
            own = d - child; s["n"] += 1; s["total"] += own
            if own > s["max"]: s["max"], s["max_at"] = own, ts
            if stack: stack[-1][2] += d
    span = us(ev[-1][0])
    # the late reads
    late, last_read = [], None
    for t, i, a in ev:
        if i == 1: last_read = t
        elif i == 3 and last_read is not None:
            d = ((t - last_read) & 0xFFFFFFFF) / mhz
            if d > late_us: late.append((us(last_read), d))
            last_read = None
    return dict(span_us=span, stats=stats, late=late, us=us)


def show(ev, mhz, a):
    import mouse_trace as mt
    r = analyse(ev, mhz)
    print(f"capture: {len(ev)} events over {r['span_us']:.0f} us")
    print(f"\nper interrupt (own time; the instrument's ~1.4 us per entry included):")
    for x, s in sorted(r["stats"].items(), key=lambda kv: -kv[1]["total"]):
        print(f"  {irq_name(x):24s} n {s['n']:5d}  total {s['total']:8.1f} us ({100 * s['total'] / r['span_us']:5.1f} %)  longest {s['max']:6.1f} us at t={s['max_at']:.0f}")
    if not r["late"]:
        print("\nno read with its SPI end over 24 us after it in this capture"); return r
    for t_read, d in r["late"][:3]:
        print(f"\nlate read at t={t_read:.1f} us: SPI end {d:.1f} us after it. The window (-20 .. +{d + 20:.0f} us):")
        depth = 0
        for t, i, x in ev:
            tu = r["us"](t) - t_read
            if tu < -20 or tu > d + 20:
                if i == IN: depth += 1
                elif i == OUT: depth = max(0, depth - 1)
                continue
            if i == IN:
                print(f"  {tu:8.2f}  {'  ' * depth}> {irq_name(x)}"); depth += 1
            elif i == OUT:
                depth = max(0, depth - 1); print(f"  {tu:8.2f}  {'  ' * depth}< {irq_name(x)}")
            elif i not in (13,):
                print(f"  {tu:8.2f}  {'  ' * depth}. {mt.NAMES.get(i, i)} {x:#x}")
    return r


def perfetto(ev, mhz, path):
    import mouse_trace as mt
    t0 = ev[0][0]; out = []
    us = lambda t: ((t - t0) & 0xFFFFFFFF) / mhz
    for t, i, a in ev:
        if i in (IN, OUT):
            out.append({"name": irq_name(a), "ph": "B" if i == IN else "E", "ts": us(t), "pid": 1, "tid": a})
        elif i != 13:
            out.append({"name": mt.NAMES.get(i, str(i)), "ph": "i", "s": "t", "ts": us(t), "pid": 1, "tid": 0, "args": {"arg": a}})
    meta = [{"name": "thread_name", "ph": "M", "pid": 1, "tid": a, "args": {"name": irq_name(a)}} for a in sorted({a for t, i, a in ev if i in (IN, OUT)})]
    meta.append({"name": "thread_name", "ph": "M", "pid": 1, "tid": 0, "args": {"name": "trace points"}})
    json.dump({"traceEvents": meta + out, "displayTimeUnit": "ns"}, open(path, "w"))
    print(f"perfetto trace -> {path} (ui.perfetto.dev)")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--via", default="wired"); ap.add_argument("--trigger", choices=("late-spi", "none"), default="late-spi")
    ap.add_argument("--wait", type=float, default=30); ap.add_argument("--synth", type=int, default=0)
    ap.add_argument("--json"); ap.add_argument("--perfetto"); ap.add_argument("--from-json")
    a = ap.parse_args(argv)
    if a.from_json:
        d = json.load(open(a.from_json)); ev = [tuple(e) for e in d["events"]]
        show(ev, d["mhz"], a)
        if a.perfetto: perfetto(ev, d["mhz"], a.perfetto)
        return
    import mouse_trace as mt, e2e_age as ea
    link, target = mt.link_for(a.via)
    s0 = mt.status(link, target, 0); time.sleep(1.0); s1 = mt.status(link, target, 0)
    mhz = ((s1["now"] - s0["now"]) & 0xFFFFFFFF) / (s1["host"] - s0["host"]) / 1e6
    mhz = mhz if 30 < mhz < 34 else 32.0
    if a.synth: ea.synth(link, target, a.synth, a.wait + 10, 0)
    mode = 6 if a.trigger == "late-spi" else 0
    mt.cmd(link, target, 1, mode, 0x10)                    # (arm: [9] the mode, [10] bit 4 irqscope on)
    t_end, st = time.time() + a.wait, None
    try:
        while time.time() < t_end:
            st = mt.status(link, target, 0)
            if st["state"] in (2,):                         # (full: the trigger fired and half a ring followed, or a one-shot ring filled)
                break
            time.sleep(0.3)
        else:
            print(f"no trigger within {a.wait:.0f} s: the ring as it is (the last {1024} events)")
        mt.status(link, target, 3)                          # (stop: VTOR back)
    finally:
        if a.synth: ea.synth(link, target, 0, 0, 0)
    ring = ea.ring_full(link, target, mt.cmd, 1024)
    ev = ea.wrapped_order(ring) if mode else ring[:st["head"] if st else 1024]
    show(ev, mhz, a)
    if a.json: json.dump({"mhz": mhz, "events": ev}, open(a.json, "w"))
    if a.perfetto: perfetto(ev, mhz, a.perfetto)


if __name__ == "__main__":
    main()
