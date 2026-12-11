#!/usr/bin/env python3
"""latrec.py -- plan/59's lateness / freeze recorder (KO1_MOUSE_LATREC=1 builds): the longest gap between reads, the read tail's start after its
read (histogram, 16 us bins), the read and SPI-end handlers' worst run times, the motion bursts refused for a busy SPI. GRTC times (us since
boot) with each worst, and the mouse's GRTC now, so "how long ago" can be lined up with what the user saw.

    python3 work/latrec.py ELF [--via wired|receiver]
"""
import argparse, os, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "out")]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("elf"); ap.add_argument("--via", default="wired")
    a = ap.parse_args(argv)
    import mouse_trace as mt, ko1_dbg as kd, sensor_sample as ss
    S = ss.syms(a.elf); link, tg = mt.link_for(a.via)
    def pk(addr, n=1):
        for _ in range(6):
            try: return kd.peek(link, tg, addr, n)
            except SystemExit: time.sleep(0.1)
        raise SystemExit("no answer")
    w = lambda n: pk(S[n])[0]
    now = pk(0x5F99C770)[0]
    ago = lambda t: f"{(now - t) / 1e6:.1f} s ago" if t else "never"
    if "lr_ent_max" in S:
        print(f"read interrupt entry: worst {w('lr_ent_max') / 16:.1f} us late ({ago(w('lr_ent_t'))}), entries > 64 us late: {w('lr_ent_n64')}")
    print(f"read gaps: longest {w('lr_gap_max')} us ({ago(w('lr_gap_t'))}), gaps > 1 ms: {w('lr_gap_n')}")
    h = pk(S["lr_tail_h"], 17)
    tot = sum(h) or 1
    print(f"read tail start after its read: worst {w('lr_tail_max')} us ({ago(w('lr_tail_t'))}); {tot} tails:")
    print("   " + "  ".join(f"{16*k}-{16*k+15}:{c}" for k, c in enumerate(h[:16]) if c) + (f"  >=256:{h[16]}" if h[16] else ""))
    print(f"read handler worst {w('lr_rd_dur')} us ({ago(w('lr_rd_dur_t'))}); SPI-end handler worst {w('lr_se_dur')} us ({ago(w('lr_se_dur_t'))})")
    print(f"motion bursts refused (SPI busy): {w('lr_skip')}, longest run {w('lr_skip_runmax')} reads")
    if "hw_src" in S:
        src = (pk(S["hw_src"] & ~3)[0] >> (8 * (S["hw_src"] & 3))) & 0xFF
        print(f"radio-clocked read (plan/60): state {'radio clock' if src else 'read timer'}; handovers {w('hw_on_n')}, back {w('hw_off_n')} "
              f"(watchdog {w('hw_watch_n')}, link gone {w('hw_link_n')}, supervisor: none {w('hw_sup_n')}, too few {w('hw_slow_n') if 'hw_slow_n' in S else '-'}); reads by the radio clock {w('hw_reads')}")
    if "fl_adur" in S:
        n = w('fl_adur_n')
        print(f"frame-lock P writes: {n}, mean {w('fl_adur_sum') / max(n, 1):.1f} us, worst {w('fl_adur')} us ({ago(w('fl_adur_t'))}); "
              f"END wait worst {w('fl_pmax')} polls, timeouts {w('fl_to')}; skipped {w('fl_skip')}")
    if "lr_ev" in S:
        n = w('lr_evn'); ev = pk(S["lr_ev"], 64)
        print(f"stalls logged: {n} (gap > 1 ms or entry > 64 us late); the last {min(n, 16)}, oldest first:")
        for k in range(max(0, n - 16), n):
            g, gl, cc0, cx = ev[4 * (k & 15):4 * (k & 15) + 4]
            print(f"   {ago(g):>12}  gap {gl & 0xFFFF:5d} us  entry {(gl >> 16) / 16:6.1f} us late  CC0 {cc0:6d}  link {cx & 0xFF}/{cx >> 8 & 0xFF}"
                  f"  P write since last read {cx >> 16 & 1}  SPI up {cx >> 24}")
    for n in ("rt_miss", "pl_lateapply", "fl_wd", "fl_gln"):
        if n in S: print(f"  {n}: {w(n)}")


if __name__ == "__main__":
    main()
