#!/usr/bin/env python3
"""hc_check.py -- the MOTION edge's hardware capture (KO1_FL_HWCAP builds): a short servo burst (quick_cmp, input grabbed first), then the
interrupt latencies the capture measured (hc_lat: us between the edge and fl_edge's software capture; 255 = no hardware capture).
    python3 work/hc_check.py ELF [--use 0|1] [--bursts 2]"""
import argparse, os, subprocess, sys, collections
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]
import flock_diag as fd


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("elf"); ap.add_argument("--use", type=int); ap.add_argument("--bursts", type=int, default=2)
    a = ap.parse_args()
    fd.VARS = ("hc_use", "hc_w", "hc_lat", "hc_n", "hc_miss")
    Y = fd.syms(a.elf); t = fd.Teensy()
    if a.use is not None:
        ad = Y["hc_use"][0]; w = t.words(ad & ~3, 1)[0]; sh = 8 * (ad & 3)
        w = (w & ~(0xFF << sh)) | (a.use << sh)
        print(t.cmd(f"poke {ad & ~3:#x} {w:#x}", tmo=10).strip()[-80:])
    for b in range(a.bursts):
        r = subprocess.run([sys.executable, "-u", os.path.join(HERE, "quick_cmp.py"), f"hc{b}", "--rounds", "1", "--seconds", "2", "--settle", "0.3"],
                           capture_output=True, text=True, env={**os.environ, "QC_NODE": "receiver"}, timeout=60)
        L = [l for l in r.stdout.splitlines() if ": frame" in l]
        print("burst:", L[-1].split("; host")[0] if L else r.stdout.strip()[-300:], flush=True)
        ad, _ = Y["hc_lat"]; w = t.words(ad & ~3, 66)
        raw = b"".join((x or 0).to_bytes(4, "little") for x in w)[ad & 3:][:256]
        n = t.words(Y["hc_n"][0], 1)[0]; m = t.words(Y["hc_miss"][0], 1)[0]
        hw = t.words(Y["hc_w"][0] & ~3, 1)[0]
        c = collections.Counter(raw)
        v = sorted(x for x in raw if x != 255)
        q = lambda p: v[min(len(v) - 1, int(p * len(v)))] if v else None
        print(f"  edges {n}, no capture {m}, wired word {hw:#010x}; latency us p10 {q(.1)} p50 {q(.5)} p90 {q(.9)} p99 {q(.99)} max {v[-1] if v else None}", flush=True)
        print("  hist:", sorted(c.items()), flush=True)


if __name__ == "__main__":
    main()
