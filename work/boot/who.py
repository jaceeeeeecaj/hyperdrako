"""Who calls the given functions (transitively, up to depth 4), with the owning function and thread names."""
import sys, csv, bisect, collections
sys.path[:0] = ['/app/hyperdrako/work', '/app/hyperdrako/out']
import relink
dev = sys.argv[1]; T = [int(x, 16) for x in sys.argv[2:]]
s = relink.Split(dev).run(); rlo, rhi = relink.RAMCODE[dev]; Z = "/app/hyperdrako/out/analysis/zmap"
fns = sorted((int(r['addr'], 16), r['name']) for r in csv.DictReader(open(f"{Z}/functions_{dev}.csv"))); fa = [a for a, _ in fns]
ctx = {int(r['addr'], 16): r['contexts'] for r in csv.DictReader(open(f"{Z}/class_{dev}.csv"))}
fl = lambda a: a - rlo + s.rfl if rlo <= a < rhi else a
own = lambda a: fns[bisect.bisect_right(fa, fl(a)) - 1]
inv = collections.defaultdict(set)
for a, vs in s.calls.items():
    for v in vs: inv[fl(v)].add(a)
# pointer words: who stores the function's address
for t in T:
    print(f"== {t:#x} {own(t)[1]}  ctx={ctx.get(t, '')}")
    seen = set()
    def up(f, d):
        for a in sorted(inv.get(f, ())):
            o = own(a)
            if (o[0], d) in seen: continue
            seen.add((o[0], d)); print("   " * d + f"  <- {a:#x} in {o[0]:#x} {o[1]}  ctx={ctx.get(o[0], '')[:60]}")
            if d < 4: up(o[0], d + 1)
    up(t, 1)
    lits = [a for a, (v, *_) in s.lits.items() if isinstance(v, int) and False]
