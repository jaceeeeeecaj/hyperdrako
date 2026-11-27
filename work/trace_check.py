"""trace_check.py -- the hot-path trace (plan/27) in emulation: armed, every traced entry records its event (our C inline, stock's through the wrappers);
armed or not, everything else is as the untraced build: RAM (but the ring), calls, peripheral accesses (but TIMER022's).   trace_check.py [trials]"""
import random, struct, sys
sys.path[:0] = ["src", "out", "work", "."]
import mouse_build as sb, native_check as nc, selections, stockdiff as sd
BASE, ON, T022 = 0x2302A000, 0x54520001, 0x5302A000
WANT = {"read_isr": {1}, "spi_end_isr": {3}, "paw_decode": {4}, "motion_cb": {5, 6}, "q_put": {7}, "q_get": {8}, "slot_timer": {9}, "frame_build": {10}, "radio_irq": {11}, "spi_burst": {2}}


def check(trials=60, quiet=True, motion=None, to_ram=()):
    on, opts = selections.SELECTIONS["a"]
    mv = {n for g in sb.MOTION_GROUPS.values() for n in g} - {"motion_cb"} if motion is None else motion
    U, T = sb.moved(on, opts, irq_level=4, clock=128, motion=mv), sb.moved(on, opts, irq_level=4, clock=128, motion=mv, trace=True, to_ram=to_ram)
    K = dict(nc.KERN); [K.pop(a, None) for a in sb.TRACED.values()]; old = nc.KERN; nc.KERN = K
    try: A, B = nc.M(U, U.A), nc.M(T, T.A)
    finally: nc.KERN = old
    F = {f.name: f for f in sd.FNS["mouse"]}; bad = []
    differ = [i for i in range(0x40000) if A.snap[i] != B.snap[i]]          # (code addresses in .data: the two images are laid out differently)
    ent = lambda N, a: N.cf.get(a, N.A(a)) if a not in N.mods["wraps"] else None
    import relink_boot
    yT = relink_boot.sym(T)
    for name, a in sb.TRACED.items():
        f = F[name]; seen = set(); d = 0
        for k in range(trials):
            r = random.Random(f"tr{name}{k}"); mem = nc.state(r); args = f.setup(r, lambda x, v: mem.append((x, v)))
            fix = lambda N: [(x, struct.pack("<I", N.A(0x0E086454))) if x == 0x23009D28 else (x, struct.pack("<I", N.A(0x0E0705F8) | 1)) if x == 0x2300A868 and any(v) else (x, v) for x, v in mem]
            eb = yT[f"trw_{name}"] & ~1 if f"trw_{name}" in yT else T.cf.get(a, T.A(a))
            for armed in (0, 1):
                m2 = fix(T) + ([(BASE, struct.pack("<II", ON, 0))] if armed else [])
                X = A.run(U.cf.get(a, U.A(a)) if f"trw_{name}" not in yT else U.cf.get(a, U.A(a)), k, args, fix(U)); Y = B.run(eb, k, args, m2)
                ra, rb = bytearray(X["ram"]), bytearray(Y["ram"])
                ev = [(struct.unpack_from("<I", rb, BASE - 0x23000000 + 16 + 8 * j + 4)[0] & 0xFF) for j in range(struct.unpack_from("<I", rb, BASE - 0x23000000 + 4)[0])] if armed else []
                for z in (ra, rb):
                    z[BASE - 0x23000000:BASE - 0x23000000 + 16 + 8 * 1024] = bytes(16 + 8 * 1024); z[0xC58:0x3820] = bytes(0x3820 - 0xC58)
                    for i in differ: z[i] = 0
                    z[0x9D28:0x9D2C] = bytes(4); z[0xA868:0xA86C] = bytes(4)
                    z[sd.OUTB + 0x81 - 0x23000000:sd.OUTB + 0xC0 - 0x23000000] = bytes(0x3F)   # (the burst's fill bytes: stock takes them from r2, which nothing sets on the read path)          # (each image's own ops table and callback, as set up)
                strip = lambda L, armed=armed: [x for x in L if not (x[0] in ("r", "w") and T022 <= x[1] < T022 + 0x1000)
                                                and not (armed and x[0] == "r" and 0x5302814C <= x[1] < 0x5302815C)]   # (armed: the slot point reads the compares that fired)
                same = strip(X["log"]) == strip(Y["log"]) and ra == rb and bool(X["fault"]) == bool(Y["fault"])
                if armed: seen |= set(ev)
                if not same:                                   # (an entry also records what it calls: the read the burst, SPI end the decode, ...)
                    d += 1
                    if d == 1: bad.append((name, k, armed, "behaviour", X["fault"], Y["fault"], [hex(0x23000000 + i) for i in range(0x40000) if ra[i] != rb[i]][:6],
                                           [(p, q) for p, q in zip(strip(X["log"]), strip(Y["log"])) if p != q][:2], len(strip(X["log"])), len(strip(Y["log"]))))
        if not (WANT[name] <= seen): bad.append((name, "never recorded", sorted(seen)))
        if not quiet: print(f"{name:12} {'wrapper' if f'trw_{name}' in yT else 'inline '} differences {d} of {2 * trials}; events seen {sorted(seen)}")
    return bad


if __name__ == "__main__":
    b = check(int(sys.argv[1]) if len(sys.argv) > 1 else 60, False)
    b += check(int(sys.argv[1]) if len(sys.argv) > 1 else 60, False, motion=False)
    for x in b: print(x)
    sys.exit(1 if b else 0)
