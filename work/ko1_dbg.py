"""ko1_dbg.py -- the mouse's debug channel over USB / the receiver (plan/34; firmware: fw/mouse/settings_cmd.c dbg_peek, in every
source build from 2026-11-30). Read-only.

  peek ADDR [WORDS]       read words (hex address; up to 64 words), e.g.  peek 0xE000E400 8
  snap FILE               the boot-state snapshot: interrupt levels and enables, the five timers' set-up, DPPI channels and the
                          timers' / radio's DPPI links, the reset reason, the retained words, VTOR -> FILE (JSON)
  synth AMP SECONDS       synthetic motion: the decode's counts replaced by an octagon of amplitude AMP (1..16 counts per read;
                          the cursor circles in place) for about SECONDS (counted in reads, assuming 8000 reads/s); synth 0 0 stops
  link wireless|auto      motion over the radio with the cable in (the cable only powers and carries this channel), or back to auto;
                          the mouse switches at once (to the radio: by a soft reset of its own)
  crash [clear|test N]    the crash log (fw/mouse/fault.c, retained RAM: survives resets and the bootloader, not a power cut): the last
                          fault and the one before; clear erases it; test N plants a fault (2 UsageFault, 3 BusFault, 4 wild stack,
                          5 kernel panic): the mouse resets (two in a row, each within 5 s of boot: it goes to
                          the bootloader; `ko1_flash.py --yes exit-bl` brings it back)
  dump START END FILE     memory START..END -> FILE (.bin; unreadable words 0, listed in FILE.bad), resumable (FILE.part), then read
                          a second time and compared; e.g. the factory parts: dump 0x0E030000 0x0E067000 factory.bin
  diff FILE...            what differs between snapshots (e.g. after several boots): one line per register that is not the same

In diff, '-' = not in that snapshot (a DPPI link that is not set), 'err' = the read failed.\nAddresses are the running image's (the RAM of a source build is moved: a stock RAM address is not the same here; registers are).
"""
import argparse, json, os, struct, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, ROOT, os.path.join(ROOT, "out")]
REQ, REP, MARK = 13, 16, 0x44

IRQS = [37, 40, 44, 96, 105, 109, 134, 308, 386, 418, 420, 421, 434, 454]
TIMERS = {"TIMER020": 0x53028000, "TIMER021": 0x53029000, "TIMER022": 0x5302A000, "TIMER130": 0x5F9A2000, "TIMER131": 0x5F9A3000}
TREG = {"MODE": 0x504, "BITMODE": 0x508, "PRESCALER": 0x510, "SHORTS": 0x200, "INTEN": 0x300, "CC0": 0x540, "CC1": 0x544, "CC2": 0x548,
        "CC3": 0x54C, "CC4": 0x550, "CC5": 0x554}
LINKS = {"TIMER020": (0x53028000, 0x080, 0x180), "TIMER021": (0x53029000, 0x080, 0x180), "TIMER130": (0x5F9A2000, 0x080, 0x180),
         "RADIO": (0x5302C000, 0x100, 0x300)}
SINGLE = {"DPPIC020.CHEN": 0x53022500, "reset_reason(0x5301E4A4)": 0x5301E4A4, "VTOR": 0xE000ED08, "AIRCR": 0xE000ED0C,
          "retained+FF0": 0x2FC0FFF0, "retained+FF4": 0x2FC0FFF4, "retained+FF8": 0x2FC0FFF8, "retained+FFC": 0x2FC0FFFC}
VOLATILE = ("CC0", "CC1", "CC2", "CC3", "CC4", "CC5")      # (compare values move while the timers run: shown apart in diff)


def link_for(via):
    import mouse_trace
    return mouse_trace.link_for(via)


def peek3(link, target, addr, n=3, wait=20.0):
    """up to three words at addr -> ([words], error bits, refused)"""
    import ko1_cfg as kc
    t_end, bad = time.monotonic() + wait, 0
    while True:
        try:
            r = link.xfer(kc.pkt(target, REQ, 1, 0x96, 1, MARK, n, *struct.pack("<I", addr)), rounds=4, poll=30)
        except kc.CfgError as e:
            if time.monotonic() > t_end: raise SystemExit(f"ko1_dbg: {e}")
            time.sleep(0.3); continue
        if r[3] == REP and r[6] == MARK and (r[20] | r[21] << 8) == (addr & 0xFFFF):
            return list(struct.unpack_from("<3I", bytes(r), 8))[:n], r[7] & 7, bool(r[7] & 0x80)
        bad += 1
        if bad > 8:
            raise SystemExit(f"the mouse does not answer the debug peek (last reply {bytes(r[:12]).hex(' ')}): a source build from 2026-11-30 on?")
        time.sleep(0.05)


