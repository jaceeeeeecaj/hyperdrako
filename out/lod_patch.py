#!/usr/bin/env python3
"""lod_patch.py -- LOD (lift-off distance) research/fix patch for the KO-ONE stock firmware v01.09.02.05.

Stock behaviour (see README_lod.md):
  * The protocol "set LOD" case (group 1 cmd 0x08, 0x0E06F2DA) accepts only codes whose low
    7 bits are 1, 2 or 7 and answers 0xA2 to anything else.
  * The sensor-worker LOD handler (message type 5, 0x0E07D09E) writes page 0x18 reg 0x7A:
    code 2 -> 0x8F, other bit7-clear codes -> 0x85, 0x87 -> 0x00, other bit7 codes -> nothing.
  * Message type 11 (0x0E07D208, posted by group 1 GET cmd 0x96) reads sensor reg 0x07
    (SQUAL) into 0x2300BD21, which cmd 0x96 returns: a hidden "surface quality" query.

What this patch adds (all same-size, in place; ~124 changed bytes):
  1. Persistent raw LOD: ANY saved code 0..255 is accepted and written to 0x18:0x7A verbatim,
     except the panel presets: 1 -> 1 mm (0x85), 2 -> 2 mm (0x8F), 0x87 -> 0.7 mm (0x00).
     --lod1/--lod2 change what codes 1/2 write.
  2. Register POKE: "set LOD" with length 4 (profile, page, reg, value), is posted to the
     sensor worker (message type 5 with arg page<<16|reg<<8|value) which does
     0x7F<-page, reg<-value, 0x7F<-0.  Not stored anywhere: a power cycle undoes it.
  3. Register PEEK (page 0): "set LOD" with length 3 (profile, reg, 0), selects which page-0
     register message type 11 reads (default 0x07 = SQUAL, so stock behaviour is kept);
     GET cmd 0x96 then returns it.

Code that was replaced is either rewritten with identical behaviour (LOD handler, type-11
read with default selector) or dead on this mouse (the backend-2 branch of the protocol case,
0x0E06F2EA..0x0E06F31B: the PAW3950 backend is 3).

Usage
  lod_patch.py spec  [--base AB|A|B|none] [--lod1 0xNN] [--lod2 0xNN] [-o spec.json]
  lod_patch.py table <hex> [-o csv]      all 256 LOD codes through the real handler (Unicorn)
  lod_patch.py check <stock.hex> <patched.hex> [--lod1 ..] [--lod2 ..]
"""
import argparse, csv, json, os, random, struct, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
SPEC_DIR = os.path.join(sys._MEIPASS, "out") if hasattr(sys, "_MEIPASS") else HERE

STOCK_SHA = "fd5bc42050cfc26d5e415fe208dd44560ed09ffe512a030f870a546459ae95d6"
IMAGE_BASE = 0x0E067000
WRITE_REG = 0x0E06BDB8
READ_REG = 0x0E06BE28
POSTER_LOD = 0x0E07C8D4         # posts message type 5 (arg r0) to the sensor worker
WORKER_ENTRY = 0x0E07CED2
WORKER_EXIT = 0x0E07CFCA
CACHE_LOD = 0x2300BD28
SQUAL_BYTE = 0x2300BD21
PEEK_SEL = 0x2300BD2E           # spare byte (no references in stock): (reg - 7) & 0xFF
LOD2_IMM = 0x0E07D0BA           # "moveq r1,#0x8f" (imm is byte 0)
LOD1_IMM = 0x0E07D0B4           # "moveq r1,#0x85"
PROTO_ENTRY = 0x0E06F2DA
PROTO_REJECT = 0x0E06EECA
PROTO_ACCEPT = 0x0E06F31C
PROTO_DONE = 0x0E06F324         # reply without persisting (used by poke/peek)
PKT = 0x23009CE4
BACKEND = 0x23009D24
PROFILES = 0x230064F0

