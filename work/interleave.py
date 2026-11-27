"""interleave.py -- the interleaving explorer (plan/27 step 2): a function that runs in an interrupt, cut at every instruction boundary, with an interrupt
that shares its data run to completion at the cut, then resumed. Each state gives the set of outcomes (shared RAM, peripheral writes) over all cuts;
two images that differ only in the function under test are compared: an outcome only ours can produce is a race ours brings.

    interleave.py [states]        motion_cb (stock's vs ours, the rest of the image the same) preempted by the slot interrupt building a frame
"""
import collections, hashlib, random, struct, sys
sys.path[:0] = ["src", "out", "work", "."]
import mouse_build as sb, native_check as nc, selections, stockdiff as sd

PRIO_SLOT = 0x20                                         # (TIMER020, IRQ 40: Zephyr priority 0 = hardware level 1, above irq_lock's basepri 0x60)
REAL = (0x230028BC, 0x0E084EA0, 0x0E084E98, 0x23003458, 0x230034CC, 0x0E0705F8)     # (run for real: the send, its veneers, the queue; the function itself)


class X(nc.M):
    """nc.M that can stop after `limit` counted instructions and go on from where it stopped, without resetting memory."""
    def _code(self, uc, a, size, u):
        if a == self.tr_at and a != self.entry and not self.done:          # (the transport: wireless, the path under test)
            uc.reg_write(self.C.UC_ARM_REG_R0, 1); uc.reg_write(self.C.UC_ARM_REG_PC, self.reg("lr") | 1); return
        if not self.done and self.limit is not None and self.steps >= self.limit and self.inv.get(a) is None:
            self.paused = True; uc.emu_stop(); return
        return super()._code(uc, a, size, u)

    def start(self, mem):
        uc = self.uc; uc.mem_write(0x23000000, bytes(self.snap))
        for p in self.pages: uc.mem_write(p, bytes(0x1000))
        for a, d in mem: uc.mem_write(a, d)
        self.pages |= {a & ~0xFFF for a, _ in mem if a >= 0x50000000}
        self.log, self.cnt, self.seed = [], collections.Counter(), 0

    def go(self, entry, args, sp, limit=None, resume=None):
        C, uc = self.C, self.uc
        self.done, self.paused, self.steps, self.limit, self.seen, self.entry = False, False, 0, limit, set(), entry
        if resume is None:
            for k, v in enumerate(args): uc.reg_write(getattr(C, f"UC_ARM_REG_R{k}"), v)
            uc.reg_write(C.UC_ARM_REG_SP, sp); uc.reg_write(C.UC_ARM_REG_LR, sd.RET | 1); pc = entry | 1
        else:
            uc.context_restore(resume); pc = uc.reg_read(C.UC_ARM_REG_PC) | 1; self.steps = limit or 0; self.limit = None
        try:
            uc.emu_start(pc, 0, count=20000)
        except Exception as e:  # noqa: BLE001
            return f"fault {e}"
        return "paused" if self.paused else "done" if self.done else "no return"


def _can(self, prio):
    C = self.C; pm = self.uc.reg_read(C.UC_ARM_REG_PRIMASK); bp = self.uc.reg_read(C.UC_ARM_REG_BASEPRI)
    return not (pm & 1) and (bp == 0 or prio < bp)
X.can_preempt = _can


def machine(N):
    K = {a: v for a, v in nc.KERN.items() if a not in REAL}; old = nc.KERN
    K.update({0x0E06B964: [], 0x0E068B64: [], 0x0E068B9C: []})                    # (the radio poke, the lift functions: logged, they do not touch the queues)
    nc.KERN = K
    try: m = X(N, N.A)
    finally: nc.KERN = old
    m.tr_at = N.A(0x0E06E448); return m


def outcome(m, N):
    ram = bytearray(m.uc.mem_read(0x23000000, 0x40000))
    for lo, hi in ((0xC58, 0x3820), (sd.STK_LO - 0x23000000, sd.STK_HI - 0x23000000), (0x9D28, 0x9D2C), (0xA868, 0xA86C)): ram[lo:hi] = bytes(hi - lo)
    for i in m.differ: ram[i] = 0
    w = [x for x in m.log if x[0] == "w" or x[0] == "call"]
    return hashlib.sha1(bytes(ram) + repr(w).encode()).hexdigest()[:16]


def explore(N, m, fa, ga, state, cuts, prio=PRIO_SLOT):
    """-> {outcome}: fa cut at each instruction count 0..cuts (and not cut), ga run at the cut."""
    out, n_full = set(), None
    for k in [None] + list(range(cuts)):
        m.start(state)
        st = m.go(fa, [sd.OUTB], sd.SP, limit=k)
        if st == "paused" and not m.can_preempt(prio):         # (masked here: the interrupt comes at the unmask, another cut)
            ctx = m.uc.context_save(); st = m.go(fa, [], 0, limit=k, resume=ctx)
        elif st == "paused":
            ctx = m.uc.context_save()
            g = m.go(ga, [], sd.SP - 0x800)                 # (the preempting interrupt on the stack below)
            if g != "done": out.add(f"preemptor {g}"); continue
            st = m.go(fa, [], 0, limit=k, resume=ctx)
        elif k is not None:
            break                                          # (the function ended before this cut: every later cut is the same)
        out.add(outcome(m, N) if st == "done" else f"function {st}")
    m.start(state)                                         # (and right after it returns: a tail call in one version is a return in the other)
    st = m.go(fa, [sd.OUTB], sd.SP)
    if st == "done" and m.go(ga, [], sd.SP - 0x800) == "done":
        out.add(outcome(m, N))
    return out


