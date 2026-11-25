#!/usr/bin/env python3
"""zdppi.py -- DPPI channels of a stock radio core and the owner of every static RAM object (plan/24 step 0). Writes out/analysis/zmap/dppi_<dev>.md, ram_<dev>.csv.
DPPI: every store to a SUBSCRIBE / PUBLISH register (task / event offset + 0x80 in 0x080..0x3FF of RADIO, TIMER020, EGU020: the register map's layout, D)
and to DPPIC020 CHENSET / CHENCLR, with the value where fwir knows it. RAM: statically addressed words, grouped where the same functions use them and
they are adjacent; owner = who writes: Zephyr / vendor, contexts. Static: pointer accesses are not seen, so "no writer" is not "unused".
    zdppi.py mouse|dongle"""
import collections, csv, os, re, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); Z = os.path.join(ROOT, "out", "analysis", "zmap")
sys.path[:0] = [HERE, os.path.join(ROOT, "out"), ROOT]
import fwir, stockdiff  # noqa: E402
dev = sys.argv[1]; fl, ram, n = stockdiff.IMG[dev]
sym = os.path.join(HERE, "fwir_symbols_mouse.txt" if dev == "mouse" else "fwir_symbols_dongle_rad.txt")
canon = lambda a: a - ram + fl if ram <= a < ram + n else a
names = {int(r["stock_addr"], 16): r["name"].split("|")[0] for r in csv.DictReader(open(f"{Z}/names_{dev}.csv"))}
cls = {int(r["addr"], 16): r for r in csv.DictReader(open(f"{Z}/class_{dev}.csv"))}
starts = sorted(cls)
import bisect
own = open(sym).read(); have = set(re.findall(r"^(?:fn|isr|thread)\s+([0-9a-f]{8})", own, re.M)); used, ex = set(re.findall(r"^(?:fn|isr|thread)\s+[0-9a-f]{8}\s+(\S+)", own, re.M)), []
for a, nm in names.items():
    nm = re.sub(r"\W", "_", nm)
    if f"{a:08x}" in have: continue
    while nm in used: nm += "_"
    used.add(nm); ex.append(f"fn {a:08x} {nm}")
with tempfile.TemporaryDirectory() as t:
    open(f"{t}/s", "w").write(own + "\n" + "\n".join(ex) + "\n")
    subprocess.run([sys.executable, f"{HERE}/fwir.py", "build", os.path.join(ROOT, "official-firmware", f"54H_{dev}_Cpurad_App_v01.09.02.05.hex"), "-o", f"{t}/i", "--symbols", f"{t}/s",
                    *(["--ram-block", f"{fl:#x}:{ram:#x}:{n:#x}"] if dev == "dongle" else [])], check=True, stdout=subprocess.DEVNULL)
    ir = fwir.IR(f"{t}/i")
P = {v: k for k, v in fwir.PERIPH_NAMES.items()}
for k, x in re.findall(r"^periph ([0-9a-f]{8}) (\S+)", own, re.M): P[x] = int(k, 16)
V = {x: int(k, 16) for k, x in re.findall(r"^var ([0-9a-f]{8}) (\S+)", own, re.M)}


def addr(e):
    e = re.sub(r"\.[bhd]$", "", e); e = re.sub(r"^P(5[0-9a-f]{7})", r"0x\1", e); e = re.sub(r"^@([0-9a-f]{8})", r"0x\1", e)
    q = re.match(r"^([A-Za-z_][\w.]*|0x[0-9a-f]+)(?:\+(0x[0-9a-f]+|\d+))?$", e)
    if not q: return None
    b = P.get(q[1], V.get(q[1])) if not q[1].startswith("0x") else int(q[1], 16)
    return None if b is None else b + (int(q[2], 0) if q[2] else 0)


def fn_at(a):
    i = bisect.bisect_right(starts, canon(a)) - 1
    return starts[i]


def lab(a):
    r = cls[a]
    return f"{r['name'] or '-'} ({a:#010x})"


PN = {0x5302C000: "RADIO", 0x53028000: "TIMER020", 0x53025000: "EGU020", 0x53029000: "TIMER021", 0x5302A000: "TIMER022"}
RT = {0: "TXEN", 4: "RXEN", 8: "START", 0xC: "STOP", 0x10: "DISABLE", 0x14: "RSSISTART", 0x18: "BCSTART", 0x1C: "BCSTOP"}
RE_ = {0x200: "READY", 0x204: "TXREADY", 0x208: "RXREADY", 0x20C: "ADDRESS", 0x210: "FRAMESTART", 0x214: "PAYLOAD", 0x218: "END", 0x21C: "PHYEND", 0x220: "DISABLED", 0x224: "DEVMATCH", 0x228: "DEVMISS", 0x22C: "CRCOK", 0x230: "CRCERROR"}
def rname(base, o):
    p = PN[base]
    if p == "RADIO":
        if 0x100 <= o < 0x180: return "SUBSCRIBE_" + RT.get(o - 0x100, f"task{o - 0x100:#x}")
        if 0x300 <= o < 0x400: return "PUBLISH_" + RE_.get(o - 0x100, f"event{o - 0x100:#x}")
    elif p.startswith("TIMER"):
        if 0x80 <= o < 0x100: return "SUBSCRIBE_" + ({0: "START", 4: "STOP", 8: "COUNT", 0xC: "CLEAR"}.get(o - 0x80) or f"CAPTURE[{(o - 0xC0) // 4}]")
        if 0x1C0 <= o < 0x1E0: return f"PUBLISH_COMPARE[{(o - 0x1C0) // 4}]"
    elif p == "EGU020":
        if 0x80 <= o < 0xC0: return f"SUBSCRIBE_TRIGGER[{(o - 0x80) // 4}]"
        if 0x180 <= o < 0x1C0: return f"PUBLISH_TRIGGERED[{(o - 0x180) // 4}]"
