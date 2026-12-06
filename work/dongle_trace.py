#!/usr/bin/env python3
"""dongle_trace.py -- the dongle's hot-path trace (plan/27; ko1 install dongle --from-source --trace: fw/motion/dongle_motion.c, fw/dongle/dtrace.c), read over USB.

    python3 work/dongle_trace.py [--json FILE] [--captures N]

Each capture: 1024 events of the dongle's radio core (radio ADDRESS / END, each frame received with its header, slot misses and boundaries, the report
submitted to USB, the host's IN complete, SOF). Prints: frames by type, resends (a sequence number again) and gaps (one skipped), slot misses; frame ->
report submitted -> collected by the host; the SOF period. Move the mouse while it captures.
"""
import argparse, json, os, struct, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT, os.path.join(ROOT, "out"), HERE]
NAMES = {1: "address", 2: "end", 3: "frame", 4: "slot end check", 5: "slot", 6: "submit", 7: "IN complete", 8: "SOF", 9: "ACK payload", 10: "arm start", 11: "armed", 12: "ud arm", 13: "cal", 14: "ud collected", 15: "ud SOF", 16: "pll error", 17: "pll step", 18: "host poll", 19: "TRIGGER", 20: "ep state (1 NAKSTS 2 INTKNTXFEMP 4 INTKNEPMIS 8 INEPNAKEFF 10 NAK-sent 20 XFERCOMPL 40 EPENA)", 21: "ep tx fifo free words", 22: "ep tsiz (PKTCNT<<4 | XFERSIZE)", 23: "late: thread PC", 24: "late: thread LR", 25: "CRCOK -> dispatch (1/16 us)", 26: "late: IRQs active"}
TYPES = {2: "motion", 3: "buttons?", 4: "wheel?", 1: "type 1", 5: "long", 6: "type 6", 7: "type 7", 0: "type 0"}


def cmd(link, op, a=0, b=0):
    import ko1_cfg as kc
    for _ in range(8):
        n = link.xfer(kc.pkt(0, 4, 6, 0x7B, op, a, b), rounds=3, poll=5)
        if (op == 2 and n[6] == (0x80 | (a & 0x7F))) or (op != 2 and n[6] == 0x44 and n[7] == op and n[16] == 1):
            return bytes(n)
        time.sleep(0.02)
    raise SystemExit(f"dongle_trace: no valid reply (last {bytes(n[:18]).hex(' ')}): not a source dongle build with --trace?")


def status(link, op=0, a=0):
    n = cmd(link, op, a); return dict(state=n[8], head=n[9] | n[10] << 8 | n[17] << 16 | n[18] << 24, now=struct.unpack_from("<I", n, 11)[0], host=time.monotonic())


