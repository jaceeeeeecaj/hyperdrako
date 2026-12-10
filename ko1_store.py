"""ko1_store.py -- `ko1 store`: our settings store on the receiver (plan/54; fw/common/store.c, fw/dongle/store_rx.c: group 6 cmd 0x7A).

    ko1 store stats                     the store's state (active area, generation, keys, writes, errors)
    ko1 store list                      every key and its length
    ko1 store get KEY                   a key's value (hex)
    ko1 store set KEY HEX               (host-owned keys and tests; firmware-owned keys go through their owner, e.g. `ko1 cfg pll`)
    ko1 store del KEY
    ko1 store flush                     wait until everything set is in MRAM
KEY: a number (0x0102) or a name from fw/common/store_keys.h (pll_auto, pll_target)."""
import argparse, os, re, struct, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE]
CMD = 0x7A
STATS = ("errors", "invalid records skipped", "compactions", "words written", "active area", "generation", "write position", "keys",
         "keys waiting for MRAM", "region holds other data (nothing written)", "loaded")


def keys():
    """names from fw/common/store_keys.h: SK_PLL_AUTO -> pll_auto"""
    out = {}
    try:
        for m in re.finditer(r"#define SK_(\w+)\s+(0x[0-9A-Fa-f]+)u?", open(os.path.join(HERE, "fw", "common", "store_keys.h")).read()):
            out[m[1].lower()] = int(m[2], 16)
    except OSError:
        pass
    return out


def key_of(s):
    k = keys()
    return k[s.lower()] if s.lower() in k else int(s, 0)


class Rx:
    def __init__(self):
        import ko1_cfg as kc
        self.kc = kc
        dev, _ = kc.open_device("receiver")
        self.link = kc.Link(dev, 0.005)

    def cmd(self, op, *b, tries=30):
        kc = self.kc
        for _ in range(tries):
            n = self.link.xfer(kc.pkt(0, 2 + len(b), 6, CMD, op, *b), rounds=3, poll=10)
            if n[5] == CMD and n[6] == 0x53 and n[7] == op:
                if n[8] == 0xFE:                           # (the receiver just started: the store not loaded yet)
                    time.sleep(0.1); continue
                return bytes(n)
            time.sleep(0.02)
        raise SystemExit("ko1 store: no answer (a receiver build without the store, from before plan/54?)")

    def stats(self):
        r = self.cmd(0)
        return dict(zip(STATS, struct.unpack_from("<11I", r, 8)))

    def get(self, key):
        r = self.cmd(1, key & 0xFF, key >> 8)
        return None if r[8] == 0xFF else r[9:9 + r[8]]

    def set(self, key, val):
        if not 1 <= len(val) <= 32: raise SystemExit("a value is 1..32 bytes")
        r = self.cmd(2, key & 0xFF, key >> 8, len(val), *val)
        if r[8]: raise SystemExit("refused (the table full?)")

    def delete(self, key):
        return self.cmd(3, key & 0xFF, key >> 8)[8] == 0

    def list(self):
        out, i = [], 0
        while True:
            r = self.cmd(4, i)
            for c in range(r[8]):
                out.append((r[9 + 3 * c] | r[10 + 3 * c] << 8, r[11 + 3 * c]))
            if r[57] == 0xFF or r[8] == 0: return out
            i = r[57]

    def flush(self, timeout=30.0):
        t_end = time.monotonic() + timeout
        while time.monotonic() < t_end:
            if not self.cmd(5)[8]: return True
            time.sleep(0.02)
        return False


def main(argv=None):
    ap = argparse.ArgumentParser(prog="ko1 store", description=__doc__.split("\n\n")[0])
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("stats"); sp.add_parser("list"); sp.add_parser("flush")
    g = sp.add_parser("get"); g.add_argument("key")
    s = sp.add_parser("set"); s.add_argument("key"); s.add_argument("hex")
    d = sp.add_parser("del"); d.add_argument("key")
    a = ap.parse_args(argv)
    rx = Rx()
    names = {v: k for k, v in keys().items()}
    if a.cmd == "stats":
        for k, v in rx.stats().items(): print(f"  {k:<44} {v}")
    elif a.cmd == "list":
        for k, n in rx.list():
            v = rx.get(k)
            print(f"  {k:#06x} {names.get(k, ''):<14} {n:2d} bytes  {v.hex(' ') if v is not None else ''}")
    elif a.cmd == "get":
        v = rx.get(key_of(a.key)); print(v.hex(" ") if v is not None else "(not set)")
    elif a.cmd == "set":
        rx.set(key_of(a.key), bytes.fromhex(a.hex)); print("set (in RAM now; in MRAM shortly: `ko1 store flush` waits for it)")
    elif a.cmd == "del":
        print("deleted" if rx.delete(key_of(a.key)) else "(not set)")
    elif a.cmd == "flush":
        print("in MRAM" if rx.flush() else "still writing after 30 s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