# (region, address, stock bytes, new bytes, stock insn, new insn decoded standalone)
EDIT_TABLE = [
    ('worker_lod', 0x0E07D0A0, '2f49', 'ff2a', 'ldr r1, [pc, #0xbc]', 'cmp r2, #0xff'),
    ('worker_lod', 0x0E07D0A2, 'd3b2', '10d8', 'uxtb r3, r2', 'bhi #0xe07d0c6'),
    ('worker_lod', 0x0E07D0A4, '1206', '2272', 'lsls r2, r2, #0x18', 'strb r2, [r4, #8]'),
    ('worker_lod', 0x0E07D0A6, '0b70', '1821', 'strb r3, [r1]', 'movs r1, #0x18'),
    ('worker_lod', 0x0E07D0A8, '03f0', '7f20', 'and r3, r3, #0x7f', 'movs r0, #0x7f'),
    ('worker_lod', 0x0E07D0AA, '7f030ed4', 'eef785fe', 'lsls r7, r7, #0xd', 'bl #0xe06bdb8'),
    ('worker_lod', 0x0E07D0AE, '022b', '217a', 'cmp r3, #2', 'ldrb r1, [r4, #8]'),
    ('worker_lod', 0x0E07D0B0, '4ff0', '0129', 'mov.w r1, #0x18', 'cmp r1, #1'),
    ('worker_lod', 0x0E07D0B2, '1801', '08bf', 'lsls r0, r3, #4', 'it eq'),
    ('worker_lod', 0x0E07D0B4, '4ff0', '8521', 'mov.w r0, #0x7f', 'movs r1, #0x85'),
    ('worker_lod', 0x0E07D0B6, '7f00', '0229', 'lsls r7, r7, #1', 'cmp r1, #2'),
    ('worker_lod', 0x0E07D0B8, '04d1', '08bf', 'bne #0xe07d0c4', 'it eq'),
    ('worker_lod', 0x0E07D0BA, 'eef7', '8f21', 'bl #0xe06bdb8', 'movs r1, #0x8f'),
    ('worker_lod', 0x0E07D0BC, '7dfe', '8729', 'cdp2 p1, #7, c2, c13, c15, #4', 'cmp r1, #0x87'),
    ('worker_lod', 0x0E07D0BE, '8f21', '08bf', 'movs r1, #0x8f', 'it eq'),
    ('worker_lod', 0x0E07D0C0, '7a20', '0021', 'movs r0, #0x7a', 'movs r1, #0'),
    ('worker_lod', 0x0E07D0C2, 'e3e7', '7a20', 'b #0xe07d08c', 'movs r0, #0x7a'),
    ('worker_lod', 0x0E07D0C4, 'eef7', 'e2e7', 'bl #0xe06bdb8', 'b #0xe07d08c'),
    ('worker_lod', 0x0E07D0C6, '78fe8521', 'c2f30741', 'cdp2 p1, #7, c2, c8, c5, #4', 'ubfx r1, r2, #0x10, #8'),
    ('worker_lod', 0x0E07D0CA, 'f9e7', '7f20', 'b #0xe07d0c0', 'movs r0, #0x7f'),
    ('worker_lod', 0x0E07D0CC, '072b7ff4', 'eef774fe', 'cmp r3, #7', 'bl #0xe06bdb8'),
    ('worker_lod', 0x0E07D0D0, '7caf', '029a', 'add r7, sp, #0x1f0', 'ldr r2, [sp, #8]'),
    ('worker_lod', 0x0E07D0D2, '18217f20', 'c2f30720', 'movs r1, #0x18', 'ubfx r0, r2, #8, #8'),
    ('worker_lod', 0x0E07D0D6, 'eef7', 'd1b2', 'bl #0xe06bdb8', 'uxtb r1, r2'),
    ('worker_lod', 0x0E07D0D8, '6ffe', 'd8e7', 'cdp2 p1, #6, c2, c15, c0, #0', 'b #0xe07d08c'),
    ('worker_read', 0x0E07D20A, '0720', '487b', 'movs r0, #7', 'ldrb r0, [r1, #0xd]'),
    ('worker_read', 0x0E07D20C, 'eef7', '0730', 'bl #0xe06be28', 'adds r0, #7'),
    ('worker_read', 0x0E07D20E, '0cfedbe6', 'eef70bfe', 'mcr2 p6, #0, lr, c12, c11, #6', 'bl #0xe06be28'),
    ('worker_read', 0x0E07D212, '00bf', 'dae6', 'nop', 'b #0xe07cfca'),
    ('proto_poke', 0x0E06F2EA, 'e279', '032a', 'ldrb r2, [r4, #7]', 'cmp r2, #3'),
    ('proto_poke', 0x0E06F2EC, '022a', '16d1', 'cmp r2, #2', 'bne #0xe06f31c'),
    ('proto_poke', 0x0E06F2EE, '1bd1', 'e078', 'bne #0xe06f328', 'ldrb r0, [r4, #3]'),
    ('proto_poke', 0x0E06F2F0, 'd626', '0428', 'movs r6, #0xd6', 'cmp r0, #4'),
    ('proto_poke', 0x0E06F2F2, '3448', '09d0', 'ldr r0, [pc, #0xd0]', 'beq #0xe06f308'),
    ('proto_poke', 0x0E06F2F4, '5d1e', '0328', 'subs r5, r3, #1', 'cmp r0, #3'),
    ('proto_poke', 0x0E06F2F6, '06fb', '1dd1', 'mla r0, r6, r5, r0', 'bne #0xe06f334'),
    ('proto_poke', 0x0E06F2F8, '0500', 'e079', 'movs r5, r0', 'ldrb r0, [r4, #7]'),
    ('proto_poke', 0x0E06F2FA, '80f8', '0738', 'strb.w r2, [r0, #0x59]', 'subs r0, #7'),
    ('proto_poke', 0x0E06F2FC, '5920314a', '4bf62e53', 'movs r0, #0x59', 'movw r3, #0xbd2e'),
    ('proto_poke', 0x0E06F300, '013b1079', 'c2f20033', 'subs r3, #1', 'movt r3, #0x2300'),
    ('proto_poke', 0x0E06F304, '8342', '1870', 'cmp r3, r0', 'strb r0, [r3]'),
    ('proto_poke', 0x0E06F306, '09d1', '0de0', 'bne #0xe06f31c', 'b #0xe06f324'),
    ('proto_poke', 0x0E06F308, '4968', 'e079', 'ldr r1, [r1, #4]', 'ldrb r0, [r4, #7]'),
    ('proto_poke', 0x0E06F30A, '39b1', '237a', 'cbz r1, #0xe06f31c', 'ldrb r3, [r4, #8]'),
    ('proto_poke', 0x0E06F30C, '8969', '627a', 'ldr r1, [r1, #0x18]', 'ldrb r2, [r4, #9]'),
    ('proto_poke', 0x0E06F30E, '29b1', '0004', 'cbz r1, #0xe06f31c', 'lsls r0, r0, #0x10'),
    ('proto_poke', 0x0E06F310, 'd62000fb', '40ea0320', 'movs r0, #0xd6', 'orr.w r0, r0, r3, lsl #8'),
    ('proto_poke', 0x0E06F314, '0322', '1043', 'movs r2, #3', 'orrs r0, r2'),
    ('proto_poke', 0x0E06F316, '92f85900', '0df0ddfa', 'ldrb.w r0, [r2, #0x59]', 'bl #0xe07c8d4'),
    ('proto_poke', 0x0E06F31A, '8847', '03e0', 'blx r1', 'b #0xe06f324'),
    ('proto_jump', 0x0E06F330, '032a', 'dbe7', 'cmp r2, #3', 'b #0xe06f2ea'),
    ('proto_gate', 0x0E06F342, '7ff4c2ad', 'aff30080', 'bne.w #0xe06eeca', 'nop.w'),
]


