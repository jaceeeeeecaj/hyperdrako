#!/usr/bin/env python3
"""onset_cost.py ELF [--rounds 3 --seconds 8] -- plan/76: what the onset read costs in slow, sparse motion, where every count after 1 ms
without one re-arms it. Arms on / off (on_off over SWD) alternate per pattern and round. Per segment (the servo running a slow pattern):
  * the firmware's counters (deltas, read over SWD with the servo stopped): extra reads (on_xn), reads (rt_n), the lock's writes (fl_writes),
    deferred / skipped writes, glitches (fl_gln), restarts (pm_rs), early SPI starts (es_n), missed tails (rt_miss);
  * the Teensy (during motion): SPI transactions a second (NCS falls), reads (relock.read_starts), the data's age at each read after a MOTION
    fall (te.analyse split) -- the lock's quality;
  * the host: reports a second, the count delivered (the same motion: the same counts), interval p50 / p99.
Appends to out/rig/onset_cost.jsonl; prints a table."""
import argparse, json, os, select, statistics as st, struct, sys, threading, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]
os.environ.setdefault("QC_NODE", "receiver")
PATTERNS = [("crawl", "loop 70 110 4000 0"), ("slow", "loop 30 150 1500 0"), ("micro adjust", "loop 88 92 300 100"), ("stop-go", "loop 50 130 250 600")]
CNT = ("on_xn", "rt_n", "fl_writes", "fl_gdef", "fl_skip", "fl_gln", "pm_rs", "es_n", "rt_miss")


