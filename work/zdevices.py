#!/usr/bin/env python3
"""zdevices.py -- the accesses through driver objects (plan/25 0.1): every Zephyr device of a stock image and every nrfx / vendor object that holds a
peripheral's address. Writes out/analysis/zmap/devices_<dev>.csv.    zdevices.py mouse|dongle
Device: {name, config, api, state, data, ...} in flash, name = a known string. Objects: every data word (flash constants, .data image) that is a peripheral
base + the functions that load the object's address (or a neighbour within 0x40 of it): those reach the peripheral through it."""
import bisect, collections, csv, os, re, struct, sys
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); Z = os.path.join(ROOT, "out", "analysis", "zmap")
sys.path[:0] = [HERE, os.path.join(ROOT, "out"), ROOT]
import ko1_flash, stockdiff, zmatch, zres  # noqa: E402
# vendor (and NCS sample) functions read 2026-11-25 because they touch a peripheral and had no name
HAND = {"mouse": {0x0E0693C0: "wheel/encoder one-shot ISR (TIMER132 compare 1, IRQ 434 -> RAM 0x230014C8)", 0x0E0693F4: "TIMER132 + GPIOTE out task set-up (200 us one-shot, CC2 -> pin task by DPPI)", 0x0E0694B4: "TIMER132 off", 0x0E069568: "TIMER132 chain released (pins disabled)", 0x0E0696B0: "TIMER132 chain released (pins low)",
    0x0E06AD34: "EGU020 TRIGGER 0", 0x0E06AD40: "EGU020 TRIGGER 1", 0x0E06AD4C: "EGU020 TRIGGER 2", 0x0E06AD58: "EGU020 TRIGGER 3", 0x0E06AD64: "EGU020 TRIGGER 4", 0x0E06BB0C: "SPI130 (sensor) set-up: pins, buffers, IRQ 421", 0x0E06CC64: "WDT010 set-up (1 s)", 0x0E06CC88: "WDT010 feed", 0x0E06CC9C: "WDT010 stop",
    0x0E071384: "radio test (NCS sample radio_test): radio handler", 0x0E071428: "radio test: sweep timer", 0x0E071488: "radio test: radio_config", 0x0E0715B4: "radio test: test packet", 0x0E071754: "radio test: unmodulated carrier", 0x0E071848: "radio test: modulated carrier", 0x0E07194C: "radio test: start",
    0x0E071DD0: "constant latency request (LRCCONF 000 / 010 +0x40, counted)", 0x0E071E0C: "constant latency release (+0x44)", 0x0E0740E0: "SoC: local suspend to RAM entry (nrf54h power)", 0x0E076EC4: "Zephyr clock_control hsfll-local / LRCCONF010 set", 0x0E077000: "Zephyr hfxo request", 0x0E07703C: "Zephyr hfxo release"},
  "dongle": {0x0E0B1DB4: "main: work reschedule (WDT literal shared)", 0x0E0B1F74: "main: wait for the clock request, LRCCONF000 start", 0x0E0B1FC0: "WDT010 set-up (1 s)", 0x0E0B1FE4: "WDT010 stop", 0x0E0B20A0: "main: start-up, then WDT feed every 25000 ticks", 0x0E0B38A4: "radio test: work queue start", 0x0E0B3A1C: "radio test: radio handler",
    0x0E0B3AC0: "radio test: sweep timer", 0x0E0B3B20: "radio test: radio_config", 0x0E0B3C4C: "radio test: test packet", 0x0E0B3EE0: "radio test: modulated carrier", 0x0E0B3FE4: "radio test: start", 0x0E0B4510: "constant latency request", 0x0E0B454C: "constant latency release", 0x0E0B48B0: "EGU020 off", 0x0E0B4904: "link radio stop",
    0x0E0B8A84: "Zephyr hfxo request", 0x0E0B8AC0: "Zephyr hfxo release", 0x0E0C4D14: "DPPIC020 channels 0-2 off (RAM code)"}}
dev = sys.argv[1]; fl, ram, n = stockdiff.IMG[dev]
base, buf = ko1_flash.load_hex(os.path.join(ROOT, "official-firmware", f"54H_{dev}_Cpurad_App_v01.09.02.05.hex"))[:2]; buf = bytes(buf); end = base + len(buf)
W = lambda a: struct.unpack_from("<I", buf, a - base)[0] if base <= a <= end - 4 else None
def cstr(a):
    if a is None or not base <= a < end: return None
    e = buf.find(b"\0", a - base); s = buf[a - base:e]
    return s.decode() if 2 <= len(s) < 32 and all(33 <= c < 127 for c in s) else None