def load_image(path):
    from ko1_flash import load_hex
    base, img = load_hex(path)
    if base != IMAGE_BASE:
        sys.exit(f"{path}: image base 0x{base:08X}, expected 0x{IMAGE_BASE:08X}")
    return bytes(img)


# ------------------------------------------------------------------ spec generation
def make_edits(lod1=None, lod2=None):
    edits = []
    for region, a, old, new, before, after in EDIT_TABLE:
        nb = bytearray.fromhex(new)
        if a == LOD2_IMM and lod2 is not None:
            nb[0] = lod2; after = "movs r1, #0x%x" % lod2
        if a == LOD1_IMM and lod1 is not None:
            nb[0] = lod1; after = "movs r1, #0x%x" % lod1
        ob = bytes.fromhex(old)
        k = 0
        while k < len(ob):                      # only differing bytes, as maximal runs
            if ob[k] == nb[k]:
                k += 1; continue
            j = k
            while j < len(ob) and ob[j] != nb[j]:
                j += 1
            edits.append(dict(fn=region, address="0x%08X" % (a + k), offset=a + k - IMAGE_BASE,
                              expected_old_bytes=ob[k:j].hex(), new_bytes=bytes(nb[k:j]).hex(),
                              encoding="INSN" if k == 0 else "PAD",
                              instruction_before=before, instruction_after=after,
                              sensor_effect={"worker_lod": "type-5 handler: LOD presets, raw LOD, poke",
                                             "worker_read": "type-11 handler: read selected page-0 reg",
                                             "proto_poke": "protocol: poke / peek-select packets",
                                             "proto_jump": "protocol: route backend 3 via poke check",
                                             "proto_gate": "protocol: accept every LOD code 0..255"}[region],
                              reason="LOD research patch"))
            k = j
    return edits


