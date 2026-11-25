#!/usr/bin/env python3
"""zthreads.py -- every thread of a stock image: entry, priority, stack, name, from the calls to k_thread_create / k_thread_name_set (values followed in a
straight line before the call), and the subsystem of each vendor function = the threads / interrupts that reach it.   zthreads.py mouse|dongle
Writes out/analysis/zmap/threads_<dev>.csv and subsystem_<dev>.csv."""
import bisect, collections, csv, os, re, struct, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); Z = os.path.join(ROOT, "out", "analysis", "zmap")
sys.path[:0] = [HERE, os.path.join(ROOT, "out"), ROOT]
import fwir, ko1_flash, stockdiff, zmatch  # noqa: E402
dev = sys.argv[1]; fl, ram, n = stockdiff.IMG[dev]
img = os.path.join(ROOT, "official-firmware", f"54H_{dev}_Cpurad_App_v01.09.02.05.hex")
base, buf = ko1_flash.load_hex(img)[:2]; buf = bytes(buf)
W = lambda a: struct.unpack_from("<I", buf, a - base)[0] if base <= a <= base + len(buf) - 4 else None
def cstr(a):
    if not a or not base <= a < base + len(buf): return None
    e = buf.find(b"\0", a - base); s = buf[a - base:e]
    return s.decode() if 2 < len(s) < 40 and all(32 <= c < 127 for c in s) else None
names = {int(r["stock_addr"], 16): r["name"].split("|")[0] for r in csv.DictReader(open(f"{Z}/names_{dev}.csv"))}
cre = [a for a, x in names.items() if x == "z_impl_k_thread_create"]; nset = [a for a, x in names.items() if x == "z_impl_k_thread_name_set"]
ins = zmatch.disasm(zmatch.md(), buf, base)
# a small forward value tracker: registers and stack words, constants only, reset at branch targets is not needed for these set-up sequences
thr, reg, stk, last = [], {}, {}, None
lit = lambda a, off: W(((a + 4) & ~3) + off)
sites = []
for a, sz, mn, op in ins:
    m = re.match(r"(r\d+|sb|sl|fp|ip|lr), \[pc, #(0x[0-9a-f]+|\d+)\]$", op)
    if "!" in op: continue                                 # (pre-indexed: not a set-up store)
    x = [y.strip() for y in op.replace("[", "").replace("]", "").split(",")]
    if mn.startswith("ldr") and m: reg[m[1]] = lit(a, int(m[2], 0))
    elif mn in ("movs", "mov.w", "movw", "mov") and len(x) == 2: reg[x[0]] = int(x[1][1:], 0) if x[1].startswith("#") else reg.get(x[1])
    elif mn == "mvn" and len(x) == 2 and x[1].startswith("#"): reg[x[0]] = ~int(x[1][1:], 0) & 0xFFFFFFFF
    elif mn in ("str", "str.w") and len(x) >= 2 and x[1] == "sp": stk[int(x[2][1:], 0) if len(x) > 2 else 0] = reg.get(x[0])
    elif mn in ("strd",) and len(x) >= 3 and x[2] == "sp":
        o = int(x[3][1:], 0) if len(x) > 3 else 0; stk[o], stk[o + 4] = reg.get(x[0]), reg.get(x[1])
    elif mn in ("bl",) and op.startswith("#"):
        t = int(op[1:], 16)
        if t in cre:
            e = reg.get("r3"); last = dict(site=a, thread=reg.get("r0"), stack=reg.get("r1"), size=reg.get("r2"), entry=e, prio=stk.get(12), name=None); thr.append(last)
        elif last and not last["name"] and a - last["site"] < 0x30 and cstr(reg.get("r1")): last["name"] = cstr(reg.get("r1"))      # (k_thread_name_set(thread, name) follows)
        for k in ("r0", "r1", "r2", "r3", "ip"): reg.pop(k, None)
    elif x and mn not in ("cmp", "tst", "push", "b", "beq", "bne", "cbz", "cbnz", "nop", "str", "strb", "strh") and re.match(r"^(r\d+|sb|sl|fp|ip)$", x[0]): reg.pop(x[0], None)
canon = lambda a: a - ram + fl if a is not None and ram <= a < ram + n else a
sg = lambda v: None if v is None else v - (1 << 32) if v >> 31 else v
with open(f"{Z}/threads_{dev}.csv", "w", newline="") as f:
    w = csv.writer(f); w.writerow(("entry", "name", "priority", "stack", "stack_size", "created_at"))
    for t in thr: w.writerow((hex(canon((t["entry"] or 0) & ~1)), t["name"] or "", sg(t["prio"]), hex(t["stack"] or 0), hex(t["size"] or 0), hex(t["site"])))