def q(v, f): v = sorted(v); return round(v[min(len(v) - 1, int(f * len(v)))], 1) if v else None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__); ap.add_argument("elf"); ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--seconds", type=float, default=8); ap.add_argument("--label", default="acq_v9on"); a = ap.parse_args(argv)
    import re, serial, termios, quick_cmp as qc, teensy_edges as te, relock, flock_diag as fdg
    from spilog import find_port
    fdg.VARS = CNT + ("on_off",); Y = fdg.syms(a.elf)
    ts = serial.Serial(find_port("16c0"), 115200, timeout=0.3); ts.write(b"\r"); time.sleep(0.2); ts.read(65536)
    sv = serial.Serial(find_port("2341"), 115200, timeout=0.3); at = termios.tcgetattr(sv.fd); at[2] &= ~termios.HUPCL; termios.tcsetattr(sv.fd, termios.TCSANOW, at)
    time.sleep(0.2); sv.read(4096)
    def servo(c): sv.reset_input_buffer(); sv.write(b"x\r"); sv.flush(); time.sleep(0.05); sv.write((c + "\r").encode()); sv.flush()
    def dump(addr, n):
        ts.reset_input_buffer(); ts.write(f"dump {addr:08X} {n}\r".encode()); r = b""; end = time.time() + 10
        while time.time() < end and b"DUMP END" not in r: r += ts.read(4096)
        w = []
        for m in re.finditer(r"^[0-9A-F]{8}:((?: [0-9A-F]{8})+)", r.decode(errors="replace").replace("\r", ""), re.M): w += [int(x, 16) for x in m.group(1).split()]
        return w[:n]
    def counters():
        out = {}
        for k in CNT:
            ad, sz = Y[k]
            if k == "pm_rs": out[k] = sum(dump(ad, 5))
            else: out[k] = dump(ad, 1)[0]
        return out
    def set_off(v):
        ad = Y["on_off"][0]; w = dump(ad & ~3, 1)[0]; sh = 8 * (ad & 3); w = (w & ~(0xFF << sh)) | ((v & 0xFF) << sh)
        ts.write(f"poke {ad & ~3:08X} {w:08X}\r".encode()); time.sleep(0.15); ts.read(65536)
        if (dump(ad & ~3, 1)[0] >> sh) & 0xFF != v: raise SystemExit("on_off did not take")
    def host(seconds, out, fd):
        rows = []; dx = dy = 0; t_end = time.time() + seconds
        while time.time() < t_end:
            if not select.select([fd], [], [], 0.2)[0]: continue
            try: b = os.read(fd, 24 * 512)
            except BlockingIOError: continue
            for k in range(0, len(b), 24):
                sec, us, ty, code, val = struct.unpack("llHHi", b[k:k + 24])
                if ty == 2 and code == 0: dx += val
                elif ty == 2 and code == 1: dy += val
                elif ty == 0 and code == 0 and (dx or dy): rows.append((sec + us / 1e6, dx, dy)); dx = dy = 0
        out["rows"] = rows
    fd = qc.grab_node(); res = []
    try:
        for r in range(a.rounds):
            for name, cmd in PATTERNS:
                for arm in (("on", "off") if r % 2 == 0 else ("off", "on")):
                    servo("off"); time.sleep(0.4); set_off(0 if arm == "on" else 1); c0 = counters()
                    servo(cmd); t_set = time.time() + 1.5
                    while time.time() < t_set: qc.drain(fd); time.sleep(0.05)
                    h = {}; th = threading.Thread(target=host, args=(a.seconds, h, fd)); th.start()
                    caps, t0 = [], time.time()
                    while time.time() - t0 < a.seconds - 0.5: sv.reset_input_buffer(); caps.append(te.capture(ts))
                    th.join(); servo("off"); time.sleep(0.4); qc.drain(fd); c1 = counters()
                    d = {k: (c1[k] - c0[k]) & 0xFFFFFFFF for k in CNT}
                    span = sum((ev[-1][0] - ev[0][0]) for ev in caps if ev) / 1e6
                    ncs = sum(1 for ev in caps for _, g in ev if g == 0)
                    rd = sum(len(relock.read_starts([t for t, g in ev if g == 0])) for ev in caps)
                    ages, _, _ = te.analyse(caps, 250 / 3, split=True)
                    rows = h["rows"]; iv = [(b[0] - a_[0]) * 1e6 for a_, b in zip(rows, rows[1:])]; run = [x for x in iv if x < 2000]
                    dur = (rows[-1][0] - rows[0][0]) if len(rows) > 1 else a.seconds
                    row = dict(label=a.label, pattern=name, arm=arm, round=r, t=time.time(), **{"d_" + k: v for k, v in d.items()},
                               xr_per_s=round(d["on_xn"] / (d["rt_n"] / 4000), 1) if d["rt_n"] else None,
                               xr_per_read=round(d["on_xn"] / d["rt_n"], 4) if d["rt_n"] else None,
                               wr_per_read=round(d["fl_writes"] / d["rt_n"], 4) if d["rt_n"] else None,
                               spi_per_s=round(ncs / span, 1) if span else None, reads_per_s=round(rd / span, 1) if span else None,
                               age_mean=round(st.mean(ages), 1) if ages else None, age_p50=q(ages, .5), age_p90=q(ages, .9), age_p99=q(ages, .99), age_n=len(ages),
                               rep_per_s=round(len(rows) / dur, 1) if dur else None, counts=sum(abs(x[1]) + abs(x[2]) for x in rows),
                               int_p50=q(run, .5), int_p99=q(run, .99))
                    res.append(row); print(json.dumps(row), flush=True)
    finally:
        servo("off"); time.sleep(0.3); qc.drain(fd); os.close(fd)
        try: set_off(0)
        except Exception as ex: print("on_off reset:", ex)
        sv.close(); ts.close()
    open(os.path.join(os.path.dirname(HERE), "out", "rig", "onset_cost.jsonl"), "a").write("".join(json.dumps(x) + "\n" for x in res))
    print()
    for name, _ in PATTERNS:
        for arm in ("on", "off"):
            g = [x for x in res if x["pattern"] == name and x["arm"] == arm]
            if not g: continue
            m = lambda k: round(st.mean([x[k] for x in g if x[k] is not None]), 2) if any(x[k] is not None for x in g) else None
            print(f"{name:13s} {arm:3s} extra reads/s {m('xr_per_s')} ({m('xr_per_read')}/read) | lock writes/read {m('wr_per_read')} | SPI/s {m('spi_per_s')} "
                  f"reads/s {m('reads_per_s')} | age mean/p50/p90/p99 {m('age_mean')}/{m('age_p50')}/{m('age_p90')}/{m('age_p99')} | reports/s {m('rep_per_s')} "
                  f"counts {m('counts')} int p50/p99 {m('int_p50')}/{m('int_p99')} | gdef {m('d_fl_gdef')} skip {m('d_fl_skip')} gln {m('d_fl_gln')} "
                  f"restarts {m('d_pm_rs')} rt_miss {m('d_rt_miss')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