def cmd_spec(a):
    if a.lod1 in (2, 0x87) or a.lod2 == 0x87:
        sys.exit("--lod1 cannot be 0x02 or 0x87 and --lod2 cannot be 0x87: the handler checks the presets "
                 "in a chain (1 -> lod1, then 2 -> lod2, then 0x87 -> 0x00), so those values would be "
                 "turned into another preset.")
    edits = make_edits(a.lod1, a.lod2)
    base = {"profile": "none", "edits": [], "expected_write_log_differences": 0}
    if a.base.lower() != "none":
        base = json.load(open(os.path.join(SPEC_DIR, f"patch_spec_{a.base.upper()}.json")))
    name = (a.base.upper() if a.base.lower() != "none" else "") + "LOD"
    if a.lod1 is not None and a.lod1 != 0x85:
        name += "_1x%02X" % a.lod1
    if a.lod2 is not None and a.lod2 != 0x8F:
        name += "_2x%02X" % a.lod2
    all_edits = [dict(e, profile=name) for e in base["edits"]] + [dict(e, profile=name) for e in edits]
    spec = {"profile": name, "image_base": "0x%08X" % IMAGE_BASE, "image_size": 150740,
            "stock_sha256": STOCK_SHA,
            "stock_bin_sha256": "b7196dca4c75aa9639e0f0b97f927ca47e6a86d20cfe216c1f5e0fe13a773c21",
            "edit_count": len(all_edits),
            "byte_count": sum(len(bytes.fromhex(e["new_bytes"])) for e in all_edits),
            "expected_write_log_differences": base["expected_write_log_differences"],
            "lod": {"version": 3,
                    "raw_mode": "any code -> 0x18:0x7A = code, except 1/2/0x87 presets",
                    "poke": "set LOD len 4: [6]=profile [7]=page [8]=reg [9]=value",
                    "peek": "set LOD len 3: [6]=profile [7]=page-0 reg [8]=0; GET 1/0x96 returns it",
                    "preset_1mm": "0x%02X" % (a.lod1 if a.lod1 is not None else 0x85),
                    "preset_2mm": "0x%02X" % (a.lod2 if a.lod2 is not None else 0x8F)},
            "edits": all_edits}
    out = a.output or f"patch_spec_{name}.json"
    with open(out, "w") as f:
        json.dump(spec, f, indent=1); f.write("\n")
    print(f"wrote {out}: profile {name}, {len(all_edits)} edits, {spec['byte_count']} bytes")


# ------------------------------------------------------------------ emulation
def _uc(img):
    from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS
    uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
    uc.mem_map(IMAGE_BASE, (len(img) + 0xFFFF) & ~0xFFFF)
    uc.mem_write(IMAGE_BASE, img)
    uc.mem_map(0x23000000, 0x40000)
    return uc


