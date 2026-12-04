#!/usr/bin/env python3
"""replay_c.py -- the recorded switch contacts (clicks*.json) through the REAL click core of a source build (fw/features/click_core.c as linked in
the image, run in the emulator at every read tick), its press / release reports collected; compared with the model (fastsim.py) on the same ticks.

    python3 work/clicks/replay_c.py [--fast-us 625] [--modes fast,fast] [--tick 125] [clicks.json ...]
"""
import argparse, collections, json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path[:0] = [HERE, os.path.join(ROOT, "src"), os.path.join(ROOT, "out"), os.path.join(ROOT, "work"), ROOT]

REPORT = 0x23000CAC                                       # stock_click_report (stock's RAM code)


def model(tl, b, mode, fus, tick, tpms):
    """the click core's rules per read tick, as fw/features/click_core.c has them (fast: CK_FUS_ANY, CK_FAST_NO; no relfbf / fastguard / click-irq;
    safe: the latch), without anti-slam -> [(press, release)]"""
    lim_p, lim_r = ((tpms * fus) >> 10) + 2 if fus is not None else 0, (tpms >> 2) + 1
    out, s, c, p = [], 0, 0, None
    k, lv, t = 0, tl[0][1], tl[0][0]
    while t <= tl[-1][0] + 5000:
        while k < len(tl) and tl[k][0] <= t: lv = tl[k][1]; k += 1
        nc, no = lv >> (2 * b) & 1, lv >> (2 * b + 1) & 1
        v = s
        if mode == "safe":
            v = nc if no ^ nc else s
        elif s == 0 and no == 0 and nc == 1:
            v, c = 1, 0
        elif nc == s:
            c = 0
        else:
            c += 1
            if c >= (lim_r if s == 1 else lim_p): v, c = nc, 0
        if v != s:
            if v: p = t
            else: out.append((p, t))
            s = v
        t += tick
    return out


def build(modes, fast_us, pair=True):
    import mouse_build as sb, selections, modules
    on, opts = selections.SELECTIONS["a"]
    o = dict(opts)
    for side, m in zip(("left", "right"), modes):
        if m != "safe": o[f"click-core.{side}"] = m
    if fast_us is not None: o["click-core.fast-us"] = str(fast_us)
    if not pair:                                          # (the pair veto off: for the comparison with the model, which has none)
        orig = modules.collect
        modules.collect = lambda on_, opts_: [(s_, [("AS_PAIR=0" if d.startswith("AS_PAIR=") else d) for d in ds], n, y) for s_, ds, n, y in orig(on_, opts_)]
    try:
        N = sb.moved(on, o)
    finally:
        if not pair: modules.collect = orig
    o2 = dict(o, **{f"{m}.impl": "c" for m in modules.IMPL_C if m in on})
    N.ck_defines = [d for s, ds, _, _ in modules.collect(on, o2) if "click" in str(s) for d in ds]
    if not pair: N.ck_defines = ["AS_PAIR=0" if d.startswith("AS_PAIR=") else d for d in N.ck_defines]
    return N