def peek(link, target, addr, n):
    out = []
    for k in range(0, n, 3):
        w, err, refused = peek3(link, target, addr + 4 * k, min(3, n - k))
        for j, v in enumerate(w):
            out.append(None if refused or err >> j & 1 else v)
    return out


def snap(link, target):
    d = {}
    ipr = {}
    for q in IRQS:
        a = 0xE000E400 + (q & ~3)
        if a not in ipr: ipr[a] = peek(link, target, a, 1)[0]
        w = ipr[a]; d[f"irq{q}.level"] = None if w is None else (w >> 8 * (q & 3) & 0xFF) >> 5
    iser = {}
    for q in IRQS:
        a = 0xE000E100 + 4 * (q >> 5)
        if a not in iser: iser[a] = peek(link, target, a, 1)[0]
        w = iser[a]; d[f"irq{q}.enabled"] = None if w is None else w >> (q & 31) & 1
    for t, base in TIMERS.items():
        regs = sorted(TREG.items(), key=lambda kv: kv[1])
        for name, off in regs: d[f"{t}.{name}"] = peek(link, target, base + off, 1)[0]
    for t, (base, sub, pub) in LINKS.items():
        for kind, o0 in (("SUB", sub), ("PUB", pub)):
            ws = peek(link, target, base + o0, 32)
            for k, v in enumerate(ws):
                if v: d[f"{t}.{kind}+{o0 + 4 * k:#05x}"] = v
    for name, a in SINGLE.items(): d[name] = peek(link, target, a, 1)[0]
    return d


def synth(link, target, amp, seconds):
    import ko1_cfg as kc
    units = max(0, min(0xFFFF, int(seconds * 8000 / 64)))
    for _ in range(8):
        r = link.xfer(kc.pkt(target, REQ, 1, 0x96, 1, 0x59, amp, units & 0xFF, units >> 8), rounds=4, poll=30)
        if r[3] == REP and r[6] == 0x59:
            if r[7] == 0xEE and not any(r[8:11]): raise SystemExit("this build has stock's sensor decode: no synthetic motion")
            return struct.unpack_from("<I", bytes(r), 7)[0]
        time.sleep(0.05)
    raise SystemExit("no answer to the synthetic-motion command: a source build from 2026-11-30 on?")


def link_mode(link_, target, mode):
    import ko1_cfg as kc
    try:
        r = link_.xfer(kc.pkt(target, REQ, 1, 0x96, 1, 0x4C, 1 if mode == "wireless" else 0), rounds=4, poll=30)
    except Exception as e:  # noqa: BLE001  (the mouse may reset at once, before it answers)
        return f"sent ({e.__class__.__name__}: the mouse is switching)"
    if r[6] == 0x4C and r[7] == 0xEE: raise SystemExit("this build has no link mode")
    return f"mode {'radio while plugged in' if r[7] else 'auto'}; USB present: {r[8]}"


FL_REC, FL_MAGIC, FL_SUMK = 0x2FC0FE00, 0x314C464B, 0x5A5A5A5A
EXC = {2: "NMI: watchdog timeout (receiver: a hang; the PC is where it hung)", 3: "HardFault", 4: "MemManage", 5: "BusFault", 6: "UsageFault", 7: "SecureFault"}
ZR = {0: "CPU exception", 1: "spurious IRQ", 2: "stack check", 3: "kernel oops", 4: "kernel panic"}
CFSR_BITS = {0: "IACCVIOL", 1: "DACCVIOL", 3: "MUNSTKERR", 4: "MSTKERR", 5: "MLSPERR", 7: "MMARVALID", 8: "IBUSERR", 9: "PRECISERR",
             10: "IMPRECISERR", 11: "UNSTKERR", 12: "STKERR", 13: "LSPERR", 15: "BFARVALID", 16: "UNDEFINSTR", 17: "INVSTATE",
             18: "INVPC", 19: "NOCP", 20: "STKOF", 24: "UNALIGNED", 25: "DIVBYZERO"}


