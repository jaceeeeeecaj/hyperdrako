#!/usr/bin/env python3
"""rx_space_probe.py -- is the dongle radio core's flash behind its last page written by the bootloader and executable? (dongle feature `rxspaceprobe`,
diagnostic; the dongle twin of the mouse's `spaceprobe`, plan/19 section 0).

    rx_space_probe.py spec  IN.hex -o SPEC.json         # IN.hex: any dongle radio core (stock or patched), as the LAST post-pass
    rx_space_probe.py build IN.hex -o OUT.hex
    rx_space_probe.py check IN.hex OUT.hex [--mutations]
    rx_space_probe.py asm                               # the stored stub against the assembler (needs keystone)

Why: every dongle patch so far stays below PAGE_END 0x0E0C9000 (the 4 KiB page the stock image ends in); 1.3..2.8 KiB are left. That limit was
never measured. Survey (M, 2026-11-15, `ko1 fw --device receiver dump --mcu rad --start 0x0E0C8000`): the image's own tail to 0x0E0C8CD0, then
0xFF to 0x0E0E2000 (103 KiB), where the bootloader stops answering reads. Readable and erased is not yet written and executable: the mouse's
spaceprobe proved that there (2026-11-14), this proves it here.

What it adds (nothing runs unless the host asks):
  * Marker blocks of 32 bytes at MARKS (0x0E0C9000 .. 0x0E0DE000): `movw r0; movt r0; bx lr` returning value(address) = 0x5A << 24 | address >> 8,
    then "SPACE" and the page byte. The image grows to 0x0E0DE020 (184352 bytes, under the flasher's twice-the-stock-size check, 188424).
    The gaps are 0xFF, as erased flash reads. The flasher's verify shows whether the bootloader wrote them.
  * A stub in the last page, chained on the group-6 call (0x0E0B2E2A) in front of whatever handled group 6 (stock, the ruler, coalesce, the
    probe, the display relay; every register as on entry for any other command). Group 6 cmd 0x74, [6] = index: index < len(MARKS) calls exactly
    that marker and replies [6] 'S', [7] index, [8..11] the returned value LE, [12] len(MARKS); any other index replies [7] 0xEE (no call).
    No other address can be called. Protocol thread only; no RAM; nothing per frame.
Order: this must be the last post-pass that appends (after xtal; the clock pass edits one byte). A pass that appends at the image end after it
would land behind the last marker and is refused by its own PAGE_END test.
Risk: calling a marker the bootloader did not write executes 0xFF bytes (a fault: the dongle resets, flash a normal build back). `ko1 cfg
rxspaceprobe` calls them from the lowest address up and stops at the first wrong answer; a build whose verify failed is never flashed.
"""
import argparse
import hashlib
import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, ROOT, os.path.join(ROOT, "work")]
import ko1_flash  # noqa: E402
import rx_relink_patch as rr  # noqa: E402

IMAGE_BASE, STOCK_LEN = rr.IMAGE_BASE, rr.STOCK_LEN
PAGE_END = rr.OLD_PAGE_END                               # its own limit: the markers sit from here on, so the image (and the stub) must end below it
SITE_CMD, STOCK_GROUP6, REPLY = 0x0E0B2E2A, 0x0E0B29B0, 0x23006D08
CMD, MARK, REFUSED = 0x74, 0x53, 0xEE
MARKS = (0x0E0C9000, 0x0E0CA000, 0x0E0D0000, 0x0E0D8000, 0x0E0DE000)
BLOCK = 32
FLASH_CAP = 2 * 94212                                     # ko1_flash.sanity_check: an image over twice the stock size is refused
FAR_AT = 14                                               # the two nops: after movw, movt (4 + 4), ldrb, cmp, beq (2 + 2 + 2)
BROKEN = ("cmd", "bound", "index", "value", "tag", "count")


def value(a):
    return 0x5A000000 | (a >> 8) & 0xFFFFFF


