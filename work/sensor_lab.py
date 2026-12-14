#!/usr/bin/env python3
"""sensor_lab.py -- plan/66: the sensor's timing measured directly. The mouse's 'Z' op (frame-lock builds) hands P to the host and reads /
writes any sensor register; the Teensy's light probe (pin 14, frxe) sees every frame's LED flash, so the mouse can stay still.

    python3 work/sensor_lab.py reg BANK REG [VALUE]             read (or write) one register through the sensor's bank select
    python3 work/sensor_lab.py period [--lo 50 --hi 150]        the frame period now, from the light (no change to the sensor)
    python3 work/sensor_lab.py sweep P1 P2 ... [--json F]       lab on: each P written (bank 7, 0x42), read back, its free frame measured;
                                                                lab off at the end (the lock writes its own P again)
    python3 work/sensor_lab.py stops [--minutes 20] [--json F]  the lock left running, the light captured back to back: a capture without
                                                                flashes (or with a gap > 2 frames) is a stop of the sensor's frames
    python3 work/sensor_lab.py ptiming PA PB [--n 40] [--json F]  when a P write acts: P alternated PA <-> PB, each write made inside a light
                                                                capture; the write's three chip-select pulses found among the reads', the
                                                                flash intervals around it say which frame changed and where the write fell
Frame period: the flashes are dips in the probe's level (lower = more light); each capture's dip times are folded at trial periods (0.01 us
steps) and the period that lines them up best (circular coherence) wins; the captures' results are combined by their median.
"""
import argparse, json, math, os, statistics as st, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]


def z(link, target, sub, bank=0, reg=0, val=0):
    import ko1_cfg as kc
    for _ in range(8):
        r = link.xfer(kc.pkt(target, 13, 1, 0x96, 1, 0x5A, sub, bank, reg, val), rounds=4, poll=30)
        if r[3] == 16 and r[6] == 0x5A:
            b = bytes(r)
            if b[7] == 0xEE: raise SystemExit("this build has no sensor lab ('Z': frame-lock builds)")
            return dict(ok=b[7], lab=b[8], value=b[9])
        time.sleep(0.05)
    raise SystemExit("no answer to 'Z'")


class Light:
    def __init__(self):
        import serial, spilog
        self.s = serial.Serial(spilog.find_port("16c0"), 115200, timeout=0.3); time.sleep(0.4); self.s.read(65536)
        self.s.write(b"\r"); time.sleep(0.3); self.s.read(4096)

    def capture(self, n=8000, edges=False, during=None):
        self.s.reset_input_buffer(); self.s.write(f"frxe {n}\r".encode()); out, t0 = b"", time.time()
        if during: during()                                # (an action inside the capture: it runs ~45 ms from the command)
        while time.time() - t0 < 20:
            out += self.s.read(65536)
            if b"FRXE done" in out: break
        R, E = [], []
        for ln in out.decode("latin1").splitlines():
            p = ln.split()
            if not p or p[0] not in ("R", "E"): continue
            try: v = [int(x) for x in p[1:]]
            except ValueError: continue
            pairs = [(v[i] / 600.0, v[i + 1]) for i in range(0, len(v) - 1, 2)]
            if p[0] == "R": R += [(t, x) for t, x in pairs if 0 <= x <= 4095]
            else: E += pairs
        return (R, E) if edges else R


def led_edges(R):
    """the frames from the amplified LED_P tap (sensor pin 15 -> 10 uF -> S8050 common-emitter, collector -> Teensy pin 14; 2026-12-14): one
    broad positive hump (~40 us) a frame; 3-sample smoothing, a hump is above 60 % of the 97th percentile; its time is the rising edge's
    half-height crossing (interpolated), the sharp side (~5 us)"""
    x = [v for _, v in R]; t = [a for a, _ in R]
    if len(x) < 10: return []
    sm = [sum(x[i - 1:i + 2]) / 3 for i in range(1, len(x) - 1)]; ts = t[1:-1]
    base = st.median(sm); y = [v - base for v in sm]
    top = sorted(y)[int(0.97 * len(y))]; thr = 0.6 * top; half = 0.5 * top
    out, inside = [], False
    for i in range(1, len(y)):
        if y[i] > thr and not inside:
            j = i
            while j > 0 and y[j] > half: j -= 1              # (back to the half-height crossing on the rising side)
            if y[j + 1] != y[j]: out.append(ts[j] + (half - y[j]) / (y[j + 1] - y[j]) * (ts[j + 1] - ts[j]))
            else: out.append(ts[j])
            inside = True
        elif y[i] < 0.3 * thr: inside = False
    return out