def state(r):
    mem = nc.state(r); put = lambda a, v: mem.append((a, v))
    sd.m_mcb(r, put); sd.m_start(r, put)
    put(0x2300B20E, bytes([1, 1, 1]))                                             # (linked: the radio side takes from the queues)
    for o in (0x144, 0x148, 0x14C, 0x150, 0x154): put(0x53028000 + o, bytes(4))
    put(0x53028158, struct.pack("<I", 1))                                         # (the slot interrupt: CC6, build and send this slot's frame)
    put(sd.OUTB, bytes([1, 0]) + struct.pack("<hh", r.randrange(-40, 40), r.randrange(-40, 40)))   # (a sample with motion)
    return mem


def main(states=20, quiet=False, mutant=None):
    """mutant (old, new): a change to fw/motion's C in the second image only (the explorer's own check: a planted race must be seen)."""
    on, opts = selections.SELECTIONS["a"]
    mv = {n for g in sb.MOTION_GROUPS.values() for n in g}
    A = sb.moved(on, opts, irq_level=4, clock=128, motion=mv - {"motion_cb"})
    import relink
    rt = relink.ram_text
    if mutant:
        relink.ram_text = lambda d, t: (lambda x: (x.replace(mutant[0], mutant[1], 1) if mutant[0] in x and "q_adv" in x else x))(rt(d, t))
    try: B = sb.moved(on, opts, irq_level=4, clock=128, motion=mv)
    finally: relink.ram_text = rt
    ma, mb_ = machine(A), machine(B)
    for m in (ma, mb_): m.differ = [i for i in range(0x40000) if ma.snap[i] != mb_.snap[i]]
    fa, fb = A.A(0x0E0705F8), B.cf[0x0E0705F8]; ga, gb = A.cf[0x23003230], B.cf[0x23003230]
    res = []
    from unicorn import UC_HOOK_CODE
    hits = []                                              # (a state counts when both sides really share the motion queue: a put into it, a take from it)
    for m, N in ((ma, A), (mb_, B)):
        m.uc.hook_add(UC_HOOK_CODE, lambda uc, a, z, _, m=m: hits.append(("p", m.uc.reg_read(m.C.UC_ARM_REG_R0))), begin=N.cf[0x23003458], end=N.cf[0x23003458])
        m.uc.hook_add(UC_HOOK_CODE, lambda uc, a, z, _, m=m: hits.append(("g", m.uc.reg_read(m.C.UC_ARM_REG_R0))), begin=N.cf[0x230034CC], end=N.cf[0x230034CC])
    seed, found = 0, 0
    while found < states and seed < 50 * states:
        r = random.Random(f"il{seed}"); st = state(r); seed += 1
        fix = lambda N, st=st: [(x, struct.pack("<I", N.A(0x0E086454))) if x == 0x23009D28 else (x, struct.pack("<I", N.A(0x0E0705F8) | 1)) if x == 0x2300A868 and any(v) else (x, v) for x, v in st]
        hits.clear(); mb_.start(fix(B)); mb_.go(fb, [sd.OUTB], sd.SP); p_ = ("p", 2) in hits
        hits.clear(); mb_.start(fix(B)); mb_.go(gb, [], sd.SP); g_ = ("g", 2) in hits
        if not (p_ and g_):
            continue
        s = found; found += 1
        oa, ob = explore(A, ma, fa, ga, fix(A), 600), explore(B, mb_, fb, gb, fix(B), 600)   # (more than either path: a cut list that ends early hides outcomes)
        only_ours, only_stock = ob - oa, oa - ob
        res.append((s, len(oa), len(ob), len(only_ours), len(only_stock)))
        if not quiet: print(f"state {s:3d}: stock {len(oa):2d} outcomes, ours {len(ob):2d}; only ours {len(only_ours)}, only stock {len(only_stock)}" + (f"  {sorted(only_ours)[:2]}" if only_ours else ""))
    return res


RACE = ("    copy(q + 10 + 12u * q[2], d, n);\n    PUBLISH();\n    q_adv(q, 2, 3, 0, 1);",          # (q_put publishes the entry before it is written)
        "    u32 s_ = q[2];\n    q_adv(q, 2, 3, 0, 1);\n    PUBLISH();\n    copy(q + 10 + 12u * s_, d, n);")


if __name__ == "__main__":
    r = main(int(sys.argv[1]) if len(sys.argv) > 1 else 20)
    print("states where ours can do what stock cannot:", sum(1 for x in r if x[3]))
