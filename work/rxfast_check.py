#!/usr/bin/env python3
"""rxfast_check.py -- MOD_RXFAST's spi_end_isr (fw/motion/mouse_motion.c) against stock's 0x0E06BA8C in Unicorn (out/analysis/sensor_read_audit_20261205.md 3.2).

    python3 work/rxfast_check.py [--trials 1500] [--mutations]

Same random states through both (stockdiff's m_spi, plus random RX bytes and burst lengths). Equal: RAM after, every call (target and arguments; the
decode op's buffer compared by its 6 bytes, not its address: ours passes a copy), and the multiset of peripheral writes (only their order may differ:
the END clear / STOP / CS high move behind the decode). --mutations: each planted bug must be seen.
"""
import argparse, collections, os, random, sys
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT, os.path.join(ROOT, "out"), os.path.join(ROOT, "src")]
import stockdiff as sd

DEC = 0x2301B000                                           # (m_spi's decode op stub)
MUTS = [("w[1] = R32(rx + 4);", "w[1] = R32(rx + 8);"),
        ("(u8 *)w + 1, R8(0x2300AAC6)", "(u8 *)w + 2, R8(0x2300AAC6)"),
        ("            R32(0x5F938404) = 0x80;\n            R8(0x2300AAC7) = 0;", "            R8(0x2300AAC7) = 0;"),
        ("            a_set(0x230084CC, 1);\n            EXT(0x0E073844", "            EXT(0x0E073844")]


def setup(r, put):
    sd.m_spi(r, put)
    put(sd.OUTB, r.randbytes(8))
    put(0x2300AAC6, bytes([r.choice([6, 6, 6, 7, 1, r.randrange(256)])]))
    put(0x2300B20E, bytes([r.choice([1, 1, 1, 0])])); put(0x2300B20F, bytes([r.choice([1, 2, 1, 0])]))   # (the radio on / link state: the fast branch only with both)
    return []


def run(trials, mut=None):
    blob, at, _ = sd.build("mouse", mut, defines=["MOD_RXFAST=1"])
    m = sd.Machine("mouse", blob); sd.map_nvic(m.uc)
    m.stubs_local = {DEC: (["m6@0", "r1"], None)}
    bad = 0
    for k in range(trials):
        mem = []; rng = random.Random(f"rxfast{k}"); args = setup(rng, lambda a, d: mem.append((a, d)))
        A, B = m.run(0x0E06BA8C, k, args, mem), m.run(at["spi_end_isr"], k, args, mem)
        calls = lambda R: [x for x in R["log"] if x[0] == "call"]
        writes = lambda R: collections.Counter(x for x in R["log"] if x[0] == "w")
        why = [w for w, ok in (("fault", not A["fault"] and not B["fault"]), ("ram", A["ram"] == B["ram"]), ("calls", calls(A) == calls(B)),
                               ("writes", writes(A) == writes(B))) if not ok]
        if why:
            bad += 1
            if bad <= 2 and not mut: print(f"  trial {k}: {why} stock {calls(A)} ours {calls(B)} {A['fault']} {B['fault']}")
    return bad


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--trials", type=int, default=1500); ap.add_argument("--mutations", action="store_true"); a = ap.parse_args()
    bad = run(a.trials); print(f"spi_end_isr MOD_RXFAST vs stock: {bad} / {a.trials} differ")
    ok = bad == 0
    if a.mutations:
        for old, new in MUTS:
            b = run(min(a.trials, 300), (old, new)); seen = b > 0
            print(f"  mutation {'seen' if seen else 'MISSED'} ({b} trials): {new.strip()[:60]!r}"); ok &= seen
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
