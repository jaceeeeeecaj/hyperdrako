#!/usr/bin/env python3
"""xtal_patch.py -- the dongle's crystal 16 MHz (FLL16M in bypass from HFXO), set once at start-up (out/analysis/lean_lock.md sections 9-11).

The dongle's radio core links Nordic's fll16m driver with two options, {20000 ppm, open loop} and {30 ppm, bypass}, and nothing ever requests it, so the
16 MHz of the global slow domain stays in open loop. Its timers count it: TIMER130 (0x5F9A2000) and the SOF-sync timer TIMER131 (0x5F9A3000) that the
USB servo measures with. On the mouse the same open loop ran ~2000 ppm off and wandered (2026-11-05: the plock trim went from -10.8 ticks to 0.0 when
the driver was asked for 30 ppm).

The dongle has no RAM proven free for the driver's request record (out/analysis/dongle_ram.md), so this does what the driver's mode switch does,
directly, right after the radio's own HFXO request at start-up (the one call of the function at HFXO_REQ, which spins until the crystal runs and which
the dongle never releases: there is no release call in the image, V):
    LRCCONF010 (0x5301E000): POWERON (+0x490) |= 1 (MAIN; only the fll16m driver requests it, nothing else releases it, V);
                             CLKCTRL[0].SRC (+0x444) = (SRC & ~3) | 2 (bypass); TASKS_CLKSTART[0] (+0x000) = 1.
Only when the HFXO request returned 0 (the crystal runs); its return value is passed on. The driver's own state stays "open loop": nothing asks it.

    xtal_patch.py spec  IN.hex -o SPEC.json        # IN.hex: the stock dongle radio core or any patched one (not already carrying this)
    xtal_patch.py check IN.hex OUT.hex

What changes: the one `bl HFXO_REQ` becomes `bl stub`; the stub (44 bytes) is appended behind the image end, 16-byte aligned, inside the erased page the
RX builds already prove executable (0x0E0C8000..0x0E0C9000). Everything is found by pattern (the function's first 20 bytes, its literals: LRCCONF010 and
the hfxo device; the fll16m driver's option table), never by a fixed address.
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

HEAD = bytes.fromhex("1fb50f4a0021d2f890340e4843f02003c2f89034")   # push {r0-r4, lr}; ldr r2, =LRCCONF; movs r1, #0; ldr.w r3, [r2, #0x490]; ldr r0, =hfxo; orr r3, #0x20; str.w ...
LRCCONF = 0x5301E000
FLL_OPTIONS = bytes.fromhex("204e00001e000200")                   # {20000 ppm, open loop}, {30 ppm, bypass}
PAGE_END = 0x0E0DE000                               # rx_relink_patch.PAGE_END: the proven dongle code end (plan/19 T0a)


def bl_target(hw1, hw2, addr):
    if hw1 & 0xF800 != 0xF000 or hw2 & 0xD000 != 0xD000:
        return None
    s = (hw1 >> 10) & 1
    j1, j2 = (~(hw2 >> 13) ^ s) & 1, (~(hw2 >> 11) ^ s) & 1
    imm = (s << 24) | (j1 << 23) | (j2 << 22) | ((hw1 & 0x3FF) << 12) | ((hw2 & 0x7FF) << 1)
    if s:
        imm -= 1 << 25
    return (addr + 4 + imm) & 0xFFFFFFFF


def enc_bl(addr, target):
    off = target - (addr + 4)
    if off % 2 or not -(1 << 24) <= off < (1 << 24):
        raise SystemExit(f"bl from {addr:#x} to {target:#x} is out of range")
    s, i1, i2 = (off >> 24) & 1, (off >> 23) & 1, (off >> 22) & 1
    j1, j2 = (~(i1 ^ s)) & 1, (~(i2 ^ s)) & 1
    return struct.pack("<HH", 0xF000 | (s << 10) | ((off >> 12) & 0x3FF), 0xD000 | (j1 << 13) | (j2 << 11) | ((off >> 1) & 0x7FF))


def lit(data, base, at):
    """The literal a `ldr rX, [pc, #imm8*4]` at `at` loads."""
    hw = struct.unpack_from("<H", data, at - base)[0]
    if hw & 0xF800 != 0x4800:
        return None
    return struct.unpack_from("<I", data, ((at + 4) & ~3) + (hw & 0xFF) * 4 - base)[0]


def locate(path):
    """(base, data, HFXO request function, the one call site of it, stub address)."""
    base, img = ko1_flash.load_hex(path)
    data = bytes(img)
    hits = [k for k in range(0, len(data) - len(HEAD), 2) if data[k:k + len(HEAD)] == HEAD]
    if len(hits) != 1:
        raise SystemExit(f"{path}: the HFXO request function's head occurs {len(hits)} times, expected 1 (not a dongle radio core?)")
    fn = base + hits[0]
    if lit(data, base, fn + 2) != LRCCONF:
        raise SystemExit(f"{path}: the function at {fn:#x} does not load LRCCONF010")
    dev = lit(data, base, fn + 10)
    name = struct.unpack_from("<I", data, dev - base)[0] if dev and base <= dev < base + len(data) else 0
    if not base <= name < base + len(data) or data[name - base:name - base + 5] != b"hfxo\x00":
        raise SystemExit(f"{path}: the device the function at {fn:#x} requests is not 'hfxo'")
    if data.count(FLL_OPTIONS) != 1 or data.count(b"fll16m\x00") != 1:
        raise SystemExit(f"{path}: the fll16m driver with its two options (open loop, bypass) is not found once")
    calls = [base + o for o in range(0, len(data) - 4, 2) if bl_target(*struct.unpack_from("<HH", data, o), base + o) == fn]
    stubs = [c for c in calls if c >= 0x0E0C8000]                         # a call from behind the stock end: this stub is already there
    if stubs:
        raise SystemExit(f"{path}: already carries the xtal stub (the HFXO request is called from {stubs[0]:#x}, behind the image end)")
    if len(calls) != 1:
        raise SystemExit(f"{path}: the HFXO request is called from {len(calls)} places, expected 1")
    at = (base + len(data) + 15) & ~15
    return base, data, fn, calls[0], at


def stub_code(at, fn):
    """push {r4, lr}; bl fn; mov r4, r0; cbnz r0, done; LRCCONF writes; done: mov r0, r4; pop {r4, pc} -- hand-assembled, so no assembler is needed."""
    code = bytearray()
    code += struct.pack("<H", 0xB510)                                         # push {r4, lr}
    code += enc_bl(at + len(code), fn)                                        # bl HFXO_REQ
    code += struct.pack("<H", 0x4604)                                         # mov r4, r0
    cbnz_at = len(code)
    code += b"\x00\x00"                                                       # cbnz r0, done (patched below)
    code += struct.pack("<HH", 0xF24E, 0x0300)                                # movw r3, #0xE000
    code += struct.pack("<HH", 0xF2C5, 0x3301)                                # movt r3, #0x5301
    code += struct.pack("<HH", 0xF8D3, 0x2490)                                # ldr.w r2, [r3, #0x490]
    code += struct.pack("<HH", 0xF042, 0x0201)                                # orr r2, r2, #1
    code += struct.pack("<HH", 0xF8C3, 0x2490)                                # str.w r2, [r3, #0x490]
    code += struct.pack("<HH", 0xF8D3, 0x2444)                                # ldr.w r2, [r3, #0x444]
    code += struct.pack("<HH", 0xF022, 0x0203)                                # bic r2, r2, #3
    code += struct.pack("<HH", 0xF042, 0x0202)                                # orr r2, r2, #2
    code += struct.pack("<HH", 0xF8C3, 0x2444)                                # str.w r2, [r3, #0x444]
    code += struct.pack("<H", 0x2201)                                         # movs r2, #1
    code += struct.pack("<H", 0x601A)                                         # str r2, [r3]
    done = len(code)
    code += struct.pack("<H", 0x4620)                                         # mov r0, r4
    code += struct.pack("<H", 0xBD10)                                         # pop {r4, pc}
    off = done - (cbnz_at + 4)
    code[cbnz_at:cbnz_at + 2] = struct.pack("<H", 0xB900 | ((off >> 6) & 1) << 9 | ((off >> 1) & 0x1F) << 3 | 0)   # cbnz r0, done
    return bytes(code)


def make_spec(path):
    base, data, fn, site, at = locate(path)
    stub = stub_code(at, fn)
    if at + len(stub) > PAGE_END:
        raise SystemExit(f"{path}: no room for the stub below {PAGE_END:#x} (image ends at {base + len(data):#x})")
    old = data[site - base:site - base + 4]
    return {"profile": "XTAL", "image_base": f"0x{base:08X}", "stock_sha256": hashlib.sha256(open(path, "rb").read()).hexdigest(), "mode": "pass",
            "image_length": len(data),
            "edits": [{"address": f"0x{site:08X}", "expected_old_bytes": old.hex(), "new_bytes": enc_bl(site, at).hex(),
                       "reason": f"start-up HFXO request {fn:#x} -> the xtal stub at {at:#x} (then FLL16M bypass)"}],
            "appended": [{"address": f"0x{at:08X}", "bytes": stub.hex(), "length": len(stub)}]}


def emulate(img_base, out_data, stub_at, hfxo_fn, ret):
    """Run the stub with the HFXO request replaced by `movs r0, #ret; bx lr`; -> (r0, [(register offset, value)] written to LRCCONF)."""
    from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_MEM_WRITE
    import unicorn.arm_const as C
    uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
    uc.mem_map(img_base & ~0xFFF, ((len(out_data) + (img_base & 0xFFF)) + 0x1FFF) & ~0xFFF)
    uc.mem_write(img_base, out_data)
    uc.mem_write(hfxo_fn, bytes([ret, 0x20, 0x70, 0x47]))
    uc.mem_map(0x23000000, 0x40000)
    uc.mem_map(0x53000000, 0x100000)
    uc.mem_write(LRCCONF + 0x490, struct.pack("<I", 0x20)), uc.mem_write(LRCCONF + 0x444, struct.pack("<I", 0xF1))
    writes = []
    uc.hook_add(UC_HOOK_MEM_WRITE, lambda u, acc, a, size, v, _: writes.append((a - LRCCONF, v & 0xFFFFFFFF)) if 0x53000000 <= a < 0x53100000 else None)
    uc.reg_write(C.UC_ARM_REG_SP, 0x23030000)
    uc.reg_write(C.UC_ARM_REG_LR, 0x23038001)
    uc.mem_write(0x23038000, b"\x00\xbf")
    uc.emu_start(stub_at | 1, 0x23038000, count=200)
    return uc.reg_read(C.UC_ARM_REG_R0), writes


def check(inp, out):
    """Exactly the call site and the appended stub differ; the stub, emulated, calls the HFXO request, passes its value on, and only when it is 0 writes
    POWERON |= 1, SRC = bypass (other bits kept), CLKSTART[0] = 1 -- in that order."""
    s = make_spec(inp)
    base, d0, fn, site, at = locate(inp)
    b1, img1 = ko1_flash.load_hex(out)
    d1 = bytes(img1)
    fails = []
    if b1 != base:
        fails.append(f"base {b1:#x}, want {base:#x}")
    diff = [i for i in range(min(len(d0), len(d1))) if d0[i] != d1[i]]
    if [base + i for i in diff] != [site + k for k in range(4) if d0[site - base + k] != d1[site - base + k]] or not diff:
        fails.append(f"bytes changed inside the image: {[hex(base + i) for i in diff[:8]]}, want only the call at {site:#x}")
    if bl_target(*struct.unpack_from("<HH", d1, site - base), site) != at:
        fails.append(f"the call at {site:#x} does not go to the stub at {at:#x}")
    stub = bytes.fromhex(s["appended"][0]["bytes"])
    tail = d1[len(d0):]
    if tail != b"\xff" * (at - base - len(d0)) + stub:
        fails.append("behind the image end: not 0xFF fill then exactly the stub")
    r0, w = emulate(base, d1, at, fn, 0)
    want = [(0x490, 0x21), (0x444, 0xF2), (0x000, 1)]
    if (r0, w) != (0, want):
        fails.append(f"HFXO request 0: r0 {r0}, LRCCONF writes {[(hex(a), hex(v)) for a, v in w]}, want 0, {[(hex(a), hex(v)) for a, v in want]}")
    r0, w = emulate(base, d1, at, fn, 5)
    if (r0, w) != (5, []):
        fails.append(f"HFXO request 5 (failed): r0 {r0}, writes {w}, want 5 and none")
    for f in fails:
        print("  [FAIL]", f)
    if not fails:
        print(f"  [PASS] one call redirected at {site:#x} -> stub at {at:#x} ({len(stub)} bytes appended); emulated: HFXO request, then POWERON |= 1, SRC = bypass, "
              "CLKSTART[0]; nothing when the request fails; its return value kept")
    print("RESULT:", "PASS" if not fails else "FAIL")
    return 1 if fails else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("spec", "check"))
    ap.add_argument("inp")
    ap.add_argument("out", nargs="?")
    ap.add_argument("-o", "--output")
    a = ap.parse_args(argv)
    if a.cmd == "spec":
        s = make_spec(a.inp)
        with open(a.output, "w") as f:
            json.dump(s, f, indent=1)
        print(f"wrote {a.output}: {s['edits'][0]['reason']}")
        return 0
    return check(a.inp, a.out)


if __name__ == "__main__":
    sys.exit(main())