class Replay:
    def __init__(self, N, tpms):
        import native_check as nc, relink_boot, stockdiff as sd
        self.sd = sd
        self.N, self.y = N, relink_boot.sym(N)
        d = {}
        for x in N.ck_defines:
            k, _, v = x.partition("=")
            d[k] = v
        g = lambda k: int(d[k], 0)
        self.port = (g("CK_PORT0"), g("CK_PORT1")); self.bit = ((g("CK_NC0"), g("CK_NO0")), (g("CK_NC1"), g("CK_NO1")))
        self.tpms_at, self.tpms = g("CK_TPMS"), tpms
        self.m = nc.M(N, N.A)
        self.reports = []
        rep, m, out = N.A(REPORT), self.m, self.reports
        orig = m._code
        def code(uc, a, size, u):
            return orig(uc, a, size, u)
        m._code = code
        from unicorn import UC_HOOK_CODE
        m.uc.hook_del(m.uc_hook); m.uc_hook = m.uc.hook_add(UC_HOOK_CODE, code)
        self.entry = self.y["ck_core"] & ~1
        self.first = True
        self.ckb, self.state = int(d["CKB"], 0), [0, 0]          # (the core's logical state per button: CKB + 1 + b; 1 pressed, 0 released)

    def levels(self, lv):
        """recorded level word -> the two ports' IN registers (all other pins high: pull-ups, nothing pressed)"""
        w = [0xFFFFFFFF, 0xFFFFFFFF]
        for b in (0, 1):
            nc, no = lv >> (2 * b) & 1, lv >> (2 * b + 1) & 1
            p = b if self.port[0] != self.port[1] else 0
            for bit, v in zip(self.bit[b], (nc, no)):
                if not v: w[p] &= ~(1 << bit)
        return w

    def tick(self, t, lv):
        self.now = t
        w = self.levels(lv)
        mem = [(self.port[0] + 0xC, w[0].to_bytes(4, "little")), (self.port[1] + 0xC, w[1].to_bytes(4, "little"))]
        m, uc, C = self.m, self.m.uc, self.m.C
        if self.first:
            r = m.run(self.entry, 0, [], mem + [(self.tpms_at, bytes([self.tpms]))])
            self.first = False
        else:
            for a, dd in mem: uc.mem_write(a, dd)
            m.log, m.done, m.entry = [], False, self.entry
            m.cnt, m.ncall, m.seed, m.steps, m.seen = collections.Counter(), collections.Counter(), 0, 0, set()
            uc.reg_write(C.UC_ARM_REG_SP, self.sd.SP); uc.reg_write(C.UC_ARM_REG_LR, self.sd.RET | 1)
            try:
                uc.emu_start(self.entry | 1, 0, count=60000)
            except Exception as e:  # noqa: BLE001
                raise SystemExit(f"fault at {t}: {e}")
            if not m.done: raise SystemExit(f"no return at {t}")
        st = list(uc.mem_read(self.ckb + 1, 2))
        for b in (0, 1):
            if st[b] != self.state[b]:
                if st[b] in (0, 1): self.reports.append((t, b, st[b]))
                self.state[b] = st[b]


def replay(N, tl, tick, tpms):
    R = Replay(N, tpms)
    k, lv, t = 0, tl[0][1], tl[0][0]
    while t <= tl[-1][0] + 5000:
        while k < len(tl) and tl[k][0] <= t: lv = tl[k][1]; k += 1
        R.tick(t, lv)
        t += tick
    out = {0: [], 1: []}
    for b in (0, 1):
        p = None
        for t, bb, st in R.reports:
            if bb != b: continue
            if st and p is None: p = t
            elif not st and p is not None: out[b].append((p, t)); p = None
    return out, R.reports


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--fast-us", type=int, default=625); ap.add_argument("--modes", default="fast,fast")
    ap.add_argument("--tick", type=int, default=125); ap.add_argument("--pair", action="store_true", help="the pair veto on (the real configuration); "
                    "default off, so the C must equal the model exactly"); ap.add_argument("files", nargs="*")
    a = ap.parse_args()
    modes = a.modes.split(",")
    fus = a.fast_us if "fast" in modes else None
    N = build(modes, fus, pair=a.pair)
    tpms = 1000 // a.tick
    bad = 0
    for f in a.files or ["clicks.json", "clicks2.json", "clicks3.json"]:
        for ph in json.load(open(os.path.join(ROOT, f) if not os.path.exists(f) else f))["phases"]:
            tl = ph["timeline"]
            if not tl: continue
            got, raw = replay(N, tl, a.tick, tpms)
            for b in (0, 1):
                mo = model(tl, b, modes[b], fus, a.tick, tpms)
                same = got[b] == mo
                bad += not same
                print(f"{f:12s} {ph['label']:5s} {'LR'[b]} {modes[b]:4s}: C {len(got[b]):3d} presses, model {len(mo):3d}" + ("" if same else "   <- DIFFERENT"))
    print("C equals the model, press for press and release for release" if not bad else f"{bad} differ")