def block(a, broken=None):
    """The marker at a: movw r0, #lo; movt r0, #hi; bx lr; "SPACE"; the page byte; zeros to 32 bytes (hand-encoded: T3 movw / movt, T1 bx)."""
    v = value(a) ^ (1 if broken == "value" else 0)
    code = _movw_t(0, v & 0xFFFF, top=False) + _movw_t(0, v >> 16, top=True) + bytes.fromhex("7047")
    return code + b"SPACE" + bytes([a >> 12 & 0xFF]) + b"\x00" * (BLOCK - len(code) - 6)


def _movw_t(rd, imm16, top):
    """Thumb-2 MOVW (T3) / MOVT (T1): imm16 = imm4:i:imm3:imm8."""
    imm4, i, imm3, imm8 = imm16 >> 12, imm16 >> 11 & 1, imm16 >> 8 & 7, imm16 & 0xFF
    hw1 = (0xF2C0 if top else 0xF240) | i << 10 | imm4
    hw2 = imm3 << 12 | rd << 8 | imm8
    return struct.pack("<HH", hw1, hw2)


def lines(broken=None):
    """The stub. r2 = the reply buffer; r4 = the index across the call (pushed); every branch local, the far one patched in at build time."""
    n = len(MARKS) + (8 if broken == "bound" else 0)
    L = ["sp_:", f"movw r2, #{REPLY & 0xFFFF:#x}", f"movt r2, #{REPLY >> 16:#x}", "ldrb r3, [r2, #5]", f"cmp r3, #{(CMD + 1) if broken == 'cmd' else CMD:#x}", "beq go",
         "nop", "nop",                                                   # -> b.w the old group-6 handler (encoded at build time)
         "go:", "push {r4, lr}", "ldrb r4, [r2, #6]", f"cmp r4, #{n}", "bhs bad"]
    for k, a in enumerate(MARKS):
        tgt = MARKS[(k + 1) % len(MARKS)] if broken == "index" and k == 1 else a
        L += [f"cmp r4, #{k}", f"bne n{k}", f"movw r3, #{(tgt | 1) & 0xFFFF:#x}", f"movt r3, #{tgt >> 16:#x}", "b call", f"n{k}:"]
    L += ([] if broken == "bound" else ["b bad"]) + [
          "call:", "blx r3",
          f"movw r2, #{REPLY & 0xFFFF:#x}", f"movt r2, #{REPLY >> 16:#x}",
          f"movs r3, #{MARK:#x}", "strb r3, [r2, #6]", "nop" if broken == "tag" else "strb r4, [r2, #7]",
          "strb r0, [r2, #8]", "lsrs r0, r0, #8", "strb r0, [r2, #9]", "lsrs r0, r0, #8", "strb r0, [r2, #10]", "lsrs r0, r0, #8", "strb r0, [r2, #11]",
          "b fin",
          "bad:", f"movs r3, #{MARK:#x}", "strb r3, [r2, #6]", f"movs r3, #{REFUSED:#x}", "strb r3, [r2, #7]", "movs r3, #0", "strb r3, [r2, #8]",
          "strb r3, [r2, #9]", "strb r3, [r2, #10]", "strb r3, [r2, #11]",
          "fin:", f"movs r3, #{len(MARKS) + (1 if broken == 'count' else 0)}", "strb r3, [r2, #12]", "pop {r4, pc}"]
    return L


STORED_HEX = "46f60852c2f200325379742b01d000bf00bf10b59479052c33d2002c04d149f20103c0f60c631ce0012c04d14af20103c0f60c6315e0022c04d140f20103c0f60d630ee0032c04d148f20103c0f60d6307e0042c04d14ef20103c0f60d6300e00fe0984746f60852c2f2003253239371d4711072000a5072000a9072000ad07208e053239371ee23d3710023137253729372d3720523137310bd"
# (the assembled stub, so a build needs no keystone; `rx_space_probe.py asm` checks it against lines())


