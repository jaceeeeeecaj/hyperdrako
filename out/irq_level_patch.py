#!/usr/bin/env python3
"""irq_level_patch.py -- raise the hardware interrupt level of the mouse's sensor-read chain (IRQ 418 read timer, IRQ 421 SPI end) together with the button interrupt (IRQ 308). plan/13, system map R2.

Both interrupts are connected at the lowest hardware level, 7 (`irq_connect(irq, prio, flags)`: for flags bit 0 clear the hardware level is (prio + 0xB) & 7; read from the
function at 0x0E073814 and confirmed here by emulating it). Everything more urgent than 7 can run on top of them, including three groups of other interrupts (levels 4..6).
A read whose SPI-end interrupt has not run by the next read tick is skipped (spi_burst returns 0 while a transfer is in flight, `@2300aac7`), so a delayed IRQ 421 costs a read.

    irq_level_patch.py spec  IN.hex [--level 3..6] -o SPEC.json
    irq_level_patch.py check IN.hex OUT.hex [--level N]

What changes (IN.hex can be the stock image or any patched build of the mouse; it must not already carry this patch):
  * IRQ 308 (the button GPIOTE interrupt, `H`: inferred from its init function, which connects the button edge handlers): the same in-place edit. WHY IT IS IN THE SET: in stock the click edge interrupt, the read tick
    and the SPI-end interrupt are all at level 7, so they cannot interrupt one another and their calls to `send()` (the radio queue) never interleave. Raising only the read chain would let IRQ 418 / 421 interrupt a
    `send()` made from the button interrupt. All three therefore get the same level.
  * IRQ 418: the instruction that loads the priority argument (`mvn r1, #3`, a dedicated instruction) becomes `mov.w r1, #P`, same size.
  * IRQ 421: its priority register is SHARED with the SPIM interrupt-enable write (`movs r1, #4 ... str r1, [spim, #0x304]`), so that instruction cannot change. The `bl irq_connect`
    becomes `bl stub`; the stub (6 bytes, erased flash behind the image end, inside the first 800 bytes of the tail that the click build already proves executable) is
    `movs r1, #P ; b.w irq_connect`. It needs 8 free bytes there: the main click build has 494, the LAT build 4. When the tail is full (the fullest module
    selections fill all 800 bytes) ko1 passes free space in a retired script body (out/modbuild.py free_cave: copy1 / copy3 bytes no module uses, dead because
    modes 3 and 5 exit) and the stub goes there as an in-place edit instead; without that space it is refused.
  * P = (level - 11) & 7 with flags 0. All three interrupts get the SAME level, so they still cannot preempt one another (no new re-entrancy of send() between tick, decode and button).
Safety bound: the kernel's irq_lock raises BASEPRI to 0x60 (hardware level 3; `msr basepri_max` sites are counted from the image). A level below 3 would not be masked by it, and these
interrupts call kernel services (k_sem_give, k_msgq_put): refused. Levels 3..6 stay masked exactly like level 7 is today; what changes is only who can preempt whom outside kernel locks.
Not covered: interrupts 96, 105, 109, 308, 386, 420, 454 have handlers installed through the software ISR table, so the static graph cannot show whether they share state with the sensor
chain; they run at levels 4 or 7 and could now be preempted by it. Measure before relying on this (plan/12, README_fwir.md).
"""
import argparse
import hashlib
import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import ko1_flash  # noqa: E402

IRQ_CONNECT = bytes.fromhex("00b2d30758bf0b310028acbf00f16040064b4fea4111c9b2abbf00f5614000f00f0080f8001319547047")   # irq_connect (z_arm_irq_priority_set), 42 bytes
TARGETS = {418: "read timer", 421: "SPI end", 308: "button GPIOTE (inferred: its init connects the button edge handlers)"}
TAIL_END = 0x0E08C000                  # the first 800 bytes of the tail (0x0E08BCE0..) are proven executable by the click build; nothing beyond is used
NVIC_IPR = 0xE000E400
LEVELS = (3, 4, 5, 6)


def cs():
    import capstone
    md = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB | capstone.CS_MODE_MCLASS)
    md.detail = True
    md.skipdata = True
    return md


