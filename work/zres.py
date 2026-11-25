#!/usr/bin/env python3
"""zres.py -- resource map of a stock image in named terms (plan/24 step 0): interrupts, peripheral registers, RAM, with who touches them.

Lifts the image with fwir (the project's symbol file plus the Zephyr names of out/analysis/zmap/names_<dev>.csv and the software ISR table's
handlers as interrupt roots) and prints, as Markdown: every interrupt (handler, priority, hardware level, connect site), every peripheral
register the code touches (read / write, functions, contexts), the RAM words written by vendor code from more than one context, and which of
our modules name the peripheral. Static: accesses through driver objects (Zephyr drivers with a config pointer) are not resolved and do not
appear; the IRQ table and the named functions show those owners instead.
    zres.py mouse|dongle [--out MD]
"""
import argparse, collections, csv, glob, os, re, struct, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, ROOT]
import fwir, ko1_flash  # noqa: E402

PER = {0x53022: "DPPIC020", 0x53024: "IPCT (radio)", 0x53025: "EGU020", 0x53028: "TIMER020", 0x53029: "TIMER021", 0x5302A: "TIMER022", 0x5302C: "RADIO",
       0x53012: "0x53012000", 0x53013: "0x53013000 (wdt010)", 0x53023: "PPIB020", 0x5F921: "IPCT130", 0x5F922: "DPPIC130", 0x5F934: "GPIOTE130",
       0x5F938: "GPIO P0/P1/P2/P6", 0x5F939: "GPIO P9", 0x5F982: "SAADC", 0x5F984: "TEMP", 0x5F991: "DPPIC132", 0x5F99C: "GRTC", 0x5F9A2: "TIMER130",
       0x5F9A3: "TIMER131", 0x5F9A4: "PWM130", 0x5F9A5: "SPI130", 0x5F9A6: "SPI131", 0x5F9C6: "UARTE135", 0x5F8C8: "VEVIF / bellboard", 0x5F086: "USBHS",
       0x5F9B2: "TIMER132", 0x5F8E2: "0x5F8E2000", 0x5F9B5: "SPI132", 0x5F9B6: "SPI133", 0x5F9C5: "SPI134", 0x5F9D5: "SPI136"}