def ks_asm(L, addr=0x0E0C8800):
    from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB
    return bytes(Ks(KS_ARCH_ARM, KS_MODE_THUMB).asm("\n".join(L), addr)[0])


def body(broken=None):
    if broken is None and STORED_HEX:
        return bytes.fromhex(STORED_HEX)
    return ks_asm(lines(broken))


def load(path):
    base, img = ko1_flash.load_hex(path)
    if base != IMAGE_BASE:
        raise SystemExit(f"{path}: not a dongle radio core (base {base:#x})")
    return bytes(img)


def _rd(data, a, n):
    return bytes(data[a - IMAGE_BASE:a - IMAGE_BASE + n])


def _bl(src, dst):
    b = rr.enc_bw(src, dst)
    return b[:2] + struct.pack("<H", struct.unpack("<H", b[2:])[0] | 0x4000)


def locate(data):
    """-> dict(target, at). Refuses an image that already reaches past its last page (this must be the last appending pass) or carries the probe."""
    if len(data) < STOCK_LEN:
        raise SystemExit("not a dongle radio core (too short)")
    if IMAGE_BASE + len(data) > PAGE_END:
        raise SystemExit(f"the image already reaches {IMAGE_BASE + len(data):#x}, past {PAGE_END:#x}: rxspaceprobe must be the last appending post-pass")
    hw1, hw2 = struct.unpack("<HH", _rd(data, SITE_CMD, 4))
    target = rr.bl_target(hw1, hw2, SITE_CMD)
    if target is None or hw2 & 0xD000 != 0xD000:
        raise SystemExit(f"the group-6 call at {SITE_CMD:#x} is not a bl ({_rd(data, SITE_CMD, 4).hex()})")
    if _rd(data, target, FAR_AT) == body()[:FAR_AT]:
        raise SystemExit("already carries the space probe")
    if not (target == STOCK_GROUP6 or 0x0E0C8000 <= target < rr.PAGE_END):
        raise SystemExit(f"the group-6 call goes to {target:#x}: neither the stock handler nor a tail in the last page")
    return dict(target=target, at=(IMAGE_BASE + len(data) + 15) & ~15)


def stub(loc, broken=None):
    s = bytearray(body(broken))
    if s[FAR_AT:FAR_AT + 4] != bytes.fromhex("00bf00bf"):
        raise SystemExit("the stub's far-branch slot is not where it is expected")
    s[FAR_AT:FAR_AT + 4] = rr.enc_bw(loc["at"] + FAR_AT, loc["target"])
    return bytes(s)


def build(data, broken=None):
    loc = locate(data)
    s = stub(loc, broken)
    if loc["at"] + len(s) > PAGE_END:
        raise SystemExit(f"no room for the space-probe stub below {PAGE_END:#x}")
    img = bytearray(data)
    img[SITE_CMD - IMAGE_BASE:SITE_CMD - IMAGE_BASE + 4] = _bl(SITE_CMD, loc["at"])
    img += b"\xff" * (loc["at"] - IMAGE_BASE - len(img)) + s
    for a in MARKS:
        img += b"\xff" * (a - IMAGE_BASE - len(img)) + block(a, broken)
    assert len(img) <= FLASH_CAP
    return bytes(img), loc, s


def make_spec(path):
    data = load(path)
    img, loc, s = build(data)
    app = [{"address": f"0x{loc['at']:08X}", "bytes": s.hex(), "length": len(s)}] + [{"address": f"0x{a:08X}", "bytes": block(a).hex(), "length": BLOCK} for a in MARKS]
    return {"profile": "RXSPACEPROBE", "image_base": f"0x{IMAGE_BASE:08X}", "stock_sha256": hashlib.sha256(open(path, "rb").read()).hexdigest(), "mode": "pass",
            "image_length": len(data),
            "edits": [{"address": f"0x{SITE_CMD:08X}", "expected_old_bytes": _rd(data, SITE_CMD, 4).hex(), "new_bytes": _bl(SITE_CMD, loc["at"]).hex(),
                       "reason": f"protocol thread, group 6: the space probe (cmd {CMD:#x}), then {loc['target']:#x}"}],
            "appended": app}


