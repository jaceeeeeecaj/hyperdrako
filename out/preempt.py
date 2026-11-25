#!/usr/bin/env python3
"""preempt.py -- the replaced motion path under preemption, stock against the motion_patch image (plan/24 step 0, the gap of stockdiff: it runs one entry alone).

For a pair (low, high) of contexts that can interrupt each other, and a start state: low runs, and high is taken at instruction boundary k, for every k
(the same state each time). The outcome (RAM outside the stacks, the peripheral accesses of low and of high each in order) is
  serial    if it equals "high, then low" or "low, then high" run whole, else
  split     (a real interleaving: the two met in shared data).
Splits are not errors as such: stock has them. What is compared is the SET of final RAM states: an outcome ours can reach and stock cannot is reported.
The interrupted context's registers are saved and restored around high as the hardware does; high does not run while basepri masks its level or
between cpsid / cpsie. Not modelled: nesting deeper than two, the exclusive monitor (ldaex / stlex are not broken by the preemption, the hardware
clears the monitor on exception entry: a stlex then fails and retries), time.

    preempt.py mouse|dongle [--states N] [--pair NAME]        exit 1 if ours reaches a state stock does not
"""
import argparse, os, random, sys
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE)]
import motion_patch as mp, stockdiff as sd  # noqa: E402

RET2 = 0x0E0EF000
# (name, low, high, high's hardware level (stock), extra state); levels: resources_<dev>.md
PAIRS = {
    "mouse": [("motion send / slot", "motion_cb", "slot_start", 0), ("buttons or motion send / slot", "radio_send", "slot_start", 0), ("queue put / slot", "q_put", "slot_start", 0),
              ("motion send / radio", "motion_cb", "radio_irq", 1), ("radio / slot", "radio_irq", "slot_start", 0), ("radio / slot boundary", "radio_irq", "slot_boundary", 0),
              ("decode / slot", "paw_decode", "slot_start", 0), ("SPI end / radio", "spi_end_isr", "radio_irq", 1)],
    "dongle": [("dispatch / radio", "rx_dispatch", "radio_irq", 1), ("dispatch / slot", "rx_dispatch", "slot_irq", 0), ("radio / slot", "radio_irq", "slot_irq", 0),
               ("report build / dispatch", "report_build", "rx_dispatch", 6), ("IN complete / dispatch", "hid_in_complete", "rx_dispatch", 6),
               ("ring put / IN complete", "ring_put", "hid_in_complete", 99), ("IN complete / report build", "hid_in_complete", "report_build", 99),
               ("SOF / radio", "hid_sof", "radio_irq", 1), ("take / radio", "ring_take", "radio_irq", 1), ("submit / IN complete", "report_submit", "hid_in_complete", 99)]}
# level 99: thread against thread (a switch at any instruction). Whether the two threads can really preempt each other is the scheduler's business
# (both cooperative: only at a blocking call); these pairs are stricter than the hardware.