def crash_show(w, title):
    if w[0] != FL_MAGIC or (FL_SUMK + sum(w[:31])) & 0xFFFFFFFF != w[31]:
        print(f"{title}: none"); return
    c = w[3] & 0x7FFFFFFF
    cause = f"software fatal error: {ZR.get(c - 0x100, c - 0x100)}" if c >= 0x100 else EXC.get(c, f"exception {c}")
    bits = " ".join(n for b, n in CFSR_BITS.items() if w[14] >> b & 1) or "-"
    t = (w[29] << 32 | w[28]) / 1e6
    print(f"{title}: #{w[1]} {cause}{'  -> went to the bootloader' if w[3] >> 31 else ''}  ({t:.3f} s after boot; "
          f"{f'early fault {w[2]} in a row' if w[2] else 'not early'})")
    if w[14] & ((1 << 4) | (1 << 12) | (1 << 20)) or not w[4]:
        print("  (the frame was not stacked or not readable: PC / LR / xPSR / r0..r3 / r12 below are stale)")
    print(f"  PC {w[4]:#010x}  LR {w[5]:#010x}  xPSR {w[6]:#010x} (IPSR {w[6] & 0x1FF})  frame {w[12]:#010x}  EXC_RETURN {w[13]:#010x}  MSP {w[30]:#010x}")
    print("  r0..r3 " + " ".join(f"{x:#010x}" for x in w[7:11]) + f"  r12 {w[11]:#010x}")
    print("  r4..r11 " + " ".join(f"{x:#010x}" for x in w[20:28]))
    print(f"  CFSR {w[14]:#010x} [{bits}]  HFSR {w[15]:#010x}  MMFAR {w[16]:#010x}  BFAR {w[17]:#010x}  SFSR {w[18]:#010x}  SFAR {w[19]:#010x}")


def crash(link, target, args):
    import ko1_cfg as kc
    if args and args[0] in ("clear", "test"):
        op = 1 if args[0] == "clear" else int(args[1], 0)
        try:
            r = link.xfer(kc.pkt(target, REQ, 1, 0x96, 1, 0x46, op), rounds=4, poll=30)
        except Exception as e:  # noqa: BLE001  (a planted fault resets the mouse before it answers)
            return print(f"sent ({e.__class__.__name__}: the mouse is resetting)")
        if r[6] == 0x46 and r[7] == 0xEE: raise SystemExit("no crash log in this build, or that test did not fault")
        return print("cleared" if op == 1 else f"reply {bytes(r[6:9]).hex(' ')}")
    w = peek(link, target, FL_REC, 64)
    if any(x is None for x in w): raise SystemExit("the retained RAM did not read (a build without the crash log's reader windows?)")
    crash_show(w[:32], "last crash"); crash_show(w[32:], "the one before")
    sw = peek(link, target, 0x2FC0FD00, 27)                # (2026-12-09, MOD_RESETINFO: the stack above the last fault's frame, fw/mouse/fault.c FL_STK_REC)
    if sw[0] == 0x3157534B and None not in sw and sw[26] == (FL_SUMK + sum(sw[:26])) & 0xFFFFFFFF:
        print(f"the last fault's stack above its frame (from {sw[1]:#010x}): code addresses (odd, in flash) are likely return addresses")
        for k in range(0, 24, 6):
            print("   " + "  ".join(f"{v:#010x}{'*' if v & 1 and 0x0E000000 <= v < 0x0E100000 else ' '}" for v in sw[2 + k: 8 + k]))


