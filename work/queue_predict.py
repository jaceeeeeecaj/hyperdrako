"""queue_predict.py -- what `ko1 cfg queuestat` should read: the user's selection with queuestat in the closed loop, its own counters."""
import sys, struct
sys.path[:0] = ["work", "out", "."]
import queue_build as qb, modbuild as mb, chain, ko1_cfg
ASM = {"click-core.impl": "asm", "anti-slam.impl": "asm"}
for speed in (1.2, 2, 4):
    for depth in (8, 2):
        on = qb.YOURS[0] + ["queuestat", "motion-queue"]; o = dict(qb.YOURS[1], **ASM, **{"motion-queue": str(depth)})
        keep = {}
        R = chain.Sim.run
        def run(self, us, R=R):
            A = 0x2300B7B0
            rd = lambda: struct.unpack("<11H", bytes(self.m.uc.mem_read(A, 22)))
            self.at(1e5, lambda: keep.__setitem__("a", rd())); self.at(us - 1e4, lambda: keep.__setitem__("b", rd()))
            return R(self, us)
        chain.Sim.run = run
        r = qb.run(on, o, speed=speed)
        chain.Sim.run = R
        d = [(y - x) & 0xFFFF for x, y in zip(keep["a"], keep["b"])]
        n = sum(d[:9])
        print(f"speed {speed} depth {depth}: waiting {[round(100 * v / n, 1) for v in d[:depth + 1]]} %, mean {sum(k * v for k, v in enumerate(d[:9])) / n:.2f} = {sum(k * v for k, v in enumerate(d[:9])) / n * 125:.0f} us, refused {100 * d[9] / max(1, d[10]):.1f} % of the reads with motion   (age p50 {r['age_p50']} us)")
