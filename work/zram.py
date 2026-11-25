#!/usr/bin/env python3
"""zram.py -- the whole RAM a stock image uses, accounted for (plan/25 0.2). Writes out/analysis/zmap/rammap_<dev>.csv.    zram.py mouse|dongle
Sections from the image's own start-up code (z_data_copy, z_bss_zero, vector table, stacks). Inside .data / .bss / .noinit every address the code or the data
refers to starts an object (it ends at the next one); its owner = the functions that load it. What no code refers to is listed as unreferenced, with its size."""
import bisect, collections, csv, os, re, struct, sys
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); Z = os.path.join(ROOT, "out", "analysis", "zmap")
sys.path[:0] = [HERE, os.path.join(ROOT, "out"), ROOT]
import ko1_flash, stockdiff, zmatch  # noqa: E402
dev = sys.argv[1]; fl, ram, n = stockdiff.IMG[dev]
base, buf = ko1_flash.load_hex(os.path.join(ROOT, "official-firmware", f"54H_{dev}_Cpurad_App_v01.09.02.05.hex"))[:2]; buf = bytes(buf); end = base + len(buf)
L = {"mouse": dict(code=(0x23000C58, 0x23003820), data=(0x23003820, 0x23005E68, 0x0E08967C), bss=(0x23005E70, 0x2300BD30)),
     "dongle": dict(code=(0x230007A0, 0x230026E0), data=(0x230026E0, 0x230042D8, 0x0E0C63FC), bss=(0x230042E0, 0x23008438))}[dev]
W = lambda a: struct.unpack_from("<I", buf, a - base)[0] if base <= a <= end - 4 else None
cls = {int(r["addr"], 16): r for r in csv.DictReader(open(f"{Z}/class_{dev}.csv"))}; starts = sorted(cls)
fn = lambda a: starts[bisect.bisect_right(starts, a) - 1]
VENDOR = ("in_c", "read", "noted", "unread", "position", "data")
def lab(a): r = cls[a]; return r["name"].split("|")[0] if r["class"] == "named" else f"vendor {r['name'] or ''} {a:#x}".replace("  ", " ")
loads, hi = collections.defaultdict(set), {}
for a, sz, mn, op in zmatch.disasm(zmatch.md(), buf, base):
    v, q = None, re.search(r"\[pc, #(0x[0-9a-f]+|\d+)\]", op)
    if q and mn.startswith("ldr"): v = W(((a + 4) & ~3) + int(q[1], 0))
    elif mn == "movw": hi = {k: x for k, x in hi.items() if a - x[1] < 12}; hi[op.split(",")[0]] = (int(op.split("#")[1], 0), a)
    elif mn == "movt" and op.split(",")[0] in hi and a - hi[op.split(",")[0]][1] < 12: v = int(op.split("#")[1], 0) << 16 | hi[op.split(",")[0]][0]
    if v is not None: loads[v & ~1 if L["code"][0] <= v < L["code"][1] else v].add(fn(a))
top = 0x23040000
RO = {"mouse": (0x0E085000, 0x0E086AB4), "dongle": (0x0E0C3080, 0x0E0C44BC)}[dev]; DF = (L["data"][2], L["data"][2] + L["data"][1] - L["data"][0])      # constants; .data's flash image
ptr = collections.defaultdict(set)                         # pointers in constants and .data
lit = set()
for a in [*range(*RO, 4), *range(*DF, 4)]:
    v = W(a)
    if 0x23000800 <= v < top and not v & 3 and cls[fn(a)]["class"] in ("data", "position", "unread", "noted", "named"): ptr[v].add(a)
END = max([v for v in loads if 0x23000000 <= v < 0x23024000 and not v & 3] + [v for v in ptr if v < 0x23024000])
rows = []
add = lambda lo, hi, kind, own: rows.append((lo, hi, kind, own))
th = [r for r in csv.DictReader(open(f"{Z}/threads_{dev}.csv")) if int(r["stack_size"], 0)]
stacks = {int(r["stack"], 16): (int(r["stack_size"], 0), r["name"] or "unnamed (work queue)") for r in th}
stacks.update({"mouse": {0x23017840 - 0x800: (0x800, "start-up"), }, "dongle": {}}[dev]) if 0 else None
first = min(v for v in loads if 0x23000000 <= v < top)
add(0x23000000, L["code"][0], "below the RAM code", "")
add(*L["code"], "code", "RAM code: " + f"{sum(1 for a in starts if fl <= a < fl + L['code'][1] - L['code'][0])} functions (copied by z_data_copy)")
loadsf = {v: x for v, x in loads.items() if RO[0] <= v < RO[1]}
loads = collections.defaultdict(set, {v: x for v, x in loads.items() if 0x230007A0 <= v})
obs = sorted({v for v in (set(loads) | set(ptr)) if 0x23000000 <= v <= END and not L["code"][0] <= v < L["code"][1]} | set(stacks) | {L["data"][0], L["bss"][0], L["bss"][1]})
out = []
for i, o in enumerate(obs):
    e = obs[i + 1] if i + 1 < len(obs) else o + 4
    if o < L["code"][0] < e: e = L["code"][0]
    sec = "code" if L["code"][0] <= o < L["code"][1] else "below" if o < L["code"][0] else "data" if o < L["data"][1] else "bss" if o < L["bss"][1] else "noinit"
    if o in stacks:
        sz = stacks[o][0]; e = max(e, o + sz) if not any(o < x < o + sz for x in obs) else e
        out.append((o, min(e, o + sz), sec, "thread stack", stacks[o][1]));
        if e > o + sz: out.append((o + sz, e, sec, "gap", ""))
        continue
    in_stack = [s for s, (z, nm) in stacks.items() if s < o < s + z]
    if in_stack: out.append((o, e, sec, "thread stack", stacks[in_stack[0]][1])); continue
    us = loads.get(o, set()); why = "loaded by"
    if not us:
        us = {fn(h) for h in ptr.get(o, ()) if base <= h < end and cls[fn(h)]["class"] != "data"}; why = "pointed to from"
        hold = [h for h in ptr.get(o, ())]
        if hold: out.append((o, e, sec, "object", "pointed to by constants / objects at " + ", ".join(f"{h:#x}" for h in hold[:4]))); continue
    v = sorted(lab(x) for x in us)
    zeph = [x for x in v if not x.startswith("vendor")]
    kind = "Zephyr / nrfx" if v and len(zeph) == len(v) else "shared" if zeph else "vendor" if v else "section start"
    out.append((o, e, sec, kind, "; ".join(v[:6]) + (f" +{len(v) - 6}" if len(v) > 6 else "")))
