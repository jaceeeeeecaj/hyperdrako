#!/usr/bin/env python3
"""rx_link_patch.py -- mouse side of the dock status protocol v2 (ABLODLOCKDB + status extension).

    rx_link_patch.py spec  [--base ABLODLOCKDB] [-o out/patch_spec_ABLODLOCKDBRX.json]
                                   (--base ABLODLOCKDBTRACK gives ABLODLOCKDBTRACKRX: idle tracking + status feed)
    rx_link_patch.py check STOCK_MOUSE.hex PATCHED_MOUSE.hex [--spec SPEC.json]

Protocol (out/analysis/status_packet.md; V = disassembly of mouse and receiver Cpurad, H = inferred):
  The mouse sends "report 9" -- 8 payload bytes, id + 7 status bytes -- as a radio message of type 4
  (0x0E084EA0 -> 0x0E0886A8, 5-byte fragments). The receiver Cpurad reassembles it in a type-4 buffer of exactly
  11 data bytes (0x230083A6..0x230083B0, no bounds check; the next buffer follows at 0x230083B1) and copies
  payload bytes 1..11 to the shared block the dock's app core reads. Stock bytes 1..7 are unchanged by this patch.
  v2 appends three bytes, the largest message the receiver can take:
      payload[8]  = 0xC5            magic / version 2 (a stock mouse leaves it 0: the item is zero-filled)
      payload[9]  = lock lead, us   0 = phase lock OFF; else the lead (saved-settings byte 0x2300677F * 4, 0 = default 80)
                                    (lock-OFF is bit 1 of 0x2300677E)
      payload[10] = 0x2300A95C      radio channel index (not displayed yet)
  A stock receiver never reads bytes 8..10; a stock mouse never sends them.

Edits (no radio ISR, no sensor path, no new RAM; code in the unused tail of the copy3 script body):
  1. 0x0E06E82C  `bl 0x0E084EA0` of report 9 -> `bl XS`: XS sets the message length to 11, stores the three bytes
                 behind the 8 payload bytes in the caller's stack buffer and tail-calls 0x0E084EA0 (r0 = 4, r1 = buffer).
  2. 0x0E06C07A  `bl 0x0E06E608` (periodic report 0x19, every 2000 ticks of the timer function 0x0E06BFFC) -> `bl PD`:
                 the same call, then dirty flag 0x2300AACE = 1, so report 9 is also sent periodically (stock: only on
                 changes, on connect and when the quality drops by > 25 -- the quality byte never rose on the dock).
"""
import argparse
import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

IMAGE_BASE = 0x0E067000
CAVE_AT, CAVE_END = 0x0E084BA8, 0x0E084CA4          # tail of the copy3 body (ABLODLOCKDB's cave ends at 0x0E084BA6)
BUILDER = 0x0E06E608                                 # report builder, r0 = report id
SITE_SEND, SITE_PERIODIC = 0x0E06E82C, 0x0E06C07A
SEND_FN = 0x0E084EA0
MAGIC = 0xC5
LEAD_DEFAULT = 80                     # stats_patch.LEAD_DEFAULT: lead used when the saved byte is 0
HOPIDX = 0x2300A95C
FLAGS = 0x2300677E                                   # saved-settings byte: bit 1 = phase lock OFF (debounce_patch)
F_LOCK_OFF = 2
DIRTY = 0x2300AACE                                   # "send report 9" flag
PROFILE = "ABLODLOCKDBRX"
# base profile -> (first free byte of the copy3 tail, resulting profile). The TRACK build's own cave is 140 bytes
# longer, so the two functions (68 bytes) go behind it (0x0E084C32 .. 0x0E084CA4 is free there).
# The click build keeps its switches in the saved lead byte (bits 0-4 lead / 4, bit 5 tracking off, bits 6-7 click mode) and has room
# in the copy1 body: XS (52 bytes with the lead mask) and PD (18, at an address = 2 mod 4 so its literal needs no padding) go
# behind it, back to back; the addresses follow the build's own cave sizes.
BASES = {"ABLODLOCKDB": (0x0E084BA8, "ABLODLOCKDBRX", None), "ABLODLOCKDBTRACK": (0x0E084C34, "ABLODLOCKDBTRACKRX", None),
         "ABLODLOCKDBTRACKCLICK": (0x0E084BA8, "ABLODLOCKDBTRACKCLICKRX", "click"),
         "ABLODLOCKDBTRACKCLICKSYNC": (0x0E084BA8, "ABLODLOCKDBTRACKCLICKSYNCRX", "click"),
         "ABLODLOCKDBTRACKCLICKLAT": (0x0E084BA8, "ABLODLOCKDBTRACKCLICKLATRX", "click"),
         "ABLODLOCKDBTRACKCLICKCHAN": (0x0E084BA8, "ABLODLOCKDBTRACKCLICKCHANRX", "click"),
         "ABLODLOCKDBTRACKCLICKSENS": (0x0E084BA8, "ABLODLOCKDBTRACKCLICKSENSRX", "click")}
