"""flock_edges.py -- the frame lock edge phase from the mouse's own edge log (fl_log): where MOTION edges land in the frame vs the lock's target (plan/61 step B).
    python3 work/flock_edges.py ELF [receiver|wired]"""
import sys, time, collections; sys.path[:0]=['work','.','out']
import mouse_trace as mt, ko1_dbg as kd, sensor_sample as ss
S = ss.syms(sys.argv[1]); link, tg = mt.link_for(sys.argv[2] if len(sys.argv) > 2 else "receiver")
def pk(a, n):
    out = []
    while len(out) < n:
        k = min(16, n - len(out))
        for _ in range(8):
            try: out += kd.peek(link, tg, a + 4*len(out), k); break
            except SystemExit: time.sleep(0.1)
        else: raise SystemExit("no answer")
    return out
b = lambda n: pk(S[n] & ~3, 1)[0] >> (8*(S[n]&3)) & 0xFF
li = pk(S["fl_li"], 1)[0]; log = pk(S["fl_log"], 256)
seq = [log[(li - 256 + k) & 255] for k in range(256)]
rd = pk(S["fl_rdc"],1)[0]; nf = b("fl_nfc"); tg_us = pk(S["fl_tgc"],1)[0]/16; ft = rd / nf / 16
ph = sorted(((v & 0xFFFF) / 16) % ft for v in seq)
print(f"read {rd/16:.0f} us, {nf} frames a read (frame {ft:.1f} us), target {tg_us:.1f} us" + (f", hw_src {b('hw_src')}" if "hw_src" in S else ""))
h = collections.Counter(int(p // 5) * 5 for p in ph)
print("edge phase in the frame (5 us bins):", sorted(h.items()))
e = sorted(((p - tg_us + ft / 2) % ft) - ft / 2 for p in ph)
n = len(e); print("edge - target, us: p10 %+.1f  p25 %+.1f  median %+.1f  p75 %+.1f  p90 %+.1f;  within +-5 us: %d of %d" % (e[n//10], e[n//4], e[n//2], e[3*n//4], e[9*n//10], sum(abs(x) <= 5 for x in e), n))
