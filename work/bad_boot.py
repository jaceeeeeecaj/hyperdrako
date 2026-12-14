#!/usr/bin/env python3
"""bad_boot.py -- power-on boots until one where the idle lock is bad (lost / re-acquired), then on it: TIMER132's setup (the capture's timebase),
the capture latencies and the raw MOTION-edge times through a burst (hc_use as given), vs the same on a good boot.
    python3 work/bad_boot.py ELF [--boots 8]"""
import argparse, collections, os, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]
import flock_diag as fd


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("elf"); ap.add_argument("--boots", type=int, default=8); a = ap.parse_args()
    fd.VARS = ("pp_acqs", "pp_rej", "pp_lost", "hc_lat", "hc_n", "fl_log", "fl_li", "fl_cur", "fl_pbo", "fl_r", "fl_on")
    Y = fd.syms(a.elf); t = fd.Teensy()
    seen = set()
    for b in range(a.boots):
        t.cmd("ctrlreset yes", tmo=30); time.sleep(8)
        for _ in range(2): subprocess.run(["python3", os.path.join(HERE, "ko1_dbg.py"), "--via", "wired", "link", "wireless"], capture_output=True, timeout=30); time.sleep(3)
        time.sleep(4)
        st = {n: t.words(Y[n][0], 1)[0] for n in ("pp_acqs", "pp_rej", "pp_lost")}
        kind = "good" if st["pp_acqs"] == 1 and st["pp_lost"] == 0 else "BAD"
        print(f"boot {b}: {kind} {st}", flush=True)
        if kind in seen: continue
        seen.add(kind)
        w = t.words(0x5F9B2504, 4); cc = t.words(0x5F9B2540, 6); sh = t.words(0x5F9B2200, 1)[0]
        print(f"  TIMER132 mode/bitmode/-/prescaler {[hex(x) for x in w]} shorts {sh:#x} CC {cc}; GPIOTE PUBLISH {[hex(x) for x in t.words(0x5F934180, 4)]}; DPPIC130/134 CHEN {t.words(0x5F922500,1)[0]:#x}/{t.words(0x5F9B1500,1)[0]:#x}", flush=True)
        r = subprocess.run([sys.executable, "-u", os.path.join(HERE, "quick_cmp.py"), f"bb{b}", "--rounds", "1", "--seconds", "2", "--settle", "0.3"],
                           capture_output=True, text=True, env={**os.environ, "QC_NODE": "receiver"}, timeout=60)
        L = [l for l in r.stdout.splitlines() if ": frame" in l]; print("  " + (L[-1].split("; host")[0] if L else "?"), flush=True)
        ad = Y["hc_lat"][0]; raw = b"".join((x or 0).to_bytes(4, "little") for x in t.words(ad & ~3, 66))[ad & 3:][:256]
        c = collections.Counter(raw); print("  latency us:", sorted(c.items())[:20], flush=True)
        li = t.words(Y["fl_li"][0], 1)[0]; lg = t.words(Y["fl_log"][0], 256)
        E = [(lg[i & 255] >> 16, (lg[i & 255] & 0xFFFF) / 16) for i in range(li - 64, li)]
        print("  edges (read, us after it):", " ".join(f"{n & 0xFFF}:{x:.0f}" for n, x in E[-40:]), flush=True)
        print("  P", t.words(Y["fl_cur"][0] & ~3, 1)[0] >> 8 * (Y["fl_cur"][0] & 3) & 0xFF, flush=True)
        ad = Y["fl_on"][0]; w0 = t.words(ad & ~3, 1)[0]; sh = 8 * (ad & 3)
        t.cmd(f"poke {ad & ~3:#x} {w0 & ~(0xFF << sh):#x}", tmo=10); time.sleep(1)
        for k in range(2):
            r = subprocess.run([sys.executable, "-u", os.path.join(HERE, "quick_cmp.py"), f"bboff{b}", "--rounds", "1", "--seconds", "2", "--settle", "0.3"],
                               capture_output=True, text=True, env={**os.environ, "QC_NODE": "receiver"}, timeout=60)
            L = [l for l in r.stdout.splitlines() if ": frame" in l]; print("  lock OFF: " + (L[-1].split("; host")[0] if L else "?"), "P", t.words(Y["fl_cur"][0] & ~3, 1)[0] >> 8 * (Y["fl_cur"][0] & 3) & 0xFF, flush=True)
        t.cmd(f"poke {ad & ~3:#x} {w0:#x}", tmo=10); time.sleep(1)
        r = subprocess.run([sys.executable, "-u", os.path.join(HERE, "quick_cmp.py"), f"bbon{b}", "--rounds", "1", "--seconds", "2", "--settle", "0.3"],
                           capture_output=True, text=True, env={**os.environ, "QC_NODE": "receiver"}, timeout=60)
        L = [l for l in r.stdout.splitlines() if ": frame" in l]; print("  lock on again: " + (L[-1].split("; host")[0] if L else "?"), flush=True)
        if len(seen) == 2: return


if __name__ == "__main__":
    main()