def run_worker(img, mtype, arg, peek_sel=None):
    """Post {mtype, arg} into the real worker dispatch. Returns (writes, reads, ram)."""
    from unicorn import UC_HOOK_CODE
    from unicorn.arm_const import (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
                                   UC_ARM_REG_R12, UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC,
                                   UC_ARM_REG_R5)
    uc = _uc(img)
    sp = 0x23030000
    uc.mem_write(sp + 4, struct.pack("<III", mtype, arg & 0xFFFFFFFF, 0))
    uc.mem_write(CACHE_LOD, b"\x5a")
    uc.mem_write(SQUAL_BYTE, b"\x5a")
    if peek_sel is not None:
        uc.mem_write(PEEK_SEL, bytes([peek_sel]))
    uc.reg_write(UC_ARM_REG_SP, sp)
    uc.reg_write(UC_ARM_REG_R5, 0)
    writes, reads, st = [], [], {"page": 0}

    def clobber(u):
        for rr, junk in ((UC_ARM_REG_R0, 1), (UC_ARM_REG_R1, 0xDEADBEEF), (UC_ARM_REG_R2, 0xCAFEF00D),
                         (UC_ARM_REG_R3, 0x0BADC0DE), (UC_ARM_REG_R12, 0x12121212)):
            u.reg_write(rr, junk)

    def hook(u, addr, sz, _):
        if addr == WRITE_REG:
            r, v = u.reg_read(UC_ARM_REG_R0) & 0xFF, u.reg_read(UC_ARM_REG_R1) & 0xFF
            if r == 0x7F:
                st["page"] = v
            writes.append((None if r == 0x7F else st["page"], r, v))
        elif addr == READ_REG:
            r, out = u.reg_read(UC_ARM_REG_R0), u.reg_read(UC_ARM_REG_R1)
            reads.append((st["page"], r & 0x7F))
            u.mem_write(out, bytes([(r & 0x7F) ^ 0xA5]))
        else:
            return
        clobber(u)
        u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR) | 1)
    uc.hook_add(UC_HOOK_CODE, hook, begin=WRITE_REG, end=READ_REG + 1)
    uc.emu_start(WORKER_ENTRY | 1, WORKER_EXIT, count=10000)
    if uc.reg_read(UC_ARM_REG_PC) != WORKER_EXIT:
        raise RuntimeError("worker did not reach the common exit (type %d arg 0x%X)" % (mtype, arg))
    return writes, reads, {"cache": uc.mem_read(CACHE_LOD, 1)[0], "squal": uc.mem_read(SQUAL_BYTE, 1)[0]}


def run_handler(img, code):          # kept for `table`
    w, _, ram = run_worker(img, 5, code)
    return w, ram["cache"]


def run_protocol(img, payload, profile=1, backend=3):
    """Feed group 1 cmd 0x08 with [3]=len(payload)+1, [6]=profile, [7..]=payload.
    Returns dict(result=accept|reject|done, stored=profile byte, posted=[args], peek=byte)."""
    from unicorn import UC_HOOK_CODE
    from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R4, UC_ARM_REG_SP, UC_ARM_REG_PC, UC_ARM_REG_LR
    uc = _uc(img)
    pkt = bytearray(16)
    pkt[3], pkt[4], pkt[5], pkt[6] = len(payload) + 1, 1, 8, profile
    pkt[7:7 + len(payload)] = bytes(payload)
    uc.mem_write(PKT, bytes(pkt))
    uc.mem_write(BACKEND, struct.pack("<BxxxI", backend, 0))
    uc.mem_write(PROFILES + 4, bytes([profile - 1]))
    slot = PROFILES + 0xD6 * (profile - 1) + 0x59
    uc.mem_write(slot, b"\x5a")
    uc.mem_write(PEEK_SEL, b"\x00")
    uc.reg_write(UC_ARM_REG_R4, PKT)
    uc.reg_write(UC_ARM_REG_SP, 0x23030000)
    res = {"posted": []}
    stops = {PROTO_REJECT: "reject", PROTO_ACCEPT: "accept", PROTO_DONE: "done"}

    def hook(u, addr, sz, _):
        if addr in stops:
            res["result"] = stops[addr]; u.emu_stop()
        elif addr == POSTER_LOD:
            res["posted"].append(u.reg_read(UC_ARM_REG_R0))
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR) | 1)
    uc.hook_add(UC_HOOK_CODE, hook)
    uc.emu_start(PROTO_ENTRY | 1, 0, count=300)
    if "result" not in res:
        raise RuntimeError("protocol case did not finish for %s" % bytes(payload).hex())
    res["stored"] = uc.mem_read(slot, 1)[0]
    res["peek"] = uc.mem_read(PEEK_SEL, 1)[0]
    return res