class PM(sd.Machine):
    """A Machine that can take `high` at boundary k of `low`."""
    def setup(self, image=None):
        if image is not None:
            self.uc.mem_write(image.base, bytes(image.buf)); self.uc.mem_write(self.ram, image.get(self.ram, self.n))
            self.snap = self.uc.mem_read(0x23000000, 0x40000)

    def seq(self, first, a1, second, a2, seed, mem):
        """first whole, then second whole, on one state"""
        A = self.run(first, seed, a1, mem)
        l1 = self.log
        keep = bytearray(self.uc.mem_read(0x23000000, 0x40000))      # (stack leftovers blanked: rx_dispatch reads uninitialised stack for a short frame, stock and ours)
        keep[sd.STK_LO - 0x23000000:sd.STK_HI - 0x23000000] = bytes(sd.STK_HI - sd.STK_LO)
        keep = bytes(keep); pk = [(p, bytes(self.uc.mem_read(p, 0x1000))) for p in sorted(self.pages)]
        B = self.run(second, seed ^ 0x5A5A, a2, [(0x23000000, keep)] + pk)
        return A["fault"] or B["fault"], B["ram"], l1, B["log"]

    def itset(self):
        """Addresses inside an IT block (not its first boundary): the emulator's state there is not trusted; skipped on both sides."""
        if not hasattr(self, "_it"):
            import capstone
            cs = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB | capstone.CS_MODE_MCLASS); cs.skipdata = True
            self._it = set()
            for lo, n in ((0x0E060000, 0x70000), (self.ram, self.n)):
                left, after = 0, False
                for x in cs.disasm(bytes(self.uc.mem_read(lo, n)), lo):
                    if left:
                        self._it.add(x.address); left -= 1; after = left == 0
                    elif after:                            # (the boundary right behind a block too: the emulator may still hold its condition state)
                        self._it.add(x.address); after = False
                    elif x.mnemonic.startswith("it") and len(x.mnemonic) <= 5:
                        left = len(x.mnemonic) - 1
                    if x.mnemonic.startswith("it") and len(x.mnemonic) <= 5 and not left: left = len(x.mnemonic) - 1
        return self._it

    def pre(self, low, a1, high, a2, k, seed, mem, level):
        """low; at its k-th instruction, high. None when low ends before k, 'masked' when the level is masked there."""
        import collections
        from unicorn import UC_HOOK_CODE
        uc, C = self.uc, self.C
        its, R = self.itset(), {}
        st = {"n": 0, "phase": 0, "why": None}
        rd = lambda x: uc.reg_read(getattr(C, "UC_ARM_REG_" + x))
        wr = lambda x, v: uc.reg_write(getattr(C, "UC_ARM_REG_" + x), v)
        names = [f"R{i}" for i in range(13)] + ["LR", "APSR"]
        def at(u, a, size, _):
            if self.done: return
            if st["phase"] == 1:
                if a == RET2:                              # high is done: back to the interrupted instruction
                    st["phase"], st["log2"] = 2, self.log
                    self.log, self.cnt, self.entry, self.seed = st["log"], st["cnt"], low, seed
                    for x in names: wr(x, R[x])
                    wr("SP", R["SP"]); wr("BASEPRI", R["BASEPRI"]); wr("PRIMASK", R["PRIMASK"])
                    wr("PC", st["pc"] | 1)
                return
            if st["phase"] == 2 or a == sd.RET or (sd.EXT[self.dev].get(a) and a != self.entry): return
            if st["n"] == k:
                bp, prim = rd("BASEPRI"), rd("PRIMASK")
                st["phase"] = 2
                if prim or (bp and (level == 99 or level >= bp >> 5)): st["why"] = "masked"; return
                if a in its: st["why"] = "it"; return
                for x in names + ["SP", "BASEPRI", "PRIMASK"]: R[x] = rd(x)
                st.update(phase=1, pc=a, log=self.log, cnt=self.cnt)
                self.log, self.cnt, self.entry, self.seed = [], collections.Counter(), high, seed ^ 0x5A5A
                for i in range(13): wr(f"R{i}", 0x22220000 + i)
                for i, v in enumerate(a2): wr(f"R{i}", v)
                wr("SP", (R["SP"] - 0x400) & ~7); wr("LR", RET2 | 1); wr("PC", high | 1)
                return
            st["n"] += 1
        h = uc.hook_add(UC_HOOK_CODE, at)
        uc.mem_write(RET2, b"\x00\xbf\x00\xbf")
        try:
            r = self.run(low, seed, a1, mem)
        finally:
            uc.hook_del(h)
        if st["why"]: return st["why"]
        if st["phase"] == 0: return None
        if st["phase"] == 1: return r["fault"] or "high: no return", r["ram"], self.log, []
        return r["fault"], r["ram"], r["log"], st["log2"]


def q(r, base, slots, slot, hdr, size=25, lens=None, want=None):
    """A queue about to become empty or full, or with a few entries."""
    cap = r.choice([2, 3, 4, slots])
    t = r.randrange(cap)
    n = want if want is not None else r.choice([0, 1, 1, 2, cap - 1, cap])
    n = min(n, cap)
    out = [(base, bytes([n == cap, n == 0, (t + n) % cap, t, cap, size]))]
    for i in range(slots):
        out.append((base + hdr + slot * i, bytes([r.choice(lens or [7])]) + r.randbytes(slot - 1)))
    return out