def prio_for(level):
    return (level - 11) & 7


def enc_branch(addr, target, link):
    off = target - (addr + 4)
    if off % 2 or not -(1 << 24) <= off < (1 << 24):
        raise SystemExit(f"branch from {addr:#x} to {target:#x} is out of range")
    s, i1, i2 = (off >> 24) & 1, (off >> 23) & 1, (off >> 22) & 1
    j1, j2 = (~(i1 ^ s)) & 1, (~(i2 ^ s)) & 1
    hw1 = 0xF000 | (s << 10) | ((off >> 12) & 0x3FF)
    hw2 = (0xD000 if link else 0x9000) | (j1 << 13) | (j2 << 11) | ((off >> 1) & 0x7FF)
    return struct.pack("<HH", hw1, hw2)


def enc_set_r1(prio, size):
    if size == 2:
        return struct.pack("<H", 0x2100 | prio)                  # movs r1, #prio
    return struct.pack("<HH", 0xF04F, 0x0100 | prio)             # mov.w r1, #prio


def locate(path):
    """(base, bytes, image end, {irq: site}) -- site: bl address, its bytes, the r1 writer (address, size, bytes) or None, current prio when known."""
    base, img = ko1_flash.load_hex(path)
    data = bytes(img)
    hits = [k for k in range(len(data) - len(IRQ_CONNECT)) if data[k:k + len(IRQ_CONNECT)] == IRQ_CONNECT]
    if len(hits) != 1:
        raise SystemExit(f"{path}: irq_connect found {len(hits)} times, expected 1 (not the mouse image?)")
    ic = base + hits[0]
    ins = [i for i in cs().disasm(data, base) if i.id]
    idx = {i.address: n for n, i in enumerate(ins)}
    sites, calls = {}, []
    for n, i in enumerate(ins):
        if i.mnemonic == "bl" and i.op_str == f"#{ic:#x}":
            calls.append((i.address, bytes(data[i.address - base:i.address - base + 4])))
            win = ins[max(0, n - 7):n]
            irq = None
            for w in reversed(win):
                if w.mnemonic in ("movs", "mov.w", "movw", "mov") and w.op_str.startswith("r0, #"):
                    irq = int(w.op_str.split("#")[1], 0)
                    break
            if irq not in TARGETS:
                continue
            def writes_r2(w):
                return w.mnemonic.startswith(("mov", "ldr", "add", "sub", "lda")) and w.op_str.startswith("r2,")
            cb = [k for k, w in enumerate(win) if w.mnemonic == "cbnz" and w.op_str.startswith("r2,")]
            last_r2 = [k for k, w in enumerate(win) if writes_r2(w)]
            zero_flags = (bool(cb) and not any(writes_r2(w) for w in win[cb[-1] + 1:])) or \
                         (bool(last_r2) and win[last_r2[-1]].mnemonic in ("movs", "mov.w") and win[last_r2[-1]].op_str.replace(" ", "") == "r2,#0")
            writer = None
            for w in reversed(win[-3:]):
                if w.op_str.startswith("r1,") and w.mnemonic in ("movs", "mov.w", "mvn", "mvn.w", "movw"):
                    writer = (w.address, w.size, bytes(data[w.address - base:w.address - base + w.size]), f"{w.mnemonic} {w.op_str}")
                    break
            sites[irq] = {"bl": i.address, "bl_bytes": bytes(data[i.address - base:i.address - base + 4]), "writer": writer, "zero_flags": zero_flags}
    for irq in TARGETS:
        if irq not in sites:
            raise SystemExit(f"{path}: no irq_connect call for IRQ {irq} ({TARGETS[irq]}) found")
        if not sites[irq]["zero_flags"]:
            raise SystemExit(f"{path}: the call for IRQ {irq} is not reached with flags (r2) known to be 0 (expected `lda r2; cbnz r2` right before it)")
    return base, data, base + len(data), sites, ic, calls