def lod_value(log):
    v = None
    for page, r, val in log:
        if page == 0x18 and r == 0x7A:
            v = val
    return v


def truth_table(img):
    rows = []
    for code in range(256):
        log, cache = run_handler(img, code)
        rows.append(dict(code="0x%02X" % code, cache="0x%02X" % cache,
                         reg_18_7A=("0x%02X" % lod_value(log)) if lod_value(log) is not None else "-",
                         writes=" ".join(("%02X:%02X=%02X" % (p, r, v)) if p is not None
                                         else ("page=%02X" % v) for p, r, v in log),
                         ends_on_page0="yes" if (not log or log[-1] == (None, 0x7F, 0)) else "NO"))
    return rows


def expected(code, patched, lod1=0x85, lod2=0x8F):
    if not patched:
        if code & 0x80:
            return 0x00 if code == 0x87 else None
        return 0x8F if code == 2 else 0x85
    # patched: the saved code IS the register value, except the three panel presets
    v = code
    if v == 1:
        v = lod1
    if v == 2:
        v = lod2
    if v == 0x87:
        v = 0
    return v


def proto_expected(code, patched):
    low = code & 0x7F
    return patched or low in (1, 2, 7)


def cmd_table(a):
    rows = truth_table(load_image(a.hex))
    f = open(a.output, "w", newline="") if a.output else sys.stdout
    w = csv.DictWriter(f, fieldnames=list(rows[0]))
    w.writeheader(); w.writerows(rows)
    if a.output:
        f.close(); print(f"wrote {a.output}")