SPECIAL = {"mouse": {0x23017040: "interrupt stack top half / start-up psp (z_interrupt_stacks)", 0x23017840: "interrupt stack", 0x23018780: "main stack / interrupt stack (msp at reset)", 0x23010140: "button work queue stack (f0E069798)"}, "dongle": {0x23012740: "start-up psp (z_interrupt_stacks)", 0x23012F40: "interrupt stack", 0x23013E80: "main stack (msp at reset)"}}[dev]
devs = {}
for r in csv.DictReader(open(f"{Z}/devices_{dev}.csv")):
    if r["kind"] == "device":
        a = int(r["address"], 16)
        for k in range(0, 40, 4): devs.setdefault(a + k, r["name"])
obj_at = lambda a: next((o for o in out if o[0] <= a < o[1]), None)
def resolve(o, depth=0):
    """Who a pointed-to object belongs to: the holder's own owner (a device, the functions that load the holder, or the holder's holder)."""
    if depth > 5: return ""
    for h in sorted(ptr.get(o, ())):
        if h in devs: return f"device {devs[h]}"
        if DF[0] <= h < DF[1]:                             # a holder in .data
            w = obj_at(h - DF[0] + L["data"][0])
            if w and w[3] in ("vendor", "Zephyr / nrfx", "shared"): return f"through {w[0]:#x}: {w[4]}"
            if w and (x := resolve(w[0], depth + 1)): return x
        else:                                              # a constant: whoever loads the constant it lies in
            c = sorted(v for v in loadsf if v <= h and h - v < 0x80)
            if c: return f"constant {c[-1]:#x}: " + "; ".join(sorted(lab(x) for x in loadsf[c[-1]])[:4])
            hh = sorted(v for v in RP if v <= h and h - v < 0x80)
            if hh:
                k = sorted(RP[hh[-1]])[0]
                if k in devs: return f"device {devs[k]} (its config / data)"
                w = obj_at(k - DF[0] + L["data"][0]) if DF[0] <= k < DF[1] else None
                return f"constant {hh[-1]:#x} held by {k:#x}" + (f": {w[4]}" if w else "")
    return ""
RP = collections.defaultdict(set)
for a in [*range(*RO, 4), *range(*DF, 4)]:
    if RO[0] <= W(a) < RO[1]: RP[W(a)].add(a)
res = []
for o in out:
    k, own = o[3], o[4]
    if o[0] in SPECIAL: k, own = "stack", SPECIAL[o[0]]
    elif k == "object":
        x = resolve(o[0]); k, own = ("Zephyr / nrfx" if x and "vendor" not in x else "vendor" if x else "unknown"), x or own
    elif k == "section start": k = "unknown"
    res.append((*o[:3], k, own))
for i, o in enumerate(res):                                # list heads that point to themselves: part of the object before; else the .data object that holds the pointer
    if o[3] != "unknown": continue
    hs = [h - DF[0] + L["data"][0] for h in ptr.get(o[0], ()) if DF[0] <= h < DF[1]]
    if hs and all(o[0] <= h < o[1] for h in hs) or any(o[0] <= h < o[1] for h in hs):
        j = i - 1
        while j >= 0 and res[j][3] == "unknown": j -= 1
        res[i] = (*o[:3], res[j][3], f"list head (points to itself), part of the .data object behind {res[j][0]:#x}: {res[j][4]}")
    elif hs:
        w = next((x for x in res if x[0] <= hs[0] < x[1]), None)
        if w: res[i] = (*o[:3], w[3] if w[3] != "unknown" else "Zephyr / nrfx", f"buffer of the .data object at {hs[0]:#x} ({w[4]})")
out = res
with open(f"{Z}/rammap_{dev}.csv", "w", newline="") as f:
    w = csv.writer(f); w.writerow(("first", "end", "bytes", "section", "kind", "owner"))
    w.writerow((f"{L['code'][0]:#x}", f"{L['code'][1]:#x}", L['code'][1] - L['code'][0], "code", "RAM code", rows[1][3]))
    for o in out: w.writerow((f"{o[0]:#x}", f"{o[1]:#x}", o[1] - o[0], *o[2:]))
t = collections.Counter()
for o in out: t[o[2], o[3]] += o[1] - o[0]
print(dev, f"RAM code {L['code'][1] - L['code'][0]}; first {obs[0]:#x}, end {END:#x}; objects {len(out)}"); tot = collections.Counter()
for (a, b), v in sorted(t.items()): tot[b] += v
print("  bytes:", dict(tot)); print("  unknown:", [(f"{o[0]:#x}", o[1] - o[0], o[4][:60]) for o in out if o[3] == "unknown"])