def lock_level(path):
    """The kernel's irq_lock: constants moved into the register of `msr basepri_max` just before it. Returns (highest constant, number of sites with it, all sites)."""
    base, img = ko1_flash.load_hex(path)
    ins = [i for i in cs().disasm(bytes(img), base) if i.id]
    vals, total = [], 0
    for n, i in enumerate(ins):
        if i.mnemonic == "msr" and i.op_str.startswith("basepri_max"):
            total += 1
            reg = i.op_str.split(",")[1].strip()
            for w in reversed(ins[max(0, n - 6):n]):
                if w.mnemonic in ("movs", "mov.w", "mov") and w.op_str.startswith(reg + ",") and "#" in w.op_str:
                    vals.append(int(w.op_str.split("#")[1], 0))
                    break
    lock = max(vals) if vals else None
    return lock, vals.count(lock) if lock else 0, total


def tail_cave(path):
    """An image that runs past the proven page (fixed-address blocks behind it, e.g. spaceprobe): the last 8 bytes of the page, when they are still erased.
    -> (address, 8) or None. The stub then goes there as an in-place edit, inside the proven page."""
    base, img = ko1_flash.load_hex(path)
    a = TAIL_END - 8
    if base + len(img) > TAIL_END and bytes(img[a - base:a - base + 8]) == b"\xff" * 8:
        return (a, 8)
    return None


def make_spec(path, level, cave=None):
    """cave = (address, length): free space in a retired script body (out/modbuild.py free_cave), used for the stub only when the tail has no room.
    Without one, an image that runs past the proven page uses that page's last 8 erased bytes (tail_cave)."""
    cave = cave or tail_cave(path)
    if level not in LEVELS:
        if level < 3:
            raise SystemExit("level must be 3..6: the kernel's irq_lock masks hardware levels >= 3 (BASEPRI 0x60); a more urgent level would not be masked and these interrupts call kernel services")
        raise SystemExit("level must be 3..6 (7 is the stock level)")
    base, data, end, sites, ic, _calls = locate(path)
    lock, n_lock, total = lock_level(path)
    if lock is None or (level << 5) < lock:
        raise SystemExit(f"level {level} (BASEPRI value {level << 5:#x}) would not be masked by the kernel lock ({lock and hex(lock)})")
    prio = prio_for(level)
    edits, appended = [], []
    for irq, s in sorted(sites.items()):
        if s["writer"] is not None:
            addr, size, old, text = s["writer"]
            edits.append({"address": f"0x{addr:08X}", "expected_old_bytes": old.hex(), "new_bytes": enc_set_r1(prio, size).hex(),
                          "reason": f"IRQ {irq} ({TARGETS[irq]}): `{text}` -> priority argument {prio} = hardware level {level} (flags 0)"})
    stub_needed = [irq for irq, s in sites.items() if s["writer"] is None]
    if stub_needed:
        stub_at = (end + 3) & ~3
        in_cave = stub_at + 8 > TAIL_END
        if in_cave:
            if not cave or cave[1] < 8 or cave[0] & 3:
                raise SystemExit(f"no room for the 8-byte stub: the image ends at {end:#x}, the proven tail ends at {TAIL_END:#x} ({max(0, TAIL_END - stub_at)} bytes left), and no free retired-cave space was given; use a build with more free tail (the main click build has 494)")
            stub_at = cave[0]
        stub = struct.pack("<H", 0x2100 | prio) + enc_branch(stub_at + 2, ic, False)
        why = f"stub: movs r1, #{prio}; b.w irq_connect ({ic:#x}): priority argument {prio} = hardware level {level}"
        if in_cave:                                    # an in-place edit of dead bytes in a retired script body (the tail is full)
            edits.append({"address": f"0x{stub_at:08X}", "expected_old_bytes": data[stub_at - base:stub_at - base + 8].hex(), "new_bytes": (stub + b"\x00\xbf").hex(),
                          "reason": why + " (in the retired copy1/copy3 script body: the tail is full)"})
        else:
            appended.append({"address": f"0x{stub_at:08X}", "bytes": stub.hex(), "reason": why})
        for irq in stub_needed:
            s = sites[irq]
            edits.append({"address": f"0x{s['bl']:08X}", "expected_old_bytes": s["bl_bytes"].hex(), "new_bytes": enc_branch(s["bl"], stub_at, True).hex(),
                          "reason": f"IRQ {irq} ({TARGETS[irq]}): `bl irq_connect` -> `bl {stub_at:#x}` (its priority register is shared with the SPIM interrupt-enable write)"})
    return {"profile": f"IRQLEVEL_{level}", "image_base": f"0x{base:08X}", "stock_sha256": hashlib.sha256(open(path, "rb").read()).hexdigest(), "mode": "pass",
            "image_length": len(data), "edits": edits, "appended": appended}