cls = {int(r["addr"], 16): r for r in csv.DictReader(open(f"{Z}/class_{dev}.csv"))}; starts = sorted(cls)
fn = lambda a: starts[bisect.bisect_right(starts, a) - 1]
lab = lambda a: f"{cls[a]['name'] or HAND[dev].get(a) or cls[a]['class']} ({a:#010x})"
PER = {**{k: v for k, v in zres.PER.items()}, 0x5F09B: "BELLBOARD / VEVIF", 0x5F09A: "mailbox", 0x5F099: "mailbox", 0x5F8C8: "mailbox VEVIF", 0x5301E: "LRCCONF / 0x5301E000", 0x5300E: "LRCCONF000", 0x5302E: "0x5302E000", 0x5300D: "HSFLL 0x5300D000", 0x53027: "GPIOTE / radio-domain 0x53027000", 0x53012: "cache / MCUCONF 0x53012000", 0x5F8E2: "TIMER120", 0x5F8E3: "TIMER121", 0x5302F: "0x5302F000",
       0x5F8E3: "0x5F8E3000", 0x5F8E6: "SPIS / 0x5F8E6000", 0x5F9B1: "DPPIC134", 0x5F9A1: "DPPIC133"}
isper = lambda v: v is not None and (v >> 12) in PER and v & 0xFFF in (0, 0x200, 0x400, 0x600, 0x800, 0xA00, 0xC00, 0xE00)
ins = zmatch.disasm(zmatch.md(), buf, base)
loads, hi = collections.defaultdict(set), {}
code = set()
for a, sz, mn, op in ins:
    v, q = None, re.search(r"\[pc, #(0x[0-9a-f]+|\d+)\]", op)
    if q and mn.startswith("ldr"): v = W(((a + 4) & ~3) + int(q[1], 0))
    elif mn == "movw": hi[op.split(",")[0]] = int(op.split("#")[1], 0)
    elif mn == "movt" and op.split(",")[0] in hi: v = int(op.split("#")[1], 0) << 16 | hi[op.split(",")[0]]
    if v is not None: loads[v].add(fn(a if not fl <= a < fl + n else a))