SHIM = {"mouse": 0x0E0822A0, "dongle": 0x0E0C2326}         # nrfx_isr: `bx r0`, the argument is the handler


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("dev", choices=("mouse", "dongle")); ap.add_argument("--out"); a = ap.parse_args()
    img = os.path.join(ROOT, "official-firmware", f"54H_{a.dev}_Cpurad_App_v01.09.02.05.hex")
    sym = os.path.join(HERE, "fwir_symbols_mouse.txt" if a.dev == "mouse" else "fwir_symbols_dongle_rad.txt")
    ram = (0x0E086AB4, 0x23000C58, 0x2BCC) if a.dev == "mouse" else (0x0E0C44BC, 0x230007A0, 0x3B48)
    canon = lambda x: x - ram[1] + ram[0] if ram[1] <= x < ram[1] + ram[2] else x
    names = {int(r["stock_addr"], 16): (r["name"].split("|")[0], r["match"]) for r in
             csv.DictReader(open(os.path.join(ROOT, "out", "analysis", "zmap", f"names_{a.dev}.csv")))}
    base, buf = ko1_flash.load_hex(img)[:2]; buf = bytes(buf); end = base + len(buf)
    word = lambda x: struct.unpack_from("<I", buf, x - base)[0]
    # software ISR table: 471 (arg, isr) pairs; USBHS is IRQ 134
    usb = next(x for x, n in names.items() if n[0] == "udc_dwc2_isr_handler") | 1
    cand = [x for x in range(base, end - 471 * 8, 4) if word(x + 134 * 8 + 4) == usb]
    def score(t):
        return collections.Counter(word(t + 8 * k + 4) for k in range(471)).most_common(1)[0][1]
    table = max(cand, key=score)
    spur = collections.Counter(word(table + 8 * k + 4) for k in range(471)).most_common(1)[0][0]
    sw = {k: (word(table + 8 * k + 4) & ~1, word(table + 8 * k)) for k in range(471) if word(table + 8 * k + 4) != spur}
    common = collections.Counter(word(base + 4 * k) for k in range(16, 487)).most_common(1)[0][0]
    direct = {k - 16: word(base + 4 * k) & ~1 for k in range(16, 487) if word(base + 4 * k) != common and word(base + 4 * k) & 1
              and (base <= word(base + 4 * k) < end or ram[1] <= word(base + 4 * k) < ram[1] + ram[2])}
    own = open(sym).read()
    have = {int(m, 16) for m in re.findall(r"^(?:fn|isr|thread)\s+([0-9a-fA-F]{8})", own, re.M)}
    extra, used = [], set(re.findall(r"^(?:fn|isr|thread)\s+[0-9a-f]{8}\s+(\S+)", own, re.M))
    isr_at = {h: k for k, (h, _) in sw.items()}
    for x, (n, _) in names.items():
        n = re.sub(r"\W", "_", n)
        if x in have:
            continue
        while n in used:
            n += "_"
        used.add(n)
        extra.append(f"{'isr' if x in isr_at else 'fn'} {x:08x} {n}")
    with tempfile.TemporaryDirectory() as t:
        sp, ip = os.path.join(t, "s.txt"), os.path.join(t, "x.fwir")
        open(sp, "w").write(own + "\n" + "\n".join(extra) + "\n")
        cmd = [sys.executable, os.path.join(HERE, "fwir.py"), "build", img, "-o", ip, "--symbols", sp]
        if a.dev == "dongle":
            cmd += ["--ram-block", "0x0E0C44BC:0x230007A0:0x3B48"]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL)
        ir = fwir.IR(ip)
        irqs = subprocess.run([sys.executable, os.path.join(HERE, "fwir_analyze.py"), "irqs", "--ir", ip], capture_output=True, text=True).stdout
    level = {int(m[1]): m for m in re.finditer(r"^irq\s+(\d+)\s+(.*?)\s+handlers\s+(.*?)\s+\(set at (.*?)\)", irqs, re.M)}

    def owner(f):
        return "Zephyr" if canon(f) in names or canon(f) == SHIM[a.dev] else "vendor"
    def label(f):
        n = ir.name(f)
        return f"{n} ({canon(f):#010x})" if not re.match(r"f[0-9a-f]{8}$", n) else f"{canon(f):#010x}"
    mods = {}
    for p in glob.glob(os.path.join(ROOT, "out", "*_patch.py")) + glob.glob(os.path.join(ROOT, "fw", "*", "*.[ch]")):
        for m in re.finditer(r"0x(5[0-9A-Fa-f]{7})\b", open(p, errors="ignore").read()):
            mods.setdefault(int(m[1], 16) >> 12, set()).add(os.path.basename(p))
    regs = collections.defaultdict(lambda: collections.defaultdict(lambda: {"r": set(), "w": set()}))
    pname = {v: k for k, v in fwir.PERIPH_NAMES.items()}
    ramw = collections.defaultdict(lambda: {"r": set(), "w": set()})
    varname = {n: int(x, 16) for x, n in re.findall(r"^var ([0-9a-f]{8}) (\S+)", own, re.M)}
    for k, n in re.findall(r"^periph ([0-9a-f]{8}) (\S+)", own, re.M):
        pname[n] = int(k, 16)
    for f in ir.f:
        for b in ir.f[f]["b"]:
            for o in b[4]:
                m = re.match(r"([rw]) ([^=\s]+)", o)
                if not m:
                    continue
                e = re.sub(r"\.[bhd]$", "", m[2])
                e = re.sub(r"^P(5[0-9a-f]{7})", r"0x\1", e)
                e = re.sub(r"^@([0-9a-f]{8})", r"0x\1", e)
                q = re.match(r"^([A-Za-z_][\w.]*|0x[0-9a-f]+)(?:\+(0x[0-9a-f]+|\d+))?$", e)
                if not q:
                    continue
                at = pname.get(q[1]) or varname.get(q[1]) or (int(q[1], 16) if q[1].startswith("0x") else None)
                if at is None:
                    continue
                at += int(q[2], 0) if q[2] else 0
                if 0x50000000 <= at < 0x60000000:
                    regs[at >> 12][at & 0xFFF][m[1]].add(f)
                elif 0x23000000 <= at < 0x23040000:
                    ramw[at][m[1]].add(f)
    L = [f"# Resource map, stock {a.dev} radio core, in named terms (generated by work/zres.py)", "",
         "Static accesses only (constants resolved by fwir): a register reached through a driver object (Zephyr drivers: GPIOTE, GRTC, SAADC, USBHS,",
         "UARTE, bellboard) is not listed under its peripheral; its owner is the named interrupt handler below. Names: `names_" + a.dev + ".csv`.",
         "Owner `Zephyr` = matched to the reference build, `vendor` = not matched (so it can still be an unmatched Zephyr function).", "",
         f"## Interrupts (software ISR table at {table:#010x}; `direct` = own vector entry)", "",
         "| IRQ | handler | name / context | owner | Zephyr prio, flags -> hardware level (connect site) |", "|---|---|---|---|---|"]
    for k in sorted(set(sw) | set(direct) | set(level)):
        lv = f"{level[k][2]} ({level[k][4]})" if k in level else "-"
        for kind, h, arg in ([("direct", direct[k], None)] if k in direct else []) + ([("table", *sw[k])] if k in sw else []) or [("run time", None, None)]:
            if h is None:
                L.append(f"| {k} | set at run time | {level[k][3]} | vendor (H) | {lv} |"); continue
            dead = " **never runs: the direct vector entry is taken**" if kind == "table" and k in direct else ""
            nm = names.get(canon(h), ("",))[0] or next((ir.name(x) for x in ir.f if canon(x) == canon(h)), "")
            tgt = canon(arg & ~1) if arg and arg & 1 and (base <= arg < end) else None
            via = f" -> {names[tgt][0]} ({tgt:#010x})" if tgt in names else f" -> {tgt:#010x}" if tgt else ""
            L.append(f"| {k} | {canon(h):#010x} ({kind}){via} | {nm}{dead} | {owner(h)} | {lv} |")
    L += ["", "## Peripherals", ""]
    for pg in sorted(regs):
        users = sorted({f for r in regs[pg].values() for s in r.values() for f in s})
        cx = collections.Counter(c for f in users for c in ir.f[f]["c"])
        L.append(f"### {PER.get(pg, hex(pg << 12))} `{pg << 12:#010x}`")
        L.append("")
        L.append(f"Functions: {sum(owner(f) == 'vendor' for f in users)} vendor, {sum(owner(f) == 'Zephyr' for f in users)} Zephyr. Contexts: " +
                 (", ".join(c for c, _ in cx.most_common(10)) or "not resolved") + ". Our modules naming it: " + (", ".join(sorted(mods.get(pg, ()))) or "none") + ".")
        L += ["", "| reg | written by | read by |", "|---|---|---|"]
        for off in sorted(regs[pg]):
            fm = lambda s: ", ".join(label(f) for f in sorted(s)[:6]) + (f" +{len(s) - 6}" if len(s) > 6 else "")
            L.append(f"| +{off:#x} | {fm(regs[pg][off]['w'])} | {fm(regs[pg][off]['r'])} |")
        L.append("")
    # every function that materialises a peripheral address (literal pool or movw / movt), resolved or not
    import bisect, zmatch
    ins = zmatch.disasm(zmatch.md(), buf, base)
    fl = list(csv.DictReader(open(os.path.join(ROOT, "out", "analysis", "zmap", f"functions_{a.dev}.csv"))))
    st = [int(r["addr"], 16) for r in fl]
    lit, hi = collections.defaultdict(set), {}
    for x, sz, mn, op in ins:
        v, q = None, re.search(r"\[pc, #(0x[0-9a-f]+|\d+)\]", op)
        if q and mn.startswith("ldr"):
            t = ((x + 4) & ~3) + int(q[1], 0)
            v = word(t) if base <= t <= end - 4 else None
        elif mn == "movw":
            hi[op.split(",")[0]] = int(op.split("#")[1], 0)
        elif mn == "movt" and op.split(",")[0] in hi:
            v = int(op.split("#")[1], 0) << 16 | hi[op.split(",")[0]]
        if v and (v >> 12) in PER:
            lit[v >> 12].add(st[bisect.bisect_right(st, x) - 1])
    L += ["## Functions that load a peripheral's address (every one, whether or not the access itself is resolved)", "",
          "| peripheral | vendor functions | Zephyr functions | our modules |", "|---|---|---|---|"]
    zn = lambda f: f"{names[f][0]} ({f:#010x})"
    for pg in sorted(lit):
        L.append(f"| {PER[pg]} `{pg << 12:#010x}` | " + (", ".join(f"{f:#010x}" for f in sorted(lit[pg]) if f not in names) or "-") + " | " +
                 (", ".join(zn(f) for f in sorted(lit[pg]) if f in names) or "-") + " | " + (", ".join(sorted(mods.get(pg, ()))) or "-") + " |")
    L += ["", "## RAM words written by vendor code from two or more contexts", "", "| address | written by | contexts of the writers |", "|---|---|---|"]
    for at in sorted(ramw):
        ws = {f for f in ramw[at]["w"] if owner(f) == "vendor"}
        cs = {c for f in ws for c in ir.f[f]["c"]}
        if len(ws) > 1 and len(cs) > 1:
            L.append(f"| {at:#010x} | " + ", ".join(label(f) for f in sorted(ws)[:5]) + (f" +{len(ws) - 5}" if len(ws) > 5 else "") + " | " + ", ".join(sorted(cs)[:6]) + (f" +{len(cs) - 6}" if len(cs) > 6 else "") + " |")
    txt = "\n".join(L) + "\n"
    if a.out:
        open(a.out, "w").write(txt)
    print(f"{a.dev}: {len(sw)} table + {len(direct)} direct interrupts, {len(regs)} peripherals, {sum(len(r) for r in regs.values())} registers, {len(ramw)} RAM words; unnamed peripherals: {[hex(p << 12) for p in regs if p not in PER]}")


if __name__ == "__main__":
    main()
