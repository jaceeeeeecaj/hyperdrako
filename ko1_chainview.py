#!/usr/bin/env python3
"""ko1_chainview.py -- `ko1 chain`: the dongle's report chain, radio frame to USB host (plan/19 §12; needs a dongle built with `chainstat`).

    ko1 chain start                                  # turn the dongle's cycle counter on and zero the statistics (nothing is counted before)
    ko1 chain live [--interval 1] [--seconds N] [--log X.jsonl]
    ko1 chain once [--json]                          # every statistic since `start`
    ko1 chain stop                                   # the hooks back to their magic check only

What each line is (out/rx_chainstat_patch.py), all in microseconds:
    rx_gap      frame to frame, as the dongle received them
    rx_to_sub   the newest frame's age when its report was handed to USB (dongle processing + queue wait)
    sub_to_arm  report handed to USB -> the endpoint armed (the hop to the USB driver's thread)
    arm_to_col  endpoint armed -> the host took the report (waiting for the host's poll)
    col_phase   where in the 125 us microframe the host took it (after the last SOF)
    col_gap     the host's collection interval
    rx_to_col   frame received -> the host took its report (the dongle's whole share of the latency)
    sof_gap     the microframe as the dongle's clock measures it (calibrates the clock: should be 125 us)
Percentiles come from 8 buckets per line, so they are bucket edges ("p99 < 64" = the 99th percentile is under 64 us). Mean, min and max are
exact; min and max are since `start`, the rest per window. Reading the dongle costs the chain nothing (USB, the protocol thread).
"""
import argparse
import json
import struct
import sys
import time

MAGIC, CMD, MARK = 0x314E4843, 0x76, 0x54
O_CLK, O_SOFS, O_ST, ST, NST = 5, 8, 56, 32, 8
BLOCK_LEN = O_ST + NST * ST
PAGES = (BLOCK_LEN + 31) // 32
STATS = ("rx_gap", "rx_to_sub", "sub_to_arm", "arm_to_col", "col_phase", "col_gap", "rx_to_col", "sof_gap")
SHIFTS = (10, 7, 7, 9, 8, 10, 10, 9)                # bucket widths in timer ticks (16 per us nominal): 64, 8, 8, 32, 16, 64, 64, 32 us


def decode(raw):
    u32 = lambda o: struct.unpack_from("<I", raw, o)[0]
    clk = raw[O_CLK]
    d = {"on": u32(0) == MAGIC, "clock": clk, "sofs": u32(O_SOFS), "stats": []}
    for k in range(NST):
        o = O_ST + ST * k
        d["stats"].append({"name": STATS[k], "n": u32(o), "min": u32(o + 4), "max": u32(o + 8), "sum": u32(o + 12),
                           "hist": list(struct.unpack_from("<8H", raw, o + 16)), "shift": SHIFTS[k]})
    return d


def _d(b, a, bits):
    return (b - a) & ((1 << bits) - 1)


def delta(a, b, dt):
    out = {"dt": dt, "clock": b["clock"], "sofs": _d(b["sofs"], a["sofs"], 32), "stats": []}
    for x, y in zip(a["stats"], b["stats"]):
        out["stats"].append({"name": y["name"], "n": _d(y["n"], x["n"], 32), "sum": _d(y["sum"], x["sum"], 32), "min": y["min"], "max": y["max"],
                             "hist": [_d(q, p, 16) for p, q in zip(x["hist"], y["hist"])], "shift": y["shift"]})
    return out


def measured_tpu(dl):
    """Timer ticks per us as the SOF interval measures it (125 us at high speed), or None (too few SOFs, or a timer that does not count)."""
    s = dl["stats"][7]
    nominal = dl["clock"] or 16
    if s["n"] > 20 and s["sum"]:
        mean = s["sum"] / s["n"]
        if 0.5 * 125 * nominal < mean < 1.5 * 125 * nominal:
            return mean / 125
    return None


def cycles_per_us(dl):
    """Ticks per us: measured if possible, else the nominal rate."""
    return measured_tpu(dl) or float(dl["clock"] or 16)


def pct(hist, shift, cpu, q):
    """The bucket edge (us) under which the q-th quantile lies; None if no samples; '>' + edge if in the open last bucket."""
    n = sum(hist)
    if not n:
        return None
    acc = 0
    for k, h in enumerate(hist):
        acc += h
        if acc >= q * n:
            edge = ((k + 1) << shift) / cpu
            return f"<{edge:.0f}" if k < 7 else f">{(7 << shift) / cpu:.0f}"
    return None