def cmd_check(a):
    s, p = load_image(a.stock), load_image(a.patched)
    lod1 = a.lod1 if a.lod1 is not None else 0x85
    lod2 = a.lod2 if a.lod2 is not None else 0x8F
    fails = []
    F = fails.append
    # 1. LOD codes through the worker
    for code in range(256):
        ls, _, rs = run_worker(s, 5, code)
        lp, _, rp = run_worker(p, 5, code)
        if lod_value(ls) != expected(code, False):
            F(f"stock worker 0x{code:02X}: {lod_value(ls)}")
        if lod_value(lp) != expected(code, True, lod1, lod2):
            F(f"patched worker 0x{code:02X}: 0x18:0x7A={lod_value(lp)}")
        if rs["cache"] != code or rp["cache"] != code:
            F(f"worker 0x{code:02X}: cache stock 0x{rs['cache']:02X} patched 0x{rp['cache']:02X}")
        if [x[1] for x in lp] != [0x7F, 0x7A, 0x7F] or lp[0] != (None, 0x7F, 0x18) or lp[-1] != (None, 0x7F, 0):
            F(f"patched worker 0x{code:02X}: sequence {lp}")
        if code in (1, 2, 0x87) and (lod1, lod2) == (0x85, 0x8F) and ls != lp:
            F(f"worker 0x{code:02X}: panel preset differs from stock")
    # 2. poke through the worker
    rnd = random.Random(3950)
    cases = [(0x0C, 0x4E, 0x08), (0x18, 0x7A, 0xBF), (0x00, 0x7A, 0x00), (0x00, 0x01, 0x00),
             (0xFF, 0xFF, 0xFF), (0x05, 0x44, 0x45)] + [tuple(rnd.randrange(256) for _ in range(3)) for _ in range(200)]
    for pg, rg, v in cases:
        arg = pg << 16 | rg << 8 | v
        if arg <= 0xFF:
            continue
        w, rd, ram = run_worker(p, 5, arg)
        if w != [(None, 0x7F, pg), (pg, rg, v) if rg != 0x7F else (None, 0x7F, v), (None, 0x7F, 0)]:
            F(f"poke {pg:02X}:{rg:02X}={v:02X}: {w}")
        if ram["cache"] != 0x5A:
            F(f"poke {pg:02X}:{rg:02X}={v:02X} touched the LOD cache")
    # 3. type-11 read: default selector = SQUAL in both images, selectable in patched
    for img, name in ((s, "stock"), (p, "patched")):
        w, rd, ram = run_worker(img, 11, 0, peek_sel=0)
        if w or rd != [(0, 0x07)] or ram["squal"] != 0x07 ^ 0xA5:
            F(f"{name} type-11 default: writes {w} reads {rd} squal {ram['squal']:#x}")
    for reg in range(0x80):
        w, rd, ram = run_worker(p, 11, 0, peek_sel=(reg - 7) & 0xFF)
        if w or rd != [(0, reg)] or ram["squal"] != reg ^ 0xA5:
            F(f"patched peek 0x{reg:02X}: reads {rd}")
    # 4. protocol: LOD codes, poke packets, peek-select packets
    for code in range(256):
        for img, patched in ((s, False), (p, True)):
            r = run_protocol(img, [code])
            acc = r["result"] == "accept"
            if acc != proto_expected(code, patched):
                F(f"{'patched' if patched else 'stock'} protocol LOD 0x{code:02X}: {r['result']}")
            if acc and r["stored"] != code:
                F(f"protocol LOD 0x{code:02X}: stored 0x{r['stored']:02X}")
            if not acc and r["stored"] != 0x5A:
                F(f"protocol LOD 0x{code:02X}: rejected but stored")
            if r["posted"]:
                F(f"protocol LOD 0x{code:02X}: unexpected post {r['posted']}")
    for pg, rg, v in cases[:60]:
        r = run_protocol(p, [pg, rg, v])
        if r["result"] != "done" or r["posted"] != [pg << 16 | rg << 8 | v] or r["stored"] != 0x5A:
            F(f"protocol poke {pg:02X}:{rg:02X}={v:02X}: {r}")
        rs = run_protocol(s, [pg, rg, v])
        if rs["posted"]:
            F("stock protocol posted a poke")
    for reg in (0x00, 0x07, 0x0B, 0x0C, 0x40, 0x7F):
        r = run_protocol(p, [reg, 0])
        if r["result"] != "done" or r["peek"] != (reg - 7) & 0xFF or r["posted"] or r["stored"] != 0x5A:
            F(f"protocol peek-select 0x{reg:02X}: {r}")
    # 5. other backends: nothing posted, nothing stored for poke
    r = run_protocol(p, [0x0C, 0x4E, 0x08], backend=2)
    if r["posted"]:
        F(f"backend 2 poke posted: {r}")
    diff = [IMAGE_BASE + k for k in range(len(s)) if s[k] != p[k]]
    ours = {e[1] + k for e in EDIT_TABLE for k in range(len(bytes.fromhex(e[2])))}
    print("worker: 256 LOD codes, %d pokes, 128 peeks; protocol: 256 LOD codes x2, 60 pokes, 6 peek-selects"
          % len(cases))
    print(f"bytes changed: {len(diff)} total, {sum(1 for d in diff if d in ours)} by the LOD patch")
    for f_ in fails[:25]:
        print("  FAIL", f_)
    print("RESULT:", "PASS" if not fails else f"FAIL ({len(fails)})")
    sys.exit(1 if fails else 0)


def byte_arg(s):
    v = int(s, 0)
    if not 0 <= v <= 0xFF:
        raise argparse.ArgumentTypeError("must be 0..255")
    return v


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("spec"); sp.add_argument("--base", default="none", help="A, B, AB or none")
    sp.add_argument("--lod1", type=byte_arg); sp.add_argument("--lod2", type=byte_arg)
    sp.add_argument("-o", "--output")
    t = sub.add_parser("table"); t.add_argument("hex"); t.add_argument("-o", "--output")
    c = sub.add_parser("check"); c.add_argument("stock"); c.add_argument("patched")
    c.add_argument("--lod1", type=byte_arg); c.add_argument("--lod2", type=byte_arg)
    a = ap.parse_args(argv)
    {"spec": cmd_spec, "table": cmd_table, "check": cmd_check}[a.cmd](a)


if __name__ == "__main__":
    main()
