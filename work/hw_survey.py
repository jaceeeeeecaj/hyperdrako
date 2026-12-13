#!/usr/bin/env python3
"""hw_survey.py -- what the debug ports can reach on the nRF54H20 (plan/64, 2026-12-13). Step 1: ownership.

For each global-domain peripheral (Nordic's nrf54h20_global.h list, one entry per distinct base, plus the PPIBs / IRQMAP seen in the
vendor's PERIPHCONF), ONE read of offset 0 (TASKS: write-only, a read has no side effect; GPIO ports: OUT) through one AP, with the Teensy's
'apread1' (one transfer each, WAIT retried up to 2000 then aborted). Result per (ap, address): OK + value, FAULT, or STALL. A STALL leaves
the debug bus stuck until a power cycle (TEMP did, 2026-12-13): the scan stops there, the address is recorded, and the next run skips it.

State: out/analysis/hw_survey.json {"ap1": {"0x5F9A2000": ["OK", "0x00000000"], ...}, "ap0": {...}}. Resumable; one device job at a time.
Run capped:  timeout -k 5 900 prlimit --as=500000000 nice -n 10 python3 work/hw_survey.py --ap 1
AP0 needs the app core held first ('debugwait yes'; release with 'appgo yes'): --ap 0 checks CPUWAIT and refuses otherwise.
"""
import argparse, json, os, re, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import serial, spilog

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "..", "out", "analysis", "hw_survey.json")
MDK = "nrf54h20_global.h"
EXTRA = {0x5F923000: "PPIB(0x5F923000)", 0x5F924000: "IRQMAP(0x5F924000)", 0x5F925000: "PPIB(0x5F925000)",
         0x5F99D000: "PPIB(0x5F99D000)", 0x5F9BD000: "PPIB(0x5F9BD000)"}
# bus order: the buses the mouse uses first, the one that stalled (0x5F98xxxx, TEMP) last
ORDER = [0x5F9A, 0x5F99, 0x5F9B, 0x5F93, 0x5F92, 0x5F9C, 0x5F9D, 0x5F90, 0x5F8C, 0x5F8D, 0x5F8E, 0x5F08, 0x5F09, 0x5F98]
LINE = re.compile(r"select (\w+), TAR (\w+), DRW ([\w-]+), RDBUFF ([\w-]+) \((\d+) WAITs\) -> 0x([0-9A-F]{8})")


def periphs(mdk_dir):
    names = {}
    for ln in open(os.path.join(mdk_dir, MDK)):
        m = re.match(r"#define NRF_([A-Z0-9_]+)_S_BASE\s+0x([0-9A-F]+)UL", ln)
        if m and m.group(2).startswith("5F"): names.setdefault(int(m.group(2), 16), []).append(m.group(1))
    for a, n in EXTRA.items(): names.setdefault(a, []).append(n)
    def key(a): return (ORDER.index(a >> 16) if (a >> 16) in ORDER else len(ORDER), a)
    return [(a, "/".join(names[a])) for a in sorted(names, key=key)]


class Teensy:
    def __init__(self):
        p = spilog.find_port("16c0")
        if not p: sys.exit("no Teensy")
        self.s = serial.Serial(p, 115200, timeout=0.2); time.sleep(0.3); self.s.read(65536)
        self.cmd("fast")

    def cmd(self, c, tmo=20.0, end=None):
        self.s.reset_input_buffer(); self.s.write((c + "\r").encode()); out, t0, last = b"", time.time(), time.time()
        while time.time() - t0 < tmo:
            d = self.s.read(4096); out += d
            if d: last = time.time()
            if end and end.encode() in out: break
            if not end and out and not d and time.time() - last > 1.0: break
        return out.decode("latin1")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ap", type=int, required=True, choices=(0, 1))
    ap.add_argument("--mdk", default="/tmp/claude-0/-app/e165dd48-3613-56b4-a45b-430293da1dd1/scratchpad/hal_nordic_src/nrfx/bsp/stable/mdk/nrf54h/nrf54h20")
    ap.add_argument("--limit", type=int, default=0, help="at most this many new reads")
    a = ap.parse_args()
    st = json.load(open(STATE)) if os.path.exists(STATE) else {}
    res = st.setdefault(f"ap{a.ap}", {})
    t = Teensy()
    if a.ap == 0:
        o = t.cmd("apread1 0 5201150C", end="apread1 done")
        m = LINE.search(o)
        if not m or m.group(4) != "OK" or int(m.group(6), 16) != 1: sys.exit(f"refused: the app core is not held (CPUWAIT read: {o.strip()[-120:]})")
    n = 0
    for addr, name in periphs(a.mdk):
        k = f"0x{addr:08X}"
        if k in res: continue
        if a.limit and n >= a.limit: break
        o = t.cmd(f"apread1 {a.ap} {addr:08X}", end="apread1 done")
        m = LINE.search(o)
        if not m:                                       # (no read happened: the debug port did not answer the connect, or garbled; nothing recorded)
            print(f"AP{a.ap} {k}: no read ({o.strip()[-120:]}); stopped, nothing recorded", flush=True)
            return 3
        elif m.group(4) == "OK": r = ["OK", "0x" + m.group(6)]
        elif m.group(4) == "WAIT" and int(m.group(5)) >= 2000: r = ["STALL", ""]
        else: r = [next(g for g in m.group(1, 2, 3, 4) if g not in ("OK", "-")), ""]
        res[k] = r + [name]; n += 1
        json.dump(st, open(STATE + ".tmp", "w"), indent=1); os.replace(STATE + ".tmp", STATE)
        print(f"AP{a.ap} {k} {name:40s} {r[0]} {r[1]}", flush=True)
        if r[0] in ("STALL", "NOREPLY"):
            print("stopped: the debug bus may be stuck until a power cycle; the next run skips this address", flush=True)
            return 2
    print(f"done: {n} new reads, {len(res)} recorded for AP{a.ap}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