print(dev, len(thr), "thread creations")
for t in thr: print("  ", hex(canon((t["entry"] or 0) & ~1)), repr(t["name"]), "prio", sg(t["prio"]), "stack", hex(t["size"] or 0))
# ---- subsystems: lift with these threads as roots
sym = os.path.join(HERE, "fwir_symbols_mouse.txt" if dev == "mouse" else "fwir_symbols_dongle_rad.txt")
own = open(sym).read(); have = set(re.findall(r"^(?:fn|isr|thread)\s+([0-9a-f]{8})", own, re.M)); used, ex = set(re.findall(r"^(?:fn|isr|thread)\s+[0-9a-f]{8}\s+(\S+)", own, re.M)), []
def add(kind, a, nm):
    nm = re.sub(r"\W+", "_", nm)
    if f"{a:08x}" in have: return
    have.add(f"{a:08x}")
    while nm in used: nm += "_"
    used.add(nm); ex.append(f"{kind} {a:08x} {nm}")
for t in thr:
    e = canon((t["entry"] or 0) & ~1)
    if e and base <= e < base + len(buf): add("thread", e, "T_" + (t["name"] or f"thread_{e:08x}").replace(" Thread", "").replace(" process", "").strip())
for a, x in names.items():
    if x == "bg_thread_main": add("thread", a, "main_thread")       # kernel start-up and the application's main()
# functions only held in data (init tables, driver APIs, callbacks): each a root of its own kind
import zfuncs  # noqa: E402
called_, pointed_, _t = zfuncs.starts(ins, base, buf, lambda t: canon(t))
for a in sorted(pointed_):
    if a not in names and base <= a < base + len(buf): add("thread", a, f"ptr_{a:08x}")
for a, x in names.items(): add("fn", a, x)
with tempfile.TemporaryDirectory() as td:
    open(f"{td}/s", "w").write(own + "\n" + "\n".join(ex) + "\n")
    subprocess.run([sys.executable, f"{HERE}/fwir.py", "build", img, "-o", f"{td}/i", "--symbols", f"{td}/s", *(["--ram-block", f"{fl:#x}:{ram:#x}:{n:#x}"] if dev == "dongle" else [])], check=True, stdout=subprocess.DEVNULL)
    ir = fwir.IR(f"{td}/i")
cls = {int(r["addr"], 16): r for r in csv.DictReader(open(f"{Z}/class_{dev}.csv"))}; starts = sorted(cls)
ctx, calls, strs = collections.defaultdict(set), collections.defaultdict(set), collections.defaultdict(set)
for a, r in ir.f.items():
    i = bisect.bisect_right(starts, canon(a)) - 1
    if i < 0: continue
    s = starts[i]; ctx[s] |= set(r["c"])
    for b in r["b"]:
        for o in b[4]:
            m = re.match(r"(?:call|tail) (\w+)", o)
            if m and not re.match(r"f[0-9a-f]{8}$", m[1]): calls[s].add(m[1])
rows, tot = [], collections.Counter(); todo = [s for s in starts if cls[s]["class"] in ("noted", "unread")]
for s in todo:
    c = ctx[s]
    if len(c) > 1: c = {x for x in c if ":ptr_" not in x} or c            # (a thread or interrupt says more than a pointer)
    sub = "not reached" if not c else "through a pointer" if all(":ptr_" in x for x in c) else next(iter(c)) if len(c) == 1 else f"shared by {len(c)}" if len(c) > 3 else " + ".join(sorted(c))
    rows.append((f"{s:#010x}", cls[s]["code_bytes"], cls[s]["class"], sub, " ".join(sorted(calls[s])[:8]), cls[s]["peripherals"], cls[s]["first_note"])); tot[sub] += int(cls[s]["code_bytes"])
with open(f"{Z}/subsystem_{dev}.csv", "w", newline="") as f:
    w = csv.writer(f); w.writerow(("addr", "code_bytes", "class", "subsystem", "named_calls", "peripherals", "first_note")); w.writerows(sorted(rows, key=lambda r: (r[3], -int(r[1]))))
s_ = sum(tot.values()); print("vendor not read:", s_, "B;", [(k, v) for k, v in tot.most_common(18)])