RX_TYPE4_DATA = 0x230083B1 - 0x230083A6      # receiver Cpurad: type-4 buffer 0x230083A5 (+1 data) .. next buffer 0x230083B1
CURRENT = "ABLODLOCKDB"
FIXED = None                                         # name -> address when the two functions live in different caves
REGIONS = ((0x0E084BA8, 0x0E084CA4),)                # byte ranges the functions may use (the base build leaves them untouched)


HDLEAD = None                                        # RAM byte with the lead in us in the click build (its own settings block); else the stock image tail +1


def configure(base):
    global CAVE_AT, PROFILE, FIXED, REGIONS, CURRENT, HDLEAD
    CURRENT = base
    CAVE_AT, PROFILE, FIXED = BASES[base]
    REGIONS = ((CAVE_AT, CAVE_END),)
    HDLEAD = None
    if FIXED == "click":
        import stats_patch as sp
        dp = sp._dp()
        saved = (sp._CLICK, sp._TRACK, sp._PERSIST, sp._PINLOG, sp._SYNC, sp._LAT, sp._CHAN, sp._SENS, dp.CE_RETIRED)
        extra = tuple(f for f, tag in (("sync", "SYNC"), ("lat", "LAT"), ("chan", "CHAN"), ("sens", "SENS")) if base.endswith(tag))     # (the base's own features: the CHAN wrapper is longer)
        try:
            blobs = sp.build_cave(("lock", "db", "track", "click") + extra)[0]
        finally:
            sp._CLICK, sp._TRACK, sp._PERSIST, sp._PINLOG, sp._SYNC, sp._LAT, sp._CHAN, sp._SENS, dp.CE_RETIRED = saved
        end = max(a + len(c) for a, c in blobs if a == sp.CAVE2)          # (behind the radio wrapper in the copy3 body: copy1 is full with the click commands)
        xs = (end + 3) & ~3
        HDLEAD = sp.STATS + sp.HD_LEAD
        FIXED = {"XS": xs, "PD": 0}
        xs_len = len(sp.assemble(functions()["XS"], xs))
        pd = xs + xs_len
        pd += 2 if pd % 4 == 0 else 0
        FIXED = {"XS": xs, "PD": pd}
        REGIONS = ((xs, sp.CAVE2_END),)


def functions():
    # the click build keeps its lead in its own settings block (a RAM byte), not in the stock image tail
    click = bool(HDLEAD)
    return {
        # r1 = message buffer {len, pad, payload[0..7], ...}; r0 = 4. Clobbers r2 only.
        "XS": ["movs r2, #11", "strb r2, [r1]", f"movs r2, #{MAGIC:#x}", "strb r2, [r1, #10]",
               f"ldr r2, [pc, #{36 if click else 28}]", "ldrb r3, [r2]"]
              + ([f"movw r2, #{HDLEAD & 0xFFFF:#x}", f"movt r2, #{HDLEAD >> 16:#x}", "ldrb r2, [r2]"] if click else ["ldrb r2, [r2, #1]"])
              + (["movs r2, r2"] if click else ["lsls r2, r2, #2"]) + ["cbnz r2, keep",
               f"movs r2, #{LEAD_DEFAULT}", "keep:", "tst r3, #2", "beq on", "movs r2, #0", "on:", "strb r2, [r1, #11]",
               "ldr r2, [pc, #12]", "ldrb r2, [r2]", "strb r2, [r1, #12]", f"b.w #{SEND_FN:#x}",
               f".word {FLAGS:#x}", f".word {HOPIDX:#x}"],
        "PD": ["push {r3, lr}", f"bl #{BUILDER:#x}", "movs r3, #1", "ldr r2, [pc, #4]", "strb r3, [r2]",
               "pop {r3, pc}"] + ([] if FIXED else ["nop"]) + [f".word {DIRTY:#x}"],
    }