# ------------------------------------------------------------------------------------------------ reference model and checks
def model(index, tag_byte=None):
    """-> reply bytes [6..13): 'S', index or 0xEE, the marker's value LE (0 refused), the marker count."""
    if 0 <= index < len(MARKS):
        return bytes([MARK, index]) + struct.pack("<I", value(MARKS[index])) + bytes([len(MARKS)])
    return bytes([MARK, REFUSED]) + bytes(4) + bytes([len(MARKS)])


def check_image(base, out, F, exact=True):
    """The output against the base: the one call redirected, the stub, 0xFF, the markers at their addresses and nothing else; every marker on the real
    code; the stub on every index (each valid one calls exactly its marker, nothing else is called); every other command passes on untouched."""
    import tempfile
    import sof_servo_model as sm
    from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_WRITE
    import unicorn.arm_const as C
    loc = locate(base)
    s = stub(loc)
    want = bytearray(base)
    want[SITE_CMD - IMAGE_BASE:SITE_CMD - IMAGE_BASE + 4] = _bl(SITE_CMD, loc["at"])
    want += b"\xff" * (loc["at"] - IMAGE_BASE - len(want)) + s
    for a in MARKS:
        want += b"\xff" * (a - IMAGE_BASE - len(want)) + block(a)
    if exact and bytes(out) != bytes(want):
        diff = [hex(IMAGE_BASE + k) for k in range(min(len(out), len(want))) if out[k] != want[k]][:4]
        F(f"the image is not the base + the redirected call + stub + 0xFF + markers: first differences {diff}, lengths {len(out)} / {len(want)}")
    if len(out) > FLASH_CAP:
        F(f"the image ({len(out)} bytes) is over the flasher's limit ({FLASH_CAP})")
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "image.hex")
        ko1_flash.write_hex(p, IMAGE_BASE, out)
        d = sm.DongleCode(p)
    uc = d.uc
    uc.mem_write(loc["target"], bytes.fromhex("4ff0ff337047"))           # mvn r3, #0; bx lr: "the old handler ran"
    calls, writes = [], []
    for a in MARKS:
        uc.hook_add(UC_HOOK_CODE, lambda u, x, sz, _, a=a: calls.append(a), begin=a, end=a)
    uc.hook_add(UC_HOOK_MEM_WRITE, lambda u, acc, x, sz, v, _: writes.append(x))
    n = 0
    for a in MARKS:                                                      # each marker alone
        uc.reg_write(C.UC_ARM_REG_R0, 0)
        d.call(a)
        if uc.reg_read(C.UC_ARM_REG_R0) != value(a):
            F(f"the marker at {a:#x} returns {uc.reg_read(C.UC_ARM_REG_R0):#x}, want {value(a):#x}")
        n += 1
    keep = {f"r{j}": 0x1000 * j + 5 for j in range(4, 12)}
    for idx in list(range(len(MARKS) + 3)) + [0x7F, 0x80, 0xEE, 0xFF]:   # the command, every index
        uc.mem_write(REPLY, bytes(64))
        uc.mem_write(REPLY, bytes([0xA0, 0, 0, 2, 6, CMD, idx]))
        for r, v in keep.items():
            uc.reg_write(getattr(C, "UC_ARM_REG_" + r.upper()), v)
        calls.clear(), writes.clear()
        try:
            d.call(loc["at"])
        except Exception as x:
            F(f"cmd {CMD:#x} index {idx}: fault {x}")
            continue
        rep = bytes(uc.mem_read(REPLY, 16))
        want_rep = model(idx)
        want_calls = [MARKS[idx]] if idx < len(MARKS) else []
        stray = [hex(x) for x in writes if not (REPLY + 6 <= x < REPLY + 13 or 0x2303D000 <= x < 0x2303E000)]
        if rep[6:13] != want_rep or calls != want_calls or stray or any(uc.reg_read(getattr(C, "UC_ARM_REG_" + r.upper())) != v for r, v in keep.items()):
            F(f"cmd {CMD:#x} index {idx}: reply {rep[6:13].hex()} want {want_rep.hex()}; called {[hex(c) for c in calls]} want {[hex(c) for c in want_calls]}; stray writes {stray[:3]}")
        n += 1
    for c in [x for x in range(256) if x != CMD][::5] + [CMD - 1, CMD + 1, 0x6D, 0x6E, 0x6F, 0x70, 0x71]:   # every other command: the old handler, untouched
        req = bytes([0xA0, 0, 0, 3, 6, c, 1, 2, 3])
        uc.mem_write(REPLY, bytes(64))
        uc.mem_write(REPLY, req)
        calls.clear(), writes.clear()
        d.call(loc["at"])
        rep = bytes(uc.mem_read(REPLY, 16))
        if uc.reg_read(C.UC_ARM_REG_R3) != 0xFFFFFFFF or rep[:len(req)] != req or calls or [x for x in writes if not 0x2303D000 <= x < 0x2303E000]:
            F(f"cmd {c:#x}: not passed on untouched (r3 {uc.reg_read(C.UC_ARM_REG_R3):#x}, reply {rep[:len(req)].hex()}, marker calls {calls})")
        n += 1
    return n