def focus(dev, low, high, r):
    import motion_rows as mr
    mem = []
    put = lambda a, d: mem.append((a, d))
    if dev == "mouse":
        what = r.choice(["build", "build", "build", "resend"]) if high == "slot_start" and low != "radio_irq" else r.choice(["build", "ack", "ack", "sent", "resend"])
        mr.mouse(put, what)
        edge = r.random() < .5                             # half: all queues empty, or one entry: the reader and the writer meet at the same slot
        for i in range(7):
            mem += q(r, 0x2300B4E9 + 0x12A * i, 24, 12, 10, lens=[1, 3, 6], want=r.choice([0, 0, 0, 1]) if edge else None)
        put(0x2300B1F4, bytes([0 if edge else r.choice([0, 0, 1]), 0, 0, 0, r.choice([0, 0, 3]), 0, 0, 0, 0, 0, r.choice([0, 1]), 0, r.choice([0, 1]), 0, 0]))
        put(0x23009D44, sd.u32(r.choice([0, 2]))); put(0x23009C74, sd.u32(r.choice([0, 0x10, 0x20, 0x30])))
        put(0x2300A94C, r.randbytes(4)); put(0x2300A944, r.randbytes(4)); put(0x2300B20A, sd.u8(r.randrange(3))); put(0x2300B20B, sd.u8(r.choice([0, 0, 1])))
        if high == "slot_boundary": put(0x2300B394, sd.u8(r.choice([4, 6, 8]))); put(0x5302854C, sd.u32(r.choice([125, 140])))
    else:
        mr.dongle(put, r.choice(["frame", "frame", "addr", "acked"]) if "radio_irq" in (low, high) else r.choice(["miss", "next"]) if high == "slot_irq" else "x")
        for i in range(5):
            mem += q(r, 0x23005DDC + 0x280 * i, 24, 25, 12, lens=[16, 16, 8])
        for i in range(2):
            mem += q(r, 0x23006FC4 + 0x280 * i, 24, 25, 12, lens=[7, 7, 2, 10])
        if low == "rx_dispatch" or high == "rx_dispatch":
            t = r.randrange(3); put(0x23006FC4, bytes([0, 0, (t + 1) % 4, t, 4, 25])); put(0x23006FC4 + 12 + 25 * t, bytes([7, r.choice([2, 2, 2, 0x1A, 3, 0x0B]), 1, 3, 0, 5, 0]))
        if "hid_in_complete" in (low, high): put(0x23006D4C, sd.u32(1))
        if "ring_put" == low: pass
        for o in (0x148, 0x14C): put(0x53028000 + o, sd.u32(r.choice([0, 1])))
        put(0x2300841C, sd.u8(r.choice([0, 1]))); put(0x23008414, r.randbytes(2)); put(sd.H + 0x14A, r.randbytes(1))
    return mem


def states(dev, low, high, n):
    """Start states where both have something to do: low's and high's own state builders, high's first (low's fields win), on one memory."""
    by = {f.name: f for f in sd.FNS[dev]}
    for k in range(n):
        r, m1, m2 = random.Random(f"{low}{high}{k}"), [], []
        a2 = by[high].setup(r, lambda a, d: m2.append((a, d)))
        a1 = by[low].setup(r, lambda a, d: m1.append((a, d)))
        # the caller's buffer of low and of high must differ
        if a2 and any(x >= sd.OUTB and x < sd.OUTB + 0x1000 for x in a2 if isinstance(x, int)):
            m2 = [(a + 0x2000 if sd.OUTB <= a < sd.OUTB + 0x1000 else a, d) for a, d in m2]
            a2 = [x + 0x2000 if sd.OUTB <= x < sd.OUTB + 0x1000 else x for x in a2]
        mem = m2 + m1
        if k % 4:                                          # three of four: the state where the two meet (link up, a frame due, queues near empty / full)
            mem += focus(dev, low, high, r)
            if low == "q_put": a1 = [a1[0], sd.OUTB, r.choice([1, 4])]
            if low == "radio_send": a1 = [r.choice([7, 8, 9]), a1[1]]
        yield k, a1, a2, mem


