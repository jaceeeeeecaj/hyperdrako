"""flock_hw_sim.py -- plan/61 step B in the chain simulator: the frame lock's edge times on the radio clock (HWREAD) vs the simulator's truth.
    python3 work/flock_hw_sim.py      (~10 min)"""
import os, sys, struct; os.environ["KO1_MOUSE_HWREAD"]="1"; sys.path[:0]=['tests','.','src','work','out']
import mouse_build as sb, selections, chain2, dongle, relink_boot
on, opts = selections.SELECTIONS["a"]
opts = dict(opts, **{"motion-queue": "1", "fps-fixed": "12k-lock"})
M = sb.moved(on, opts, irq_level=3, clock=128, motion=True, to_ram=sb.HOT_RAM, ramdelta=0x100000, phase_lock=26, grid125=True, pll=True, slot16=True)
D = dongle.moved([m for m in dongle.YOURS if m != "chainstat"] + ["usbdirect", "pll"], channels=(78,), grid125=True)
y = relink_boot.sym(M)
def mot(t): return (0.0, 0.0) if t < 20000 else (t / 700.0, t / 1500.0)      # (steady motion from 20 ms: a new count most frames)
PL = 0x23028700
def tw(s):
    raw = s.d.uc._uc if hasattr(s.d.uc, "_uc") else s.d.uc
    raw.mem_write(PL, struct.pack("<I", 0x504C4C31) + bytes([2, 2]) + bytes(0x7A))
    rm = s.m.uc._uc if hasattr(s.m.uc, "_uc") else s.m.uc
    rm.mem_write(y["fl_moff"], bytes([4]))                                 # (observe: the lock measures, never writes P: the sim has no P)
s = chain2.Sim2(M, D, period=250, radio=125, seed=3, hops=[78] * 5, drift=-18.0, tweak=tw, slot16=True, motion=mot, **chain2.HW_2026_12)
s.fper = 83.0
edges, starts = [], []
mp0 = s.motion_pin
def mp(low):
    if low and not s.pin_low: edges.append(s.now)
    mp0(low)
s.motion_pin = mp
ss0 = s.spi_start
def ss(d, t): starts.append(t); ss0(d, t)
s.spi_start = ss
mr = s.m.uc._uc if hasattr(s.m.uc, "_uc") else s.m.uc
r32 = lambda a: int.from_bytes(bytes(mr.mem_read(a, 4)), 'little')
rd8 = lambda n: bytes(mr.mem_read(y[n], 1))[0]
s.run(150000)
print("hw_src", rd8("hw_src"), "on", r32(y["hw_on_n"]), "off", r32(y["hw_off_n"]), "hw reads", r32(y["hw_reads"]), "fl_seq", r32(y["fl_seq"]), "edges(sim)", len(edges), "reads(sim)", len(starts))
li = r32(y["fl_li"]); log = [r32(y["fl_log"] + 4 * (k & 255)) for k in range(max(0, li - 256), li)]
# ground truth: each sim edge's time since the last read start, us; firmware: its t (ticks /16)
import bisect
truth = []
for e in edges[-len(log):] if log else []:
    i = bisect.bisect_right(starts, e) - 1
    truth.append(e - starts[i] if i >= 0 else None)
fw = [(v & 0xFFFF) / 16.0 for v in log]
d = [f - t for f, t in zip(fw, truth) if t is not None]
print("pairs", len(d))
if d:
    d.sort(); print("firmware - truth, us: min %.2f p10 %.2f median %.2f p90 %.2f max %.2f" % (d[0], d[len(d)//10], d[len(d)//2], d[9*len(d)//10], d[-1]))
    print("off by a slot or more (|diff| > 60 us):", sum(abs(x) > 60 for x in d))
print("sample fw/truth:", [(round(f,1), round(t,1)) for f, t in list(zip(fw, truth))[-8:]])
tr = [t for t in truth if t is not None]
print("truth range us: %.1f .. %.1f (a read is 250 us: edges in both slots)" % (min(tr), max(tr)))
bins = [0]*5
for f, t in zip(fw, truth):
    if t is not None: bins[min(4, int(t // 62.5))] += abs(f - t - 9.86) < 2
print("within 2 us of the constant, by quarter of the read:", bins[:4])
tot = [0]*4; bad = []
for f, t in zip(fw, truth):
    if t is None: continue
    q = min(3, int(t // 62.5)); tot[q] += 1
    if abs(f - t - 9.86) >= 6: bad.append((round(t, 1), round(f - t, 1)))
print("edges by quarter of the read (0-62, 62-125, 125-187, 187-250 us):", tot, "| off by >= 6 us:", len(bad), bad[:10])