def emulate(img_base, img, start, stop, regs, steps=64):
    """Run [start, stop) in Unicorn and return the writes made into the NVIC (address, size, value)."""
    from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_MEM_WRITE
    from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_SP, UC_ARM_REG_LR
    uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
    size = (len(img) + 0xFFF) & ~0xFFF
    uc.mem_map(img_base & ~0xFFF, size + 0x1000)
    uc.mem_write(img_base, bytes(img))
    uc.mem_map(0xE000E000, 0x1000)
    uc.mem_map(0x20000000, 0x2000)
    writes = []
    uc.hook_add(UC_HOOK_MEM_WRITE, lambda u, acc, a, s, v, d: writes.append((a, s, v & ((1 << (8 * s)) - 1))) if 0xE000E000 <= a < 0xE000F000 else None)
    uc.reg_write(UC_ARM_REG_SP, 0x20001000)
    uc.reg_write(UC_ARM_REG_R2, regs.get("r2", 0))
    uc.reg_write(UC_ARM_REG_R1, regs.get("r1", 0))
    uc.reg_write(UC_ARM_REG_R0, regs.get("r0", 0))
    uc.reg_write(UC_ARM_REG_LR, 0x20000801)
    uc.emu_start(start | 1, stop, count=steps)
    return writes


def site_nvic_byte(path, irq, level_note=None, cave=None):
    """Emulate the connect sequence at the IRQ's call site in the image `path`; returns the NVIC IPR byte it writes for that IRQ (None if no write seen)."""
    base, data, end, sites, ic, _ = locate_any(path, cave)
    s = sites[irq]
    start = s["writer"][0] if s["writer"] else s["bl"] - 4                 # the instruction that loads r0 right before the call when r1 has no writer next to it
    w = emulate(base, data, start, s["bl"] + 4, {"r1": 4, "r2": 0})        # r1 = 4: the shared value IRQ 421's site carries in from the SPIM interrupt-enable write
    want = NVIC_IPR + irq
    vals = [v for a, sz, v in w if a == want and sz == 1]
    return vals[-1] if vals else None


def locate_any(path, cave=None):
    """locate(), but tolerate the stub form (the bl of IRQ 421 already points at a stub): used by check() on the patched output."""
    base, img = ko1_flash.load_hex(path)
    data = bytes(img)
    hits = [k for k in range(len(data) - len(IRQ_CONNECT)) if data[k:k + len(IRQ_CONNECT)] == IRQ_CONNECT]
    ic = base + hits[0]
    ins = [i for i in cs().disasm(data, base) if i.id]
    sites = {}
    for n, i in enumerate(ins):
        if i.mnemonic == "bl":
            win = ins[max(0, n - 7):n]
            irq = next((int(w.op_str.split("#")[1], 0) for w in reversed(win) if w.mnemonic in ("movs", "mov.w", "movw", "mov") and w.op_str.startswith("r0, #")), None)
            if irq not in TARGETS:
                continue
            tgt = int(i.op_str[1:], 0)
            if tgt != ic and not (tgt >= base + len(data) - 64 and tgt < base + len(data)) and not (cave and tgt == cave[0]):
                continue
            writer = None
            for w in reversed(win[-3:]):
                if w.op_str.startswith("r1,") and w.mnemonic in ("movs", "mov.w", "mvn", "mvn.w", "movw"):
                    writer = (w.address, w.size, bytes(data[w.address - base:w.address - base + w.size]), f"{w.mnemonic} {w.op_str}")
                    break
            sites[irq] = {"bl": i.address, "bl_bytes": bytes(data[i.address - base:i.address - base + 4]), "writer": writer, "target": tgt}
    return base, data, base + len(data), sites, ic, None