def read_ring(link, head):
    raw = b"".join(cmd(link, 2, p & 0xFF, p >> 8)[8:40] for p in range((8 * head + 31) // 32))
    return [(struct.unpack_from("<I", raw, 8 * k)[0], raw[8 * k + 4], raw[8 * k + 5] | raw[8 * k + 6] << 8 | raw[8 * k + 7] << 16) for k in range(head)]


def q(xs):
    xs = sorted(xs)
    if not xs: return "-"
    pick = lambda f: xs[min(len(xs) - 1, int(f * len(xs)))]
    return f"n {len(xs):4d}  min {xs[0]:7.2f}  med {pick(.5):7.2f}  p90 {pick(.9):7.2f}  p99 {pick(.99):7.2f}  max {xs[-1]:7.2f} us"


def analyse(ev, mhz):
    cal = [((b[0] - a[0]) & 0xFFFFFFFF) for a, b in zip(ev, ev[1:]) if a[1] == 13 and b[1] == 13]
    over = sorted(cal)[len(cal) // 2] if cal else 0
    us = lambda d: max(0, (d & 0xFFFFFFFF) - over) / mhz; usr = lambda d: (d & 0xFFFFFFFF) / mhz
    st, out = {}, {}
    fr = [(t, x) for t, i, x in ev if i == 3]
    kinds = {}
    for _, h in fr: kinds[TYPES.get(h & 7, h & 7)] = kinds.get(TYPES.get(h & 7, h & 7), 0) + 1
    out["frames by type"] = kinds
    seqs = [(t, h >> 4, h & 7) for t, h in fr]
    rx6 = sum(1 for t, i, x in ev if i == 2 and x == 6)       # (a frame received: END in state 6; dispatched once each, or a repeat the dispatch dropped)
    out["frames received (END, state 6)"] = rx6; out["dispatched"] = len(fr); out["repeats (received, not dispatched)"] = max(0, rx6 - len(fr))
    sl = [t for t, i, _ in ev if i == 5]
    empty = 0
    for a, b in zip(sl, sl[1:]):
        if not any(a <= t < b for t, _ in fr): empty += 1
    out["slots"] = len(sl); out["slots without a frame"] = empty
    subs = [t for t, i, _ in ev if i == 6]; incs = [t for t, i, _ in ev if i == 7]; sofs = [t for t, i, _ in ev if i == 8]
    import bisect
    for t, h in fr:
        if h & 7 != 2: continue
        j = bisect.bisect_right(subs, t)
        if j < len(subs) and subs[j] - t < 2000 * mhz: st.setdefault("motion frame -> report submitted", []).append(us(subs[j] - t))
    for t in subs:
        j = bisect.bisect_right(incs, t)
        if j < len(incs) and incs[j] - t < 4000 * mhz: st.setdefault("report submitted -> host collected (IN complete)", []).append(us(incs[j] - t))
    arms = [t for t, i, _ in ev if i == 11]                # (the IN endpoint armed: dwc2's TX start returned; trace builds from 2026-11-28)
    ph = lambda t: (lambda j: usr(t - sofs[j]) if j >= 0 else None)(bisect.bisect_right(sofs, t) - 1)
    for t, h in fr:
        if h & 7 != 2: continue
        j = bisect.bisect_right(arms, t)
        if j < len(arms) and arms[j] - t < 2000 * mhz: st.setdefault("motion frame -> IN endpoint armed", []).append(us(arms[j] - t))
    for t in subs:
        j = bisect.bisect_right(arms, t)
        if j < len(arms) and arms[j] - t < 2000 * mhz: st.setdefault("report submitted -> armed", []).append(us(arms[j] - t))
        p = ph(t)
        if p is not None and p < 200: st.setdefault("report submitted, phase in the microframe (us after SOF)", []).append(p)
    for t in arms:
        j = bisect.bisect_right(incs, t)
        if j < len(incs) and incs[j] - t < 2000 * mhz: st.setdefault("armed -> IN complete", []).append(us(incs[j] - t))
        p = ph(t)
        if p is not None and p < 200: st.setdefault("armed, phase in the microframe (us after SOF)", []).append(p)
    for t in incs:
        p = ph(t)
        if p is not None and p < 200: st.setdefault("IN complete, phase in the microframe (us after SOF)", []).append(p)
    # plan/30 usbdirect: the dongle arms the endpoint itself (12) at a place after its SOF interrupt (15); 14 = the last transfer seen sent, recorded at the next arm (since 44d8c37: not the poll itself)
    usofs = [t for t, i, _ in ev if i == 15]; uarm = [t for t, i, _ in ev if i == 12]; ucol = [t for t, i, _ in ev if i == 14]
    uph = lambda t: (lambda j: usr(t - usofs[j]) if j >= 0 else None)(bisect.bisect_right(usofs, t) - 1)
    for name, xs in (("usbdirect: armed, us after its SOF interrupt", uarm), ("usbdirect: completion seen (at the next arm), us after its SOF interrupt", ucol)):
        for t in xs:
            p = uph(t)
            if p is not None and p < 200: st.setdefault(name, []).append(p)
    for t in uarm:
        j = bisect.bisect_right(ucol, t)
        if j < len(ucol) and ucol[j] - t < 2000 * mhz: st.setdefault("usbdirect: armed -> completion seen (at the next arm: ~125, not the poll)", []).append(us(ucol[j] - t))
    for t, h in fr:
        if h & 7 != 2: continue
        j = bisect.bisect_right(uarm, t)
        if j < len(uarm) and uarm[j] - t < 2000 * mhz: st.setdefault("usbdirect: motion frame -> armed", []).append(us(uarm[j] - t))
        j = bisect.bisect_right(ucol, t)
        if j < len(ucol) and ucol[j] - t < 4000 * mhz: st.setdefault("usbdirect: motion frame -> completion seen (the poll is ~1 microframe earlier)", []).append(us(ucol[j] - t))
        p = uph(t)
        if p is not None and p < 200: st.setdefault("usbdirect: motion frame received, us after the SOF interrupt", []).append(p)
    pp = [a for _, i, a in ev if i == 18]                     # (the poll probe: us after our SOF capture, `ko1 cfg usbdirect --probe on`)
    if pp: st["usbdirect: the host's poll (the report taken), us after our SOF capture"] = pp
    pe = [(a - 256 if a > 127 else a) / 4 for _, i, a in ev if i == 16]   # (plan/31: each frame's phase error, quarter us, saturated at +-31.75)
    if pe: st["pll: frame phase error, us (CRCOK against the SOF grid, minus the target)"] = pe
    ps = [a - 256 if a > 127 else a for _, i, a in ev if i == 17]
    if ps: st["pll: steps sent, us"] = ps
    st["SOF period"] = [usr(b - a) for a, b in zip(sofs, sofs[1:])]
    sl = [t for t, i, _ in ev if i == 5]; st["slot period"] = [usr(b - a) for a, b in zip(sl, sl[1:])]
    if cal: st["trace point cost (subtracted)"] = [c / mhz for c in cal]
    st["between received frames"] = [usr(b[0] - a[0]) for a, b in zip(fr, fr[1:])]
    hv = {}
    for _, h in fr: hv[f"{h:02x}"] = hv.get(f"{h:02x}", 0) + 1
    out["frame header values (raw byte: count)"] = dict(sorted(hv.items(), key=lambda kv: -kv[1])[:8])
    ends = {}
    for t, i, x in ev:
        if i == 2: ends[x] = ends.get(x, 0) + 1
    out["END by link state (6 = a frame received, 4 = our ACK sent)"] = ends
    seq = []                                               # (the event sequence of the first few slots, to read the structure)
    for t, i, x in ev[8:60]:
        seq.append(f"{NAMES.get(i, i)}{'' if i in (5, 4, 7, 8) else '(' + format(x, '02x') + ')'}@{usr(t - ev[8][0]):.0f}")
    out["first events (us from the first)"] = " ".join(seq)
    out["counts"] = {NAMES.get(i, str(i)): sum(1 for e in ev if e[1] == i) for i in sorted({e[1] for e in ev})}
    return st, out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="dongle_trace.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--captures", type=int, default=3); ap.add_argument("--json"); ap.add_argument("--from-json"); ap.add_argument("--mhz", type=float)
    ap.add_argument("--trigger", action="store_true", help="each capture: the ring wraps until a slip (a frame off the loop's target by > 3 us, an interval "
                    "off the slot grid, or a report the host did not poll), then holds ~10 ms before and after it (--wait s per capture, default 60)")
    ap.add_argument("--wait", type=float, default=60.0)
    ap.add_argument("--reasons", help="with --trigger: only these reasons stop the ring, e.g. 5 (link stalls) or 3,4 (default: any)")
    a = ap.parse_args(argv)
    if a.from_json:
        d = json.load(open(a.from_json)); caps, mhz = [[tuple(e) for e in c] for c in d["captures"]], a.mhz or d["mhz"]
    else:
        import ko1_cfg as kc
        dev, _ = kc.open_device("receiver"); link = kc.Link(dev, 0.01)
        s0 = status(link, 1); time.sleep(2.0); s1 = status(link, 3)
        mhz = a.mhz or ((s1["now"] - s0["now"]) & 0xFFFFFFFF) / (s1["host"] - s0["host"]) / 1e6
        if not a.mhz and not 30 < mhz < 34: mhz = 32.0
        print(f"timer {mhz:.3f} MHz")
        caps = []
        for c in range(a.captures):
            status(link, 4 if a.trigger else 1, sum(1 << int(x) for x in a.reasons.split(",")) if a.trigger and a.reasons else 0); t_end = time.monotonic() + (a.wait if a.trigger else 3)
            while True:
                s = status(link)
                if s["state"] == 2 or time.monotonic() > t_end: break
                time.sleep(0.05 if a.trigger else 0.02)
            if a.trigger:
                if s["state"] != 2:
                    status(link, 3); print(f"capture {c + 1}: no slip in {a.wait:.0f} s"); continue
                ring = read_ring(link, 1024); h = s["head"]
                ev = ring[h % 1024:] + ring[:h % 1024] if h > 1024 else ring[:h]    # (the wrapped ring in time order: the last 1024 events)
                tg = [e for e in ev if e[1] == 19]
                print(f"capture {c + 1}: triggered ({NAMES.get(19)} reason {tg[0][2] if tg else '?'}: 1 frame off target, 2 interval off grid, 3 report not polled, 4 dispatch late, 5 link stall > 1 ms)")
            else:
                ev = read_ring(link, s["head"] if s["state"] else 1024)
            caps.append(ev)
            print(f"capture {c + 1}: {len(ev)} events over {((ev[-1][0] - ev[0][0]) & 0xFFFFFFFF) / mhz / 1000:.2f} ms" if ev else f"capture {c + 1}: empty")
    allst, outs = {}, []
    for ev in caps:
        st, out = analyse(ev, mhz); outs.append(out)
        for k, v in st.items(): allst.setdefault(k, []).extend(v)
    for k, v in allst.items(): print(f"  {k:48s} {q(v)}")
    for o in outs:
        print("  " + "; ".join(f"{k}: {v}" for k, v in o.items() if k != "counts")); print("    events:", o["counts"])
    for c, ev in enumerate(caps):                          # (a triggered capture: what happened around the trigger, 1.5 ms before to 0.5 ms after)
        tg = [k for k, e in enumerate(ev) if e[1] == 19]
        if not tg: continue
        t0 = ev[tg[0]][0]
        win = [e for e in ev if -1500 <= (((e[0] - t0) & 0xFFFFFFFF) - (1 << 32 if (e[0] - t0) & 0x80000000 else 0)) / mhz <= 500]
        print(f"  capture {c + 1} around the trigger (us from it):")
        print("    " + " ".join(f"{NAMES.get(i, i)}({x:02x})@{(((t - t0) & 0xFFFFFFFF) - (1 << 32 if (t - t0) & 0x80000000 else 0)) / mhz:.1f}" for t, i, x in win))
    if a.json: json.dump({"mhz": mhz, "captures": caps}, open(a.json, "w")); print("wrote", a.json)
    return 0


if __name__ == "__main__":
    sys.exit(main())