def build():
    import stats_patch as sp
    addrs, blobs, at = {}, [], CAVE_AT
    for name, lines in functions().items():
        at = FIXED[name] if FIXED else (at + 3) & ~3
        code = sp.assemble(lines, at)
        addrs[name] = at
        blobs.append((name, at, code))
        at += len(code)
        if not any(lo <= addrs[name] and addrs[name] + len(code) <= hi for lo, hi in REGIONS):
            sys.exit(f"cave overflow: {name} at 0x{addrs[name]:08X} + {len(code)}")
    sites = [("send_site", SITE_SEND, sp.assemble([f"bl #{addrs['XS']:#x}"], SITE_SEND)),
             ("periodic_site", SITE_PERIODIC, sp.assemble([f"bl #{addrs['PD']:#x}"], SITE_PERIODIC))]
    return blobs, sites, addrs


def make_edits(stock):
    import stats_patch as sp
    blobs, sites, addrs = build()
    edits = []

    def emit(region, a, nb, data, fn, reason):
        """One edit per run of bytes that really differ from stock (equal bytes are not edits); the first run
        of a code region keeps its instruction text, later runs are PAD for verify_patch's G2."""
        ob = stock[a - IMAGE_BASE:a - IMAGE_BASE + len(nb)]
        insns = [(a, len(nb), None)] if data else sp._dis(nb, a)
        if sum(x[1] for x in insns) != len(nb):
            sys.exit(f"{region}: does not disassemble cleanly")
        for x, size, text in insns:
            o = x - a
            k = 0
            while k < size:
                if ob[o + k] == nb[o + k]:
                    k += 1
                    continue
                j = k
                while j < size and ob[o + j] != nb[o + j]:
                    j += 1
                edits.append(dict(fn=fn, address="0x%08X" % (x + k), offset=x + k - IMAGE_BASE,
                                  expected_old_bytes=ob[o + k:o + j].hex(), new_bytes=nb[o + k:o + j].hex(),
                                  encoding=("DATA" if data else ("INSN" if k == 0 else "PAD")),
                                  instruction_before=("(data)" if data else
                                                      ((sp._dis(ob[o:o + size], x) or [(0, 0, "(unused copy3 script body)")])[0][2]
                                                       if k == 0 else "(part of the above)")),
                                  instruction_after=("(data) " + nb[o + k:o + j].hex() if data else
                                                     (text if k == 0 else "(part of the above)")),
                                  sensor_effect="none (status packet content)", reason=reason))
                k = j

    for name, a, code in blobs:
        lit = len(code) - 4 * sum(1 for l in functions()[name] if l.startswith('.word'))   # trailing .word data
        emit(name, a, code[:lit], False, f"RX:{name}", "rx_link_patch: cave function")
        emit(name + "_lit", a + lit, code[lit:], True, f"RX:{name}", "rx_link_patch: literal")
    for region, a, nb in sites:
        emit(region, a, nb, False, "RX:" + region, "rx_link_patch: " + region)
    return edits, addrs


def present(stock, pat):
    """True when `pat` carries this patch's two call sites (used by stats_patch check to allow them)."""
    keep = CURRENT
    try:
        for base in BASES:
            configure(base)
            _, sites, _ = build()
            if all(bytes(pat[a - IMAGE_BASE:a - IMAGE_BASE + len(c)]) == c != bytes(stock[a - IMAGE_BASE:a - IMAGE_BASE + len(c)])
                   for _, a, c in sites):
                return True
        return False
    finally:
        configure(keep)


def select(stock, pat):
    """Configure for the base build whose feed call sites `pat` carries; returns its name (None: leaves the default)."""
    for base in BASES:
        configure(base)
        _, sites, _ = build()
        if all(bytes(pat[a - IMAGE_BASE:a - IMAGE_BASE + len(c)]) == c != bytes(stock[a - IMAGE_BASE:a - IMAGE_BASE + len(c)])
               for _, a, c in sites):
            return base
    configure("ABLODLOCKDB")
    return None


SITES = {SITE_SEND, SITE_PERIODIC}