def check(inp, out, level, cave=None):
    cave = cave or tail_cave(inp)
    b0, d0, end0, sites0, ic0, calls0 = locate(inp)
    b1, d1, end1, sites1, ic1, _ = locate_any(out, cave)
    spec = make_spec(inp, level, cave)
    spec_edits = {int(e["address"], 16): bytes.fromhex(e["new_bytes"]) for e in spec["edits"]}
    fails = []
    if (b0, ic0) != (b1, ic1):
        fails.append(f"layout differs: {b0:#x}/{ic0:#x} vs {b1:#x}/{ic1:#x}")
    diff = [i for i in range(min(len(d0), len(d1))) if d0[i] != d1[i]]
    allowed = set()
    for a, nb in spec_edits.items():
        allowed.update(range(a - b0, a - b0 + len(nb)))
    if set(diff) - allowed:
        fails.append(f"bytes changed outside the edits: {[hex(b0 + i) for i in sorted(set(diff) - allowed)[:6]]}")
    if len(d1) < len(d0):
        fails.append("the image shrank")
    appended = d1[len(d0):]
    for e in spec["appended"]:
        a, want = int(e["address"], 16), bytes.fromhex(e["bytes"])
        if bytes(d1[a - b1:a - b1 + len(want)]) != want:
            fails.append(f"the stub at {a:#x} is not what the spec says")
    nvic = {}
    for irq in TARGETS:
        v = site_nvic_byte(out, irq, cave=cave)
        nvic[irq] = v
        if v != level << 5:
            fails.append(f"IRQ {irq}: the connect sequence in the output writes NVIC priority byte {v if v is None else hex(v)}, want {level << 5:#x} (hardware level {level})")
    old = {irq: site_nvic_byte(inp, irq) for irq in TARGETS}
    if any(v != 0xE0 for v in old.values()):
        fails.append(f"the input is not at the stock level 7 for both IRQs ({ {k: v if v is None else hex(v) for k, v in old.items()} }): refusing a second application")
    calls1 = [(i.address, bytes(d1[i.address - b1:i.address - b1 + 4])) for i in cs().disasm(d1, b1) if i.id and i.mnemonic == "bl" and i.op_str == f"#{ic1:#x}"]
    moved = {s["bl"] for s in sites0.values() if s["writer"] is None}
    keep0 = [c for c in calls0 if c[0] not in moved]
    keep1 = [c for c in calls1]
    if keep0 != keep1:
        fails.append("another irq_connect call site changed")
    lock, n_lock, total = lock_level(out)
    if lock is None or (level << 5) < lock:
        fails.append(f"level {level} is not masked by the kernel lock ({lock})")
    for line in fails:
        print("  [FAIL]", line)
    if not fails:
        print(f"  [PASS] IRQ 418, 421 and 308 (read timer, SPI end, button): NVIC priority byte {old[418]:#x} (level 7) -> {nvic[418]:#x} (level {level}) on all three, from emulating the real irq_connect on the connect sites; "
              f"{len(diff)} bytes edited" + (f" + {len(appended)} appended (stub)" if appended else ""))
        print(f"  [PASS] kernel irq_lock raises BASEPRI to {lock:#x} at {n_lock} of {total} `msr basepri_max` sites: level {level} ({level << 5:#x}) stays masked by it; the three IRQs share the level, so they still do not preempt one another (send() calls from them never interleave)")
        print("  [PASS] every other irq_connect call site is byte-identical")
    print("RESULT:", "FAIL" if fails else "PASS")
    return 1 if fails else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("spec"); s.add_argument("inp"); s.add_argument("--level", type=int, default=3); s.add_argument("-o", "--output", required=True)
    c = sub.add_parser("check"); c.add_argument("inp"); c.add_argument("out"); c.add_argument("--level", type=int, default=3)
    a = ap.parse_args(argv)
    if a.cmd == "spec":
        spec = make_spec(a.inp, a.level)
        with open(a.output, "w") as f:
            json.dump(spec, f, indent=1)
            f.write("\n")
        print(f"wrote {a.output}: IRQ 418, 421 and 308 to hardware level {a.level}; {len(spec['edits'])} edits, {sum(len(x['bytes']) // 2 for x in spec['appended'])} bytes appended")
        return 0
    return check(a.inp, a.out, a.level)


if __name__ == "__main__":
    sys.exit(main())