def test_pair(dev, pair, n, P=None, S=None, verbose=True):
    name, low, high, level = pair
    by = {f.name: f for f in sd.FNS[dev]}
    res = dict(points=[0, 0], split=[0, 0], masked=[0, 0], faults=[0, 0], queues=[0, 0], new=0, ser=0)
    ex = []
    for k, a1, a2, mem in states(dev, low, high, n):
        out = []
        for w, M in enumerate((S, P)):
            s1 = M.seq(by[high].addr, a2, by[low].addr, a1, k ^ 0x5A5A, mem)
            s2 = M.seq(by[low].addr, a1, by[high].addr, a2, k, mem)
            if s1[0] or s2[0]:
                out = None; break
            ser = {clean(M, s1[1]), clean(M, s2[1])}
            got, i = {}, 0
            while True:
                r = M.pre(by[low].addr, a1, by[high].addr, a2, i, k, mem, level)
                if r is None: break
                i += 1
                if r in ("masked", "it"):
                    res["masked"][w] += r == "masked"; continue
                res["points"][w] += 1
                if r[0]:
                    res["faults"][w] += 1; ex.append(f"{name} state {k} at instruction {i - 1} {'stock' if not w else 'ours'}: {r[0]}"); continue
                c = clean(M, r[1])
                if broken_queues(dev, c) and not any(broken_queues(dev, x) for x in ser):
                    res["queues"][w] += 1
                    if res["queues"][w] == 1: ex.append(f"{name} state {k}: {high} at instruction {i - 1} of {low} leaves a broken queue, {'stock' if not w else 'ours'}: {[(hex(b), list(c[b - 0x23000000:b - 0x23000000 + 5])) for b in broken_queues(dev, c)]}")
                if c not in ser: res["split"][w] += 1
                got.setdefault(c, i - 1)
            out.append((ser, got))
        if out is None: continue
        sset = out[0][0] | set(out[0][1])
        for c, i in out[1][1].items():
            if c not in sset and c not in out[1][0]:
                res["new"] += 1
                ref = min(sset, key=lambda x: sum(p != q for p, q in zip(x, c)))
                d = [hex(0x23000000 + j) for j in range(0x40000) if ref[j] != c[j]]
                ex.append(f"{name} state {k}: ours, {high} at instruction {i} of {low}: a state stock never reaches; nearest stock state differs at {d[:6]}" + (f" (+{len(d) - 6})" if len(d) > 6 else ""))
        if len(set(out[1][0]) ^ set(out[0][0])): ex.append(f"{name} state {k}: serial results differ"); res["ser"] += 1
    if verbose:
        print(f"{name:32} points {res['points'][0]:6}/{res['points'][1]:6}  masked {res['masked'][0]:5}/{res['masked'][1]:5}  split {res['split'][0]:5}/{res['split'][1]:5}  faults {res['faults']}  broken queues {res['queues']}  states only ours reaches: {res['new']}", flush=True)
        for e in ex[:3]: print("     " + e)
    return res, ex


def broken_queues(dev, ram):
    """Queues whose flags contradict their indices: full and empty, head != tail yet flagged, head == tail with neither flag."""
    base = [(0x2300B4E9 + 0x12A * i) for i in range(3)] if dev == "mouse" else [0x23005DDC + 0x280 * i for i in range(5)] + [0x23006FC4 + 0x280 * i for i in range(2)]
    out = []
    for b in base:
        f, e, h, t, cap = ram[b - 0x23000000:b - 0x23000000 + 5]
        if cap and ((f and e) or (h != t and (f or e)) or (h == t and not (f or e))): out.append(b)
    return out


CODE = {}
def clean(M, ram):
    r = bytearray(ram)
    for a in CODE[M.dev]: r[a - 0x23000000] = 0
    return bytes(r)


def machines(dev, mut=None):
    new, img = mp.build(dev, mut=mut)[0], mp.Img(dev)
    CODE[dev] = [a for a in (new.run(new.base + k) for k in range(len(img.buf)) if new.buf[k] != img.buf[k]) if a >= 0x20000000]
    S, P = PM(dev, b""), PM(dev, b"")
    P.setup(new)
    return S, P


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("dev", choices=PAIRS); ap.add_argument("--states", type=int, default=20); ap.add_argument("--pair", type=int); ap.add_argument("--mut")
    a = ap.parse_args()
    S, P = machines(a.dev, a.mut.split('=>') if a.mut else None); bad = 0
    for n, p in enumerate(PAIRS[a.dev]):
        if a.pair is not None and a.pair != n: continue
        r, _ = test_pair(a.dev, p, a.states, P, S); bad += r["new"] + r["ser"] + sum(r["faults"])
    sys.exit(bool(bad))