def cmd_spec(a):
    import stats_patch as sp
    configure(a.base.upper())
    stock = sp.load_image(a.stock)
    base = json.load(open(os.path.join(getattr(a, "base_dir", None) or HERE, f"patch_spec_{a.base.upper()}.json")))       # --base-dir: a generated base spec (ko1 features)
    if base["profile"] != a.base.upper():
        sys.exit(f"{a.base}: wrong base spec")
    edits, addrs = make_edits(stock)
    edits = [dict(e, profile=PROFILE) for e in edits]
    # the new bytes must sit in free space: nothing in the base spec may touch them
    taken = {int(e["address"], 16) + k for e in base["edits"] for k in range(len(e["new_bytes"]) // 2)}
    for e in edits:
        for k in range(len(e["new_bytes"]) // 2):
            if int(e["address"], 16) + k in taken:
                sys.exit(f"{e['address']}: already edited by {base['profile']}")
    spec = {k: v for k, v in base.items() if k != "edits"}
    all_edits = [dict(e, profile=PROFILE) for e in base["edits"]] + edits
    spec.update({"profile": PROFILE, "edit_count": len(all_edits),
                 "byte_count": sum(len(bytes.fromhex(e["new_bytes"])) for e in all_edits),
                 "rx_link": {"base": base["profile"], "functions": {k: "0x%08X" % v for k, v in addrs.items()},
                             "byte7_bit1": "phase lock ON (was motion sync)",
                             "byte6": "link quality 0..100 (0x2300B395), refreshed with the periodic report",
                             "pair": "RXLAYOUT_APP (receiver Cpuapp); the Cpurad stays stock"},
                 "edits": all_edits})
    out = a.output or os.path.join(HERE, f"patch_spec_{PROFILE}.json")
    with open(out, "w") as f:
        json.dump(spec, f, indent=1)
        f.write("\n")
    print(f"wrote {out}: {len(all_edits)} edits ({len(edits)} new), {spec['byte_count']} bytes; "
          f"cave: " + ", ".join(f"{k} 0x{v:08X}" for k, v in addrs.items()))


# ------------------------------------------------------------------ checker
class Emu:
    def __init__(self, img):
        from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE
        self.uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        self.uc.mem_map(IMAGE_BASE, (len(img) + 0xFFFF) & ~0xFFFF)
        self.uc.mem_write(IMAGE_BASE, img)
        self.uc.mem_map(0x23000000, 0x40000)
        self.stubs, self.calls, self.writes = {}, [], []
        self.uc.hook_add(UC_HOOK_CODE, self._hook)

    def stub(self, addr, ret=0, capture=0):
        self.stubs[addr] = (ret, capture)

    def _hook(self, uc, address, size, _):
        from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_LR, UC_ARM_REG_PC
        if address in self.stubs:
            ret, cap = self.stubs[address]
            r0, r1 = uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1)
            self.calls.append((address, r0, bytes(uc.mem_read(r1, cap)) if cap else r1))
            uc.reg_write(UC_ARM_REG_R0, ret)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    def run(self, entry, regs=None, ram=None, count=50000):
        import unicorn.arm_const as C
        from unicorn import UC_HOOK_MEM_WRITE
        for a, b in (ram or {}).items():
            self.uc.mem_write(a, b)
        self.before = bytes(self.uc.mem_read(0x23000000, 0x40000))
        for r, v in (regs or {}).items():
            self.uc.reg_write(getattr(C, "UC_ARM_REG_" + r.upper()), v)
        self.uc.reg_write(C.UC_ARM_REG_SP, 0x23030000)
        self.uc.reg_write(C.UC_ARM_REG_LR, 0x23038001)
        self.uc.emu_start(entry | 1, 0x23038000, count=count)
        self.after = bytes(self.uc.mem_read(0x23000000, 0x40000))
        return self

    def reg(self, name):
        import unicorn.arm_const as C
        return self.uc.reg_read(getattr(C, "UC_ARM_REG_" + name.upper()))

    def changed(self, lo=0x23000000, hi=0x2302FC00):
        """RAM addresses (below the stack) whose value differs from the state before the run."""
        return {lo + i for i in range(hi - lo) if self.before[i + lo - 0x23000000] != self.after[i + lo - 0x23000000]}


def cmd_check(a):
    try:
        return _check(a)
    except Exception as ex:                       # an image that is not this build can crash the emulation
        print(f"  FAIL emulation stopped: {ex}")
        print("RESULT: FAIL")
        return 1


def _check(a):
    import random
    import stats_patch as sp
    stock, pat = sp.load_image(a.stock), sp.load_image(a.patched)
    if a.spec:
        configure(json.load(open(a.spec))["rx_link"]["base"])
    spec = json.load(open(a.spec or os.path.join(HERE, f"patch_spec_{PROFILE}.json")))
    _bname = f"patch_spec_{spec['rx_link']['base']}.json"
    _near = os.path.join(os.path.dirname(os.path.abspath(a.spec)), _bname) if a.spec else None                         # a generated base spec sits next to the spec it belongs to
    base_spec = json.load(open(_near if _near and os.path.exists(_near) else os.path.join(HERE, _bname)))
    fails, oks = [], []

    def expect(cond, what):
        (oks if cond else fails).append(what)

    rd = lambda img, x, n=4: bytes(img[x - IMAGE_BASE:x - IMAGE_BASE + n])
    blobs, sites, addrs = build()

    # 1. image == base build + exactly this patch's bytes
    base_img = bytearray(stock)
    for e in base_spec["edits"]:
        nb = bytes.fromhex(e["new_bytes"])
        o = int(e["address"], 16) - IMAGE_BASE
        base_img[o:o + len(nb)] = nb
    for ap in base_spec.get("appended", []):                    # code the base build appended behind the stock image end (0xFF fill in between)
        at, code = int(ap["address"], 16) - IMAGE_BASE, bytes.fromhex(ap["bytes"])
        base_img += b"\xff" * max(0, at - len(base_img))
        base_img[at:at + len(code)] = code
    want = bytearray(base_img)
    for _, at, code in blobs + sites:
        want[at - IMAGE_BASE:at - IMAGE_BASE + len(code)] = code
    expect(bytes(want) == bytes(pat), "image = base build + exactly the two cave functions and two call sites")
    call = lambda tgt, at: sp.assemble([f"bl #{tgt:#x}"], at)
    expect(rd(stock, SITE_SEND) == call(SEND_FN, SITE_SEND), "stock: 0x0E06E82C is `bl 0x0E084EA0` (send of report 9)")
    expect(rd(stock, SITE_PERIODIC) == call(BUILDER, SITE_PERIODIC), "stock: 0x0E06C07A is `bl 0x0E06E608` (report 0x19)")
    expect(all(base_img[lo - IMAGE_BASE + i] == stock[lo - IMAGE_BASE + i] for lo, hi in REGIONS for i in range(hi - lo)),
           "the cave tails are untouched by the base build: " + ", ".join(f"0x{lo:08X}..0x{hi:08X}" for lo, hi in REGIONS))

    # 2. nothing else reaches the new code
    import capstone
    cs = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB | capstone.CS_MODE_MCLASS)
    cs.skipdata = True
    spans = [(at, at + len(code)) for _, at, code in blobs]
    inside = lambda t: any(a0 <= t < a1 for a0, a1 in spans)
    refs = []
    for i in cs.disasm(bytes(pat), IMAGE_BASE):
        if i.mnemonic in ("bl", "b.w", "b") and i.op_str.startswith("#"):
            t = int(i.op_str[1:], 0)
            if inside(t) and not inside(i.address):
                refs.append(i.address)
    words = [x for x in range(0, len(pat) - 3, 2) if inside(struct.unpack_from("<I", pat, x)[0] & ~1)
             and not any(a0 <= IMAGE_BASE + x < a1 for a0, a1 in REGIONS)]
    expect(sorted(refs) == [SITE_PERIODIC, SITE_SEND] and not words,
           f"only the two call sites reach the new functions (branches {[hex(x) for x in refs]}, word refs {len(words)})")

    # 3. PD: same call as stock, then dirty = 1; callee-saved registers and SP kept; no other writes
    e = Emu(pat)
    e.stub(BUILDER, ret=0x1234)
    regs = {f"r{i}": 0x22220000 + i for i in range(4, 12)}
    regs["r0"] = 0x19
    e.run(addrs["PD"], regs=regs)
    expect(len(e.calls) == 1 and e.calls[0][:2] == (BUILDER, 0x19),
           "PD calls 0x0E06E608 once with r0 = 0x19 (report 0x19, as stock)")
    expect(e.changed() == {DIRTY} and e.uc.mem_read(DIRTY, 1)[0] == 1,
           f"PD writes exactly one byte, the dirty flag 0x{DIRTY:08X} = 1 (changed {[hex(x) for x in e.changed()]})")
    expect(all(e.reg(f"r{i}") == regs[f"r{i}"] for i in range(4, 12)) and e.reg("sp") == 0x23030000,
           "PD keeps r4..r11 and SP")

    # 4. XS: stock and patched report-9 builder on random RAM
    rng = random.Random(9)
    bad, n = [], 0
    for trial in range(200):
        ram = {0x23000000: bytes(rng.getrandbits(8) for _ in range(0x20000))}
        fixed = {0x2300AE41: bytes([rng.randrange(0, 7)]),            # ring index
                 0x2300AE83: b"\x01",                                   # report path enabled
                 0x230064F4: bytes([rng.randrange(0, 3)]),              # active profile
                 0x2300A974: bytes([rng.randrange(0, 2)]),
                 FLAGS: bytes([rng.getrandbits(8)]), FLAGS + 1: bytes([rng.choice((0, 1, 5, 7, 20, 63))]), HOPIDX: bytes([rng.getrandbits(8)])}
        if HDLEAD:
            fixed[HDLEAD] = bytes([rng.choice((0, 1, 20, 83, 252))])            # lead in us in the click build's own block
        res = []
        for img in (stock, pat):
            e = Emu(img)
            e.stub(0x0E084E98, ret=8)
            e.stub(SEND_FN, capture=16)
            e.stub(0x0E06C2F8)
            e.run(BUILDER, regs={"r0": 9}, ram={**ram, **fixed})
            res.append(e)
        s_, p_ = res
        n += 1
        sent_s = [c for c in s_.calls if c[0] == SEND_FN]
        sent_p = [c for c in p_.calls if c[0] == SEND_FN]
        if len(sent_s) != 1 or len(sent_p) != 1:
            bad.append(f"trial {trial}: sends {len(sent_s)}/{len(sent_p)}")
            continue
        bs, bp = sent_s[0][2], sent_p[0][2]
        lock_us = 0 if fixed[FLAGS][0] & F_LOCK_OFF else ((fixed[HDLEAD][0] if HDLEAD else fixed[FLAGS + 1][0] * 4) or LEAD_DEFAULT)
        if sent_s[0][1] != 4 or sent_p[0][1] != 4:
            bad.append(f"trial {trial}: message type {sent_s[0][1]}/{sent_p[0][1]}")
        if bs[0] != 8 or bp[0] != 11:
            bad.append(f"trial {trial}: length {bs[0]}/{bp[0]} (want 8/11)")
        if bs[2:10] != bp[2:10]:
            bad.append(f"trial {trial}: stock payload bytes differ {bytes(bs[2:10]).hex()} vs {bytes(bp[2:10]).hex()}")
        if tuple(bp[10:13]) != (MAGIC, lock_us, fixed[HOPIDX][0]):
            bad.append(f"trial {trial}: extension {bytes(bp[10:13]).hex()} want {MAGIC:02x}{lock_us:02x}{fixed[HOPIDX][0]:02x}")
        if s_.changed() != p_.changed() or any(s_.after[x - 0x23000000] != p_.after[x - 0x23000000] for x in s_.changed()):
            bad.append(f"trial {trial}: RAM writes differ from stock")
    expect(not bad, f"report 9, {n} random RAM states: type 4, stock payload bytes 0..7 and all RAM writes equal stock; "
                    f"length 11 with magic 0x{MAGIC:02X}, lock lead in us (0 = off), channel" + (f" -- {bad[:3]}" if bad else ""))
    expect(11 <= RX_TYPE4_DATA, f"11 bytes fit the receiver's type-4 reassembly buffer ({RX_TYPE4_DATA} data bytes)")

    for o in oks:
        print("  ok  ", o)
    for f in fails:
        print("  FAIL", f)
    print(f"RESULT: {'PASS' if not fails else 'FAIL'} ({len(oks)}/{len(oks) + len(fails)})")
    return 0 if not fails else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("spec")
    s.add_argument("stock")
    s.add_argument("--base", default="ABLODLOCKDB")
    s.add_argument("--base-dir", help="folder holding patch_spec_<BASE>.json when it is not out/ (a base generated by `ko1 features`)")
    s.add_argument("-o", "--output")
    c = sub.add_parser("check")
    c.add_argument("stock")
    c.add_argument("patched")
    c.add_argument("--spec")
    a = ap.parse_args(argv)
    if a.cmd == "spec":
        cmd_spec(a)
        return 0
    return cmd_check(a)


if __name__ == "__main__":
    sys.exit(main())
