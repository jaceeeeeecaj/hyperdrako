#!/usr/bin/env python3
"""zclass.py -- one row per function: what it is, its real code size, contexts, hardware (plan/24 step 0). Writes out/analysis/zmap/class_<dev>.csv.
class: named (matched to a reference) | position (unnamed, but between two named functions of the Zephyr part of the image: Zephyr, name unknown, H) |
in_c (vendor, converted: fw/motion, out/stockdiff.py) | read (vendor, named in the fwir symbols: read by hand) | noted (vendor, a note cites an address in
it) | unread (vendor, nothing) | data (no code reached). Size = bytes of code fwir lifts, not the distance to the next start.
    zclass.py mouse|dongle"""
import csv, collections, os, re, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); Z = os.path.join(ROOT, "out", "analysis", "zmap")
sys.path[:0] = [HERE, os.path.join(ROOT, "out"), ROOT]
import fwir, stockdiff  # noqa: E402
dev = sys.argv[1]
sym = os.path.join(HERE, "fwir_symbols_mouse.txt" if dev == "mouse" else "fwir_symbols_dongle_rad.txt")
fl, ram, n = stockdiff.IMG[dev]
canon = lambda a: a - ram + fl if ram <= a < ram + n else a
names = {int(r["stock_addr"], 16): r for r in csv.DictReader(open(f"{Z}/names_{dev}.csv"))}
ann = list(csv.DictReader(open(f"{Z}/annotated_{dev}.csv"))); notes = {int(r["addr"], 16): r for r in ann}
hand = {}
for m in re.finditer(r"^(fn|isr|thread)\s+([0-9a-f]{8})\s+(\S+)", open(sym).read(), re.M):
    hand.setdefault(canon(int(m[2], 16)), m[3])
inc = {canon(f.addr): f.name for f in stockdiff.FNS[dev]}
with tempfile.TemporaryDirectory() as t:
    img = os.path.join(ROOT, "official-firmware", f"54H_{dev}_Cpurad_App_v01.09.02.05.hex")
    sp = os.path.join(t, "s"); own = open(sym).read(); used = set(hand.values())
    ex = []
    for a, r in names.items():
        nm = re.sub(r"\W", "_", r["name"].split("|")[0])
        if a in hand: continue
        while nm in used: nm += "_"
        used.add(nm); ex.append(f"fn {a:08x} {nm}")
    open(sp, "w").write(own + "\n" + "\n".join(ex) + "\n")
    subprocess.run([sys.executable, f"{HERE}/fwir.py", "build", img, "-o", f"{t}/i", "--symbols", sp, *(["--ram-block", f"{fl:#x}:{ram:#x}:{n:#x}"] if dev == "dongle" else [])], check=True, stdout=subprocess.DEVNULL)
    ir = fwir.IR(f"{t}/i")
starts = sorted(notes)
import motion_patch  # noqa: E402
_img = motion_patch.Img(dev); _img.entries = {f.addr for f in stockdiff.FNS[dev]}
inside = set()
for f in stockdiff.FNS[dev]:                               # a 'start' inside a converted function is not one (decoded data)
    e = motion_patch.extent(_img, f.addr)
    inside |= {canon(x) for x in e if x != f.addr}
for s_ in [x for x in starts if x in inside or any(canon(f.addr) < x < canon(f.addr) + f.size for f in stockdiff.FNS[dev])]:
    starts.remove(s_)
import bisect
code, ctx, per = collections.Counter(), collections.defaultdict(set), collections.defaultdict(set)
seen = {}
for a, r in ir.f.items():
    for b in r["b"]:
        for k in range(canon(int(b[0], 16)), canon(int(b[0], 16)) + b[1], 2):
            seen[k] = a
        for o in b[4]:
            m = re.match(r"[rw] ((?:P5[0-9a-f]{7}|RADIO|TIMER020|EGU020|RDTIMER|SOFTIMER|DPPIC130|GPIOTE130))", o)
            if m:
                i = bisect.bisect_right(starts, canon(int(b[0], 16))) - 1
                if i >= 0: per[starts[i]].add(m[1])
for k, a in seen.items():
    i = bisect.bisect_right(starts, k) - 1
    if i >= 0:
        code[starts[i]] += 2; ctx[starts[i]] |= set(ir.f[a]["c"])
callers = collections.defaultdict(set)
for a in ir.f:
    for _, c in ir.callers.get(a, ()): callers[canon(a)].add(ir.name(c))
# Zephyr area: a run of unnamed functions (at most 12) between two named ones, each with a third name within 4 functions
def dense(i, d):
    return sum(1 for j in range(i, i + 5 * d, d) if 0 <= j < len(starts) and starts[j] in names) >= 3
rows, tot = [], collections.defaultdict(lambda: [0, 0])
for i, a in enumerate(starts):
    p = next((j for j in range(i - 1, max(-1, i - 13), -1) if starts[j] in names), None)
    q = next((j for j in range(i + 1, min(len(starts), i + 13)) if starts[j] in names), None)
    between = p is not None and q is not None and q - p <= 13 and dense(p, -1) and dense(q, 1) and not fl <= a < fl + n
    c = "named" if a in names else "data" if not code[a] else "in_c" if a in inc else "read" if a in hand else "position" if between and not int(notes[a]["mentions"]) else "noted" if int(notes[a]["mentions"]) else "unread"
    nm = names[a]["name"] if a in names else inc.get(a) or hand.get(a, "")
    rows.append((f"{a:#010x}", code[a], c, nm, " ".join(sorted(ctx[a])[:6]), " ".join(sorted(per[a])), " ".join(sorted(callers[a])[:4]), notes[a]["first_mention"][:90]))
    tot[c][0] += 1; tot[c][1] += code[a]
with open(f"{Z}/class_{dev}.csv", "w", newline="") as f:
    w = csv.writer(f); w.writerow(("addr", "code_bytes", "class", "name", "contexts", "peripherals", "callers", "first_note")); w.writerows(rows)
s = sum(v[1] for v in tot.values())
print(dev, s, "code bytes:", "  ".join(f"{k} {v[0]} fn {v[1]} B {100 * v[1] / s:.0f}%" for k, v in sorted(tot.items(), key=lambda kv: -kv[1][1])))
u = [r for r in rows if r[2] in ("noted", "unread")]
hot = [r for r in u if "isr:" in r[4]]
print("  vendor not read, reached from an interrupt:", len(hot), "fn", sum(r[1] for r in hot), "B; largest:", [(r[0], r[1], r[4][:40]) for r in sorted(hot, key=lambda r: -r[1])[:8]])