def dump(link, target, lo, hi, path):
    import hashlib
    lo &= ~3; hi = (hi + 3) & ~3; part = path + ".part"
    got = {}
    if os.path.exists(part):
        got = {int(k): v for k, v in json.load(open(part)).items()}
    t0, n0, a = time.time(), len(got), lo
    while a < hi:
        if a in got: a += 4; continue
        n = min(3, (hi - a) // 4)
        for k, v in enumerate(peek(link, target, a, n)): got[a + 4 * k] = v
        a += 4 * n
        if len(got) % 3000 < 3:
            json.dump({str(k): v for k, v in got.items()}, open(part, "w"))
            done = (len(got) - n0) * 4; rate = done / max(1e-3, time.time() - t0)
            print(f"  {a:#010x}  {100 * len(got) * 4 / (hi - lo):5.1f} %  {rate:.0f} B/s  eta {(hi - lo - len(got) * 4) / max(rate, 1):.0f} s", flush=True)
    json.dump({str(k): v for k, v in got.items()}, open(part, "w"))
    print("second pass (compare)...", flush=True)
    diff = []
    for a in range(lo, hi, 12):
        n = min(3, (hi - a) // 4)
        for k, v in enumerate(peek(link, target, a, n)):
            if v != got[a + 4 * k]: diff.append(a + 4 * k)
    bad = [a for a in range(lo, hi, 4) if got[a] is None]
    blob = b"".join(struct.pack("<I", got[a] or 0) for a in range(lo, hi, 4))
    open(path, "wb").write(blob)
    with open(path + ".bad", "w") as f:
        f.write(f"# {path}: {lo:#010x}..{hi:#010x}, sha256 {hashlib.sha256(blob).hexdigest()}\n")
        f.write(f"# unreadable words (0 in the .bin): {len(bad)}; differing between the two passes: {len(diff)}\n")
        for a in bad: f.write(f"unreadable {a:#010x}\n")
        for a in diff: f.write(f"differs {a:#010x}\n")
    os.remove(part)
    print(f"wrote {path}: {len(blob)} bytes, {len(bad)} unreadable words, {len(diff)} differing between passes, sha256 {hashlib.sha256(blob).hexdigest()[:16]}")


def fmt(v, missing=False): return "-" if missing else "err" if v is None else (f"{v:#010x}" if isinstance(v, int) and v > 9 else str(v))


def diff(paths):
    snaps = [(os.path.basename(p), json.load(open(p))["values"]) for p in paths]
    keys = sorted(set().union(*(s for _, s in snaps)))
    stable, moving = [], []
    for k in keys:
        vals = [s.get(k) for _, s in snaps]
        if len(set(map(str, vals))) > 1: (moving if k.split(".")[-1] in VOLATILE else stable).append((k, vals))
    print(f"{len(snaps)} snapshots, {len(keys)} values")
    print("\n== set-up that differs between snapshots" + ("" if stable else ": none"))
    for k, vals in stable: print(f"  {k:28s} " + " ".join(fmt(s.get(k), k not in s) for _, s in snaps))
    print("\n== compare values (move while running; listed for completeness)")
    for k, vals in moving: print(f"  {k:28s} " + " ".join(fmt(s.get(k), k not in s) for _, s in snaps))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="ko1_dbg.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=("peek", "snap", "diff", "synth", "link", "crash", "dump"))
    ap.add_argument("args", nargs="*")
    ap.add_argument("--via", choices=("auto", "receiver", "wired"), default="auto")
    ap.add_argument("--elf", help="peek: the running build's ELF; stock RAM addresses are translated to where that build moved them (work/stockaddr.py)")
    a = ap.parse_args(argv)
    if a.what == "diff": diff(a.args); return 0
    link, target = link_for(a.via)
    if a.what == "dump":
        dump(link, target, int(a.args[0], 16), int(a.args[1], 16), a.args[2]); return 0
    if a.what == "crash":
        crash(link, target, a.args); return 0
    if a.what == "link":
        print(link_mode(link, target, a.args[0])); return 0
    if a.what == "synth":
        left = synth(link, target, int(a.args[0], 0), float(a.args[1]) if len(a.args) > 1 else 10.0)
        print(f"synthetic motion: {left} reads left" if left else "synthetic motion off"); return 0
    if a.what == "peek":
        addr = int(a.args[0], 16) & ~3; n = min(64, int(a.args[1], 0)) if len(a.args) > 1 else 1
        if a.elf:
            import stockaddr
            m = stockaddr.Map(a.elf); real = m(addr)
            if real != addr: print(f"(stock {m.region(addr)} {addr:#010x} -> {real:#010x} in this build)"); addr = real & ~3
        elif 0x23003820 <= addr < 0x23024000:
            print("warning: a stock RAM address: in a source build it lives elsewhere (pass --elf the running build's ELF; work/stockaddr.py)", file=sys.stderr)
        for k, v in enumerate(peek(link, target, addr, n)): print(f"{addr + 4 * k:#010x}: {fmt(v) if v is None else f'{v:#010x}'}")
        return 0
    t = time.time(); vals = snap(link, target)
    json.dump({"taken": t, "values": vals}, open(a.args[0], "w"), indent=1)
    print(f"wrote {a.args[0]}: {len(vals)} values in {time.time() - t:.1f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