def table_lines(dl):
    cpu = cycles_per_us(dl)
    measured = measured_tpu(dl) is not None
    L = [f"window {dl['dt']:.1f} s: {dl['sofs'] / dl['dt']:.0f} SOFs/s; timer {cpu:.3f} ticks/us "
         f"({'measured from the SOF interval' if measured else 'NOMINAL: no usable SOF interval; if the times below are all 0, the timer is not counting'})",
         f"{'stage':>11s} {'per s':>7s} {'mean':>7s} {'min':>6s} {'max':>7s} {'p50':>6s} {'p90':>6s} {'p99':>6s}   histogram (8 buckets)"]
    for s in dl["stats"]:
        n = s["n"]
        mean = s["sum"] / n / cpu if n else None
        f = lambda v, w: f"{v:{w}.1f}" if v is not None else f"{'-':>{w}s}"
        mn = s["min"] / cpu if s["min"] != 0xFFFFFFFF and n else None
        mx = s["max"] / cpu if n else None
        tot = sum(s["hist"]) or 1
        bars = " ".join(f"{h * 100 // tot:3d}" for h in s["hist"])
        L.append(f"{s['name']:>11s} {n / dl['dt']:7.0f} {f(mean, 7)} {f(mn, 6)} {f(mx, 7)} {pct(s['hist'], s['shift'], cpu, .5) or '-':>6s} "
                 f"{pct(s['hist'], s['shift'], cpu, .9) or '-':>6s} {pct(s['hist'], s['shift'], cpu, .99) or '-':>6s}   {bars}  (x{(1 << s['shift']) / cpu:.0f} us)")
    return L


class Reader:
    def __init__(self, link):
        self.l = link

    def op(self, op, page=0):
        import ko1_cfg as kc
        n = self.l.xfer(kc.pkt(0, 3, 6, CMD, op, page), rounds=3, poll=5)
        if n[6] != MARK:
            raise kc.CfgError("the dongle does not answer the chain statistics: its radio core is not a build with `chainstat` "
                              "(`ko1 install dongle --dongle-features=...,+chainstat`)")
        if n[7] == 0xEE:
            raise kc.CfgError(f"the dongle refused chain op {op} page {page}")
        return bytes(n[8:40])

    def read(self):
        raw = b"".join(self.op(0, p) for p in range(PAGES))[:BLOCK_LEN]
        d = decode(raw)
        d["t"] = time.time()
        return d


def open_reader(delay=0.02, node=None):
    import ko1_cfg as kc
    dev, pid = kc.open_device("receiver", node)
    return Reader(kc.Link(dev, delay))


def live(r, interval=1.0, seconds=None, log=None, out=print, clear=True):
    first = prev = r.read()
    if not first["on"]:
        out("chainstat is not running: `ko1 chain start` first")
        return None
    t_end = None if seconds is None else time.time() + seconds
    f = open(log, "a") if log else None
    try:
        while t_end is None or time.time() < t_end:
            time.sleep(interval)
            cur = r.read()
            dl = delta(prev, cur, cur["t"] - prev["t"])
            if clear and out is print:
                print("\x1b[H\x1b[2J", end="")
            for line in table_lines(dl):
                out(line)
            if f:
                f.write(json.dumps({"t": cur["t"], "raw": cur, "window": dl}) + "\n")
                f.flush()
            prev = cur
    except KeyboardInterrupt:
        pass
    finally:
        if f:
            f.close()
    return delta(first, prev, prev["t"] - first["t"])


def main(argv=None):
    ap = argparse.ArgumentParser(prog="ko1 chain", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    lv = sub.add_parser("live", help="a refreshing table of the chain statistics")
    lv.add_argument("--interval", type=float, default=1.0)
    lv.add_argument("--seconds", type=float, default=None)
    lv.add_argument("--log", help="append every reading and window to this JSON-lines file")
    lv.add_argument("--no-clear", action="store_true")
    on = sub.add_parser("once", help="every statistic since `start`")
    on.add_argument("--json", action="store_true")
    st = sub.add_parser("start", help="turn the cycle counter on, zero the statistics")
    sp = sub.add_parser("stop", help="stop counting")
    for p in (lv, on, st, sp):
        p.add_argument("--node", help="force a device path (/dev/hidrawN)")
        p.add_argument("--delay", type=float, default=0.02)
    a = ap.parse_args(argv)
    import ko1_cfg as kc
    try:
        r = open_reader(a.delay, a.node)
        if a.cmd in ("start", "stop"):
            r.op(1 if a.cmd == "start" else 2)
            print("chain statistics " + ("started (the counters are zero; `ko1 chain live`)" if a.cmd == "start" else "stopped"))
            return 0
        if a.cmd == "once":
            d = r.read()
            if a.json:
                print(json.dumps(d, indent=1))
                return 0
            zero = dict(d, sofs=0, stats=[dict(s, n=0, sum=0, hist=[0] * 8) for s in d["stats"]])
            for line in table_lines(delta(zero, d, 1.0)):
                print(line)
            print("(totals since `start`: the 'per s' column is a total here)" + ("" if d["on"] else "; not running now"))
            return 0
        total = live(r, a.interval, a.seconds, a.log, clear=not a.no_clear)
        if total:
            print("\nwhole run:")
            for line in table_lines(total):
                print(line)
        return 0
    except kc.CfgError as e:
        print(f"ko1 chain: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