lits = {((a + 4) & ~3) + int(re.search(r"\[pc, #(0x[0-9a-f]+|\d+)\]", op)[1], 0) for a, sz, mn, op in ins if mn.startswith("ldr") and re.search(r"\[pc, #(0x[0-9a-f]+|\d+)\]", op)}
rows = []
marks = sorted({W(x) for x in range(base, end - 3, 4) if W(x) is not None and base <= W(x) < end and not W(x) & 3} | {v for v in loads if base <= v < end})
mram = sorted(v for v in loads if 0x23000000 <= v < 0x23040000)
def words(cfg): k = bisect.bisect_right(marks, cfg); return range(min(12, ((marks[k] if k < len(marks) else end) - cfg + 3) // 4))      # (up to the next object anything refers to)
# Zephyr devices: word0 = name string, word1 config, word2 api, word4 data; api's first word a function
for a in range(base, end - 28, 4):
    nm = cstr(W(a))
    if not nm or not (("@" in nm) or nm in ("hid_0", "hid_1", "hid_2", "lfclk", "hsfll120") or nm.startswith(("hid_dev", "pad-", "fast-", "slow-"))): continue
    cfg, api, st, data = W(a + 4), W(a + 8), W(a + 12), W(a + 16)
    if st is None or not (0x23000000 <= st < 0x23040000 or base <= st < end): continue
    pers = sorted({W(cfg + 4 * k) for k in words(cfg) if cfg <= end - 64 and isper(W(cfg + 4 * k))}) if cfg and base <= cfg < end else []
    fns = [W(api + 4 * k) & ~1 for k in words(api) if api and base <= api <= end - 64 and W(api + 4 * k) and W(api + 4 * k) & 1 and (W(api + 4 * k) & ~1) in cls] if api else []
    users = sorted(loads.get(a, set()))
    rows.append(("device", nm, f"{a:#010x}", ", ".join(f"{PER[p >> 12]} {p:#x}" for p in pers), "; ".join(lab(x) for x in fns[:8]), "; ".join(lab(x) for x in users[:8]) + (f" +{len(users) - 8}" if len(users) > 8 else "")))
# objects: peripheral addresses in data
dmap = {"mouse": (0x0E08967C, 0x23003820, 0x0E08967C + 0x2648), "dongle": (0x0E0C63FC, 0x230026E0, 0x0E0C63FC + 0x1BF8)}[dev]          # .data: flash, RAM, flash end (z_data_copy)
for a in range(base, end - 3, 4):
    v = W(a)
    if not isper(v) or a in lits: continue
    runa = a - dmap[0] + dmap[1] if dmap[0] <= a < dmap[2] else a
    us = set()
    if fl <= a < fl + n and runa == a: runa = a - fl + ram
    if runa != a and dev == "dongle" and fl <= a < fl + n or dev == "mouse" and fl <= a < fl + n:       # literal pool of RAM code
        rows.append(("literal", "", f"{runa:#010x}", f"{PER[v >> 12]} {v:#x}", "", lab(fn(a)))); continue
    m = marks if runa == a else mram
    k = bisect.bisect_right(m, runa)                       # the object it lies in: from the last address anything refers to, up to the next
    if k and runa - m[k - 1] < 0x80:
        o = m[k - 1]; us |= loads.get(o, set())
        ow = [r for r in rows if r[0] == "device" and (W(int(r[2], 16) + 4) == o or W(int(r[2], 16) + 4) is not None and o <= W(int(r[2], 16) + 4) <= runa)]
        if not us and ow: rows.append(("config of", ow[-1][1], f"{runa:#010x}", f"{PER[v >> 12]} {v:#x}", "", "")); continue
        if not us:
            ptrs = {W(x) for x in (o,)}
            hold = [x for x in range(base, end - 3, 4) if W(x) == o]
            for h in hold: us |= loads.get(h, set()) | {fn(h)}
    if cls[fn(a)]["class"] != "data" and fn(a) < a < fn(a) + int(cls[fn(a)]["code_bytes"] or 0): continue      # (an instruction pair)
    rows.append(("object", "", f"{runa:#010x}", f"{PER[v >> 12]} {v:#x}", "", "; ".join(lab(x) for x in sorted(us)[:8]) + (f" +{len(us) - 8}" if len(us) > 8 else "")))
with open(f"{Z}/devices_{dev}.csv", "w", newline="") as f:
    w = csv.writer(f); w.writerow(("kind", "name", "address", "peripherals", "api_functions", "used_by")); w.writerows(rows)
direct = collections.defaultdict(set)
for v, s in loads.items():
    if (v >> 12) in PER and 0x50000000 <= v < 0x60000000: direct[v >> 12] |= s
obj = collections.defaultdict(set)
for k, nm, a, p, api, us in rows:
    for x in re.findall(r"0x5[0-9a-f]{7}", p): obj[int(x, 16) >> 12] |= {nm or a} if (api or us) else set()
allp = sorted(set(direct) | {int(x, 16) >> 12 for r in rows for x in re.findall(r"0x5[0-9a-f]{7}", r[3])})
out = []
for p_ in allp:
    ob = sorted({r[1] or f"object {r[2]}" for r in rows if any(int(x, 16) >> 12 == p_ for x in re.findall(r"0x5[0-9a-f]{7}", r[3])) and r[0] in ("device", "config of", "object") and (r[1] or r[5])})
    via = sorted({int(x, 16) for r in rows if r[0] in ("object", "device") and any(int(y, 16) >> 12 == p_ for y in re.findall(r"0x5[0-9a-f]{7}", r[3])) for x in re.findall(r"\((0x[0-9a-f]+)\)", r[4] + r[5])} - direct[p_])
    out.append((f"{p_ << 12:#x}", PER[p_], "; ".join(ob), "; ".join(lab(x) for x in sorted(direct[p_])), "; ".join(lab(x) for x in via)))
with open(f"{Z}/owners_{dev}.csv", "w", newline="") as f:
    w = csv.writer(f); w.writerow(("base", "peripheral", "devices_objects", "direct", "through_objects")); w.writerows(out)
un = [o for o in out if not o[2] and not o[3]]
print(dev, {k: sum(r[0] == k for r in rows) for k in ("device", "object", "config of", "literal")}, "peripherals", len(out), "without owner", un, "| objects without a user:", [(r[2], r[3]) for r in rows if r[0] == "object" and not r[5]])
for o in out: print("  ", o[0], o[1], "|", o[2][:70], "| direct", o[3].count("(0x"), "through", o[4].count("(0x"), "unread direct:", [x for x in o[3].split("; ") if x.startswith("unread")][:6])