wires, en, ramw = collections.defaultdict(set), collections.defaultdict(set), collections.defaultdict(lambda: [set(), set()])
for f in ir.f:
    for b in ir.f[f]["b"]:
        fa = fn_at(int(b[0], 16))
        for o in b[4]:
            m = re.match(r"([rw]) ([^=\s]+)(?:=(\S+))?", o)
            if not m: continue
            a = addr(m[2])
            if a is None: continue
            if 0x23000000 <= a < 0x23040000 and not ram <= a < ram + n - 0 or (0x23000000 <= a < 0x23040000):
                ramw[a][m[1] == "w"].add(fa)
            if m[1] != "w": continue
            base, off = a & ~0xFFF, a & 0xFFF
            v = int(m[3], 0) if m[3] and re.fullmatch(r"-?(0x[0-9a-f]+|\d+)", m[3]) else None
            if base in PN and rname(base, off): wires[(PN[base], rname(base, off))].add((v, fa))
            if base == 0x53022000 and off in (0x504, 0x508): en["CHENSET" if off == 0x504 else "CHENCLR"].add((v, fa))
# the set-up functions executed: their values
M = stockdiff.Machine(dev, b"")
for f in {"mouse": [0x0E0720D0], "dongle": [0x0E0B4814]}[dev]:
    r = M.run(f, 0, [], [])
    for k, x in enumerate(r["log"]):
        if x[0] == "w" and (x[1] & ~0xFFF) in PN and rname(x[1] & ~0xFFF, x[1] & 0xFFF):
            key = (PN[x[1] & ~0xFFF], rname(x[1] & ~0xFFF, x[1] & 0xFFF))
            wires[key] = {y for y in wires[key] if not (y[0] is None and y[1] == f)} | {(x[3], f)}
    print(dev, hex(f), "executed:", r["fault"] or "ok", len(r["log"]), "accesses")
L = [f"# DPPI of the stock {dev} radio core (DPPIC020; generated by work/zdppi.py)", "",
     "Register names by the peripherals' layout (D). A value of `0x80000000 | n` joins channel n; 0 = cleared. `?` = fwir does not know the value.", "",
     "| peripheral | register | value (channel) | set by |", "|---|---|---|---|"]
for (p, r), s in sorted(wires.items()):
    for v in sorted({x[0] for x in s}, key=lambda x: (x is None, x)):
        vv = "?" if v is None else "cleared" if v == 0 else f"channel {v & 0xFF}" if v & 0x80000000 else hex(v)
        L.append(f"| {p} | {r} | {vv} | {', '.join(sorted(lab(x[1]) for x in s if x[0] == v))} |")
L += ["", "## Channel switches", "", "| register | mask (channels) | by |", "|---|---|---|"]
for k, s in sorted(en.items()):
    for v in sorted({x[0] for x in s}, key=lambda x: (x is None, x)):
        L.append(f"| {k} | {'?' if v is None else hex(v) + ' (' + ','.join(str(i) for i in range(32) if v >> i & 1) + ')'} | {', '.join(sorted(lab(x[1]) for x in s if x[0] == v))} |")
ch = collections.defaultdict(lambda: ([], []))
for (p, r), s in wires.items():
    for v, _ in s:
        if v and v & 0x80000000: ch[v & 0xFF][r.startswith("SUB")].append(f"{p} {r.split('_', 1)[1]}")
L[4:4] = ["## Channels", "", "| channel | event | task |", "|---|---|---|"] + [f"| {c} | {', '.join(sorted(set(x[0])))} | {', '.join(sorted(set(x[1])))} |" for c, x in sorted(ch.items())] + ["", "## Registers", ""]
open(f"{Z}/dppi_{dev}.md", "w").write("\n".join(L) + "\n")
# RAM objects
cl = lambda f: "Zephyr" if f in names or cls[f]["class"] == "position" else "vendor"
keys, obj = sorted(ramw), []
sig = lambda a: (frozenset(ramw[a][0] | ramw[a][1]))
for a in keys:
    if obj and a - obj[-1][1] <= 8 and (len(sig(a) & obj[-1][2]) >= 1): obj[-1][1] = a; obj[-1][2] |= sig(a); obj[-1][3] |= ramw[a][1]; obj[-1][4] |= ramw[a][0]
    else: obj.append([a, a, set(sig(a)), set(ramw[a][1]), set(ramw[a][0])])
tot = collections.Counter()
with open(f"{Z}/ram_{dev}.csv", "w", newline="") as f:
    w = csv.writer(f); w.writerow(("first", "last", "owner", "writers", "readers", "writer_contexts"))
    for a, e, _, wr, rd in obj:
        who = {cl(x) for x in wr}
        o = "both" if len(who) == 2 else next(iter(who)) if who else "read only: " + ",".join(sorted({cl(x) for x in rd}))
        tot[o] += 1
        ctx = sorted({c for x in wr for c in cls[x]["contexts"].split()})
        w.writerow((f"{a:#010x}", f"{e:#010x}", o, "; ".join(lab(x) for x in sorted(wr)[:6]) + (f" +{len(wr) - 6}" if len(wr) > 6 else ""), "; ".join(lab(x) for x in sorted(rd)[:6]) + (f" +{len(rd) - 6}" if len(rd) > 6 else ""), " ".join(ctx[:8])))
print(dev, f"{len(wires)} wired registers, {sum(len(s) for s in en.values())} switch sites;", f"{len(obj)} RAM objects from {len(keys)} words:", dict(tot))