def check(inp, outp):
    base, out = load(inp), load(outp)
    fails = []
    n = check_image(base, out, fails.append)
    for f in fails[:20]:
        print("  [FAIL]", f)
    if not fails:
        loc = locate(base)
        print(f"  [PASS] space probe: {n} cases on the real code; stub {len(stub(loc))} bytes at {loc['at']:#x} (other commands to {loc['target']:#x}); "
              f"markers at {', '.join(f'{a:#x}' for a in MARKS)}; image {len(out)} bytes (limit {FLASH_CAP})")
    print("RESULT:", "PASS" if not fails else "FAIL")
    return 1 if fails else 0


def mutations(inp):
    base = load(inp)
    missed = 0
    for m in BROKEN:
        img, _, _ = build(base, m)
        fails = []
        try:
            check_image(base, img, fails.append, exact=False)          # behaviour only: the byte comparison would catch every mutation trivially
        except Exception as x:
            fails.append(f"crash: {x}")
        print(f"  mutation {m:6s}: {len(fails):3d} failures" + (f"   ({fails[0][:100]})" if fails else "   <- NOT CAUGHT"))
        missed += not fails
    return missed


def asm_check():
    got = ks_asm(lines()).hex()
    print(f"  stub: {'ok' if got == STORED_HEX else 'DIFFERS ' + got}")
    return got != STORED_HEX


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("spec", "check", "asm", "build"))
    ap.add_argument("inp", nargs="?")
    ap.add_argument("out", nargs="?")
    ap.add_argument("-o", "--output")
    ap.add_argument("--mutations", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "asm":
        return 1 if asm_check() else 0
    if a.cmd == "spec":
        s = make_spec(a.inp)
        with open(a.output, "w") as f:
            json.dump(s, f, indent=1)
        print(f"wrote {a.output}: {s['edits'][-1]['reason']}")
        return 0
    if a.cmd == "build":
        img, loc, s = build(load(a.inp))
        ko1_flash.write_hex(a.output, IMAGE_BASE, img)
        print(f"wrote {a.output}: stub {len(s)} bytes at {loc['at']:#x}, markers to {MARKS[-1] + BLOCK:#x} ({len(img)} bytes)")
        return 0
    rc = check(a.inp, a.out)
    if a.mutations:
        rc |= 1 if mutations(a.inp) else 0
    return rc


if __name__ == "__main__":
    sys.exit(main())