def dips(R):
    if os.environ.get("SL_SIG") == "led": return led_edges(R)   # (the LED_P tap instead of the light probe)
    """the flashes' times: each dip below half its depth, timed by its depth-weighted centroid (sub-sample: ~1 us from 5.6 us samples)"""
    v = [x for _, x in R]; med, lo = st.median(v), sorted(v)[len(v) // 100] if v else 0   # (the 1st percentile: an isolated spike deeper
                                                           #  than the flashes (SPI coupling) no longer sets a threshold they miss)
    if med - lo < 10: return []
    down, up = (med + lo) / 2, med - (med - lo) * 0.2
    out, cur = [], []
    for t, x in R:
        if x <= down: cur.append((t, med - x))
        elif x > up and cur:
            w = sum(d for _, d in cur); out.append(sum(t_ * d for t_, d in cur) / w); cur = []
    return out


def fit(ts, lo, hi, step=0.01):
    best = (0.0, None)
    k = int(lo / step)
    while k * step <= hi:
        T = k * step; w = 2 * math.pi / T
        c = sum(math.cos(w * t) for t in ts); s = sum(math.sin(w * t) for t in ts); R = math.hypot(c, s) / len(ts)
        if R > best[0]: best = (R, T)
        k += 1
    return best


def period(light, lo, hi, caps=2):
    res = []
    for _ in range(caps):
        d = dips(light.capture())
        if len(d) < 20: continue
        # coarse then fine
        R, T = fit(d, lo, hi, 0.05)
        if T is None: continue
        R2, T2 = fit(d, T - 0.1, T + 0.1, 0.005)
        res.append((R2, T2, len(d)))
    if not res: return None
    Ts = [T for R, T, n in res if R > 0.5]
    return dict(frame_us=round(st.median(Ts), 3) if Ts else None, fits=[(round(R, 3), round(T, 3), n) for R, T, n in res])


def ptiming(link, target, light, pa, pb, n):
    """-> one row a write: the write's time (the 0x42 transfer's chip select), the flashes before / after it, the intervals"""
    rows, cur = [], pa
    z(link, target, 2, 7, 0x42, pa); time.sleep(0.2)
    for k in range(n):
        nxt = pb if cur == pa else pa
        def act(nxt=nxt):
            time.sleep(0.012 + 0.002 * (k % 5))           # (into the capture; varied so the write falls at every phase)
            z(link, target, 2, 7, 0x42, nxt)
        R, E = light.capture(8000, edges=True, during=act)
        cur = nxt
        ncs = sorted(t for t, g in E if g == 0)
        # the reads: one chip select per read period; the lab's write: the three transfers (0x7F, 0x42, 0x7F) close together between reads
        trip = [ncs[i:i + 3] for i in range(len(ncs) - 2) if ncs[i + 2] - ncs[i] < 120 and ncs[i + 1] - ncs[i] > 3]
        fl = dips(R)
        if not trip or len(fl) < 10:
            rows.append(dict(k=k, to=nxt, ok=False, triples=len(trip), flashes=len(fl))); continue
        tw = trip[-1][1]                                   # (the 0x42 transfer)
        before = [f for f in fl if f < tw][-4:]; after = [f for f in fl if f >= tw][:5]
        iv = [round(b - a, 2) for a, b in zip(before + after, (before + after)[1:])]
        last = before[-1] if before else None
        rows.append(dict(k=k, to=nxt, ok=True, write_after_flash_us=round(tw - last, 2) if last is not None else None, intervals=iv,
                         n_before=len(before)))
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("reg", "period", "sweep", "ptiming", "stops")); ap.add_argument("--n", type=int, default=40); ap.add_argument("--minutes", type=float, default=20); ap.add_argument("args", nargs="*", type=lambda x: int(x, 0))
    ap.add_argument("--lo", type=float, default=50); ap.add_argument("--hi", type=float, default=150); ap.add_argument("--via", default="auto")
    ap.add_argument("--json"); ap.add_argument("--settle", type=float, default=0.3)
    a = ap.parse_args()
    if a.cmd == "stops":
        light, rows, t_end = Light(), [], time.time() + a.minutes * 60
        while time.time() < t_end:
            R = light.capture(); d = dips(R); tc = time.time()
            iv = [b - a_ for a_, b in zip(d, d[1:])]; med = st.median(iv) if iv else None
            gap = max(iv) if iv else None
            stop = len(d) < 20 or (med and gap > 2.5 * med)
            rows.append(dict(t=tc, flashes=len(d), frame=round(med, 2) if med else None, longest_gap=round(gap, 1) if gap else None, stop=bool(stop)))
            if stop: print(time.strftime("%H:%M:%S"), "STOP:", rows[-1], flush=True)
        n = len(rows); ns = sum(r["stop"] for r in rows)
        print(f"{n} captures over {a.minutes} min, {ns} with a stop; frames median {st.median([r['frame'] for r in rows if r['frame']])}")
        if a.json: json.dump(rows, open(a.json, "w"))
        return
    if a.cmd == "period":
        print(period(Light(), a.lo, a.hi, 3)); return
    import mouse_trace as mt
    link, target = mt.link_for(a.via)
    if a.cmd == "reg":
        bank, reg = a.args[0], a.args[1]
        print(z(link, target, 2, bank, reg, a.args[2]) if len(a.args) > 2 else z(link, target, 3, bank, reg)); return
    light, out = Light(), []
    print("lab on:", z(link, target, 1))
    if a.cmd == "ptiming":
        try:
            rows = ptiming(link, target, light, a.args[0], a.args[1], a.n)
            for r in rows: print(r, flush=True)
            if a.json: json.dump(rows, open(a.json, "w"), indent=1)
        finally:
            print("lab off:", z(link, target, 0))
        return
    try:
        for P in a.args:
            w = z(link, target, 2, 7, 0x42, P); time.sleep(a.settle); rb = z(link, target, 3, 7, 0x42)
            exp = 1.25 * P; r = period(light, exp * 0.85, exp * 1.2)
            row = dict(P=P, written=w["ok"], readback=rb["value"], expected_us=exp, **(r or {}))
            if r and r["frame_us"]: row["minus_1p25P_us"] = round(r["frame_us"] - exp, 3)
            print(row, flush=True); out.append(row)
    finally:
        print("lab off:", z(link, target, 0))
    if a.json: json.dump(out, open(a.json, "w"), indent=1)


if __name__ == "__main__":
    main()
