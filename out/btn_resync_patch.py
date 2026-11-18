#!/usr/bin/env python3
"""btn_resync_patch.py -- module `btn-resync`: the button state the mouse believes in is re-sent until the radio queue has it.

The stock bug (V, read in the stock image 2026-11-17):
  * The press path (0x230016AC) and the release path (button thread, 0x0E069FEC) update the button mask (0x23009D40, with 0x23009C70 ORed in) and
    then call send(7, mask) (0x230028BC) only if the transport is wireless and the link state (0x23002834 = 7 + B20F, or 3 when B20E = 0) is not 7.
    Neither looks at send's result: 1 queued (or equal to the last queued byte B20A), 3 / 7 link not up, 6 queue 0 full. Nothing retries.
  * Every frame's button bits are the last state popped from queue 0 (B20D, frame builder 0x23002C24). The link-lost handler 0x23001D64 (called from
    the slot path) clears B20F but not B20A / B20D; only the full re-init 0x0E072360 clears them.
  * So a release made while the link is down is never sent: after the link is back, every frame still says pressed (the host holds the button), and the
    next press is dropped by send's dedupe (mask == B20A). A press made while the link is down is never sent either: power on with a button held and the
    host never sees it (user, 2026-11-17: reproduced exactly that).
The fix: once per read tick (it runs wireless, wired and while still), if the transport is wireless (0x2300AE83 == 1), B20E and B20F are set, and the
byte the stock code would send, (u8)(0x23009D40 | 0x23009C70), differs from B20A, call send(7, byte) exactly as the stock press path does. send's own
enqueue raises BASEPRI to 0x60, which masks the read tick at every level hyperdrako uses, so the queue cannot be corrupted; a thread-side send that
races with it can at worst queue a duplicate or a stale byte, which the next tick corrects. Nothing is invented: the byte is the stock firmware's own.
"""
import struct

import stats_patch as sp

B20A, B20E, B20F = 0x2300B20A, 0x2300B20E, 0x2300B20F        # last queued button byte; link flags (state = 7 + B20F, 3 if B20E == 0)
TRANSPORT = 0x2300AE83                                       # 1 = wireless (0x0E06E448)
MASK1, MASK2 = 0x23009D40, 0x23009C70                         # the button masks the stock press / release paths OR together
SEND = 0x230028BC                                            # send(type, buf) (RAM code); type 7 reads buf[2]
SITE = 0x0E07CCF2                                            # the read tick's `bl BURST` (click-core's WCLK site)
BROKEN = ("noflag", "nolink", "nocmp", "nosave", "mask1")


def _a(r, a):
    return [f"movw {r}, #{a & 0xFFFF:#x}", f"movt {r}, #{a >> 16:#x}"]


def wrsy(br=None):
    """WRSY: keeps r0..r12 except ip, and lr (returns with bx lr)."""
    L = ["push {r0, r1, r2, r3, r4, lr}"]
    L += [] if br == "noflag" else _a("r0", TRANSPORT) + ["ldrb r0, [r0]", "cmp r0, #1", "bne.w rs_x"]
    L += _a("r4", B20A)
    L += [] if br == "nolink" else [f"ldrb r0, [r4, #{B20E - B20A}]", "cmp r0, #0", "beq.w rs_x", f"ldrb r0, [r4, #{B20F - B20A}]", "cmp r0, #0", "beq.w rs_x"]
    L += _a("r1", MASK1) + ["ldr r1, [r1]"]
    L += [] if br == "mask1" else _a("r2", MASK2) + ["ldr r2, [r2]", "orrs r1, r2"]
    L += ["uxtb r1, r1", "ldrb r0, [r4]", "cmp r0, r1"] + ([] if br == "nocmp" else ["beq.w rs_x"])
    L += ["sub sp, #8", "strb r1, [sp, #2]", "movs r0, #7", "mov r1, sp"] + _a("ip", SEND | 1) + ["blx ip", "add sp, #8"]
    L += (["movs r0, #0", "mov r5, r0"] if br == "nosave" else []) + ["rs_x:", "pop {r0, r1, r2, r3, r4, pc}"]
    return L


def wrsc(a_wrsy):
    """WRSC: the read tick's call site when click-core is not selected: WRSY, then the sensor burst with r0, r1 as they were."""
    return ["push {r3, lr}"] + _a("ip", a_wrsy | 1) + ["blx ip", "pop {r3, lr}"] + _a("ip", sp.BURST | 1) + ["bx ip"]


def model(transport, e, f, m1, m2, b20a):
    """-> the byte sent, or None."""
    if transport != 1 or not e or not f:
        return None
    v = (m1 | m2) & 0xFF
    return None if v == b20a else v


def check(img, addrs, F):
    """WRSY against the model with send stubbed (every flag, mask and last-queued combination; registers kept; no stray writes), then a run with the
    real send and queue code: the byte lands in queue 0 and in B20A, and a second tick sends nothing."""
    import random
    import unicorn.arm_const as C
    from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE, UC_HOOK_MEM_WRITE, UcError
    rng = random.Random(907)
    n = 0

    def emu(stub):
        uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        uc.mem_map(sp.IMAGE_BASE, (len(img) + 0xFFFF) & ~0xFFFF)
        uc.mem_write(sp.IMAGE_BASE, bytes(img))
        uc.mem_map(0x23000000, 0x40000)
        uc.mem_write(0x23000C58, bytes(img[0x0E086AB4 - sp.IMAGE_BASE:0x0E086AB4 - sp.IMAGE_BASE + 0x2BCC]))
        st = {"sent": [], "stray": []}

        def code(uc, a, s, _):
            if a == SEND and stub:
                r1 = uc.reg_read(C.UC_ARM_REG_R1)
                st["sent"].append((uc.reg_read(C.UC_ARM_REG_R0), uc.mem_read(r1 + 2, 1)[0]))
                uc.reg_write(C.UC_ARM_REG_R0, 1)
                uc.reg_write(C.UC_ARM_REG_PC, uc.reg_read(C.UC_ARM_REG_LR) | 1)
            elif a == 0x2303F000:
                uc.emu_stop()

        def w(uc, acc, a, size, v, _):
            if not (0x2302E000 <= a < 0x23030000) and stub:
                st["stray"].append(hex(a))
        uc.hook_add(UC_HOOK_CODE, code)
        uc.hook_add(UC_HOOK_MEM_WRITE, w)
        return uc, st

    for trial in range(800):
        uc, st = emu(True)
        tr, e, f = rng.choice((1, 1, 1, 0, 2)), rng.choice((1, 1, 0)), rng.choice((1, 1, 0))
        m1, m2, b = rng.getrandbits(32), rng.choice((0, 0, rng.getrandbits(32))), rng.getrandbits(8)
        if rng.random() < 0.4:
            b = (m1 | m2) & 0xFF
        uc.mem_write(TRANSPORT, bytes([tr]))
        uc.mem_write(B20E, bytes([e]))
        uc.mem_write(B20F, bytes([f]))
        uc.mem_write(B20A, bytes([b]))
        uc.mem_write(MASK1, struct.pack("<I", m1))
        uc.mem_write(MASK2, struct.pack("<I", m2))
        regs = {k: rng.getrandbits(32) for k in ("R0", "R1", "R2", "R3", "R4", "R5", "R6", "R7", "R8", "R9", "R10", "R11")}
        for k, v in regs.items():
            uc.reg_write(getattr(C, f"UC_ARM_REG_{k}"), v)
        uc.reg_write(C.UC_ARM_REG_SP, 0x23030000)
        uc.reg_write(C.UC_ARM_REG_LR, 0x2303F001)
        fault = None
        try:
            uc.emu_start(addrs["WRSY"] | 1, 0x2303F000, count=2000)
        except UcError as x:
            fault = str(x)
        want = model(tr, e, f, m1, m2, b)
        got = st["sent"]
        n += 1
        bad = []
        if got != ([(7, want)] if want is not None else []):
            bad.append(f"sent {got} want {want}")
        if {k: uc.reg_read(getattr(C, f"UC_ARM_REG_{k}")) for k in regs} != regs or uc.reg_read(C.UC_ARM_REG_SP) != 0x23030000:
            bad.append("registers not kept")
        if fault or st["stray"] or uc.reg_read(C.UC_ARM_REG_PC) != 0x2303F000:
            bad.append(f"fault {fault} stray {st['stray'][:3]} pc {uc.reg_read(C.UC_ARM_REG_PC):#x}")
        if bad:
            F(f"btn-resync, transport {tr} B20E {e} B20F {f} masks {m1:#x}|{m2:#x} B20A {b:#x}: " + "; ".join(bad))
    # the real send: the byte reaches queue 0 and B20A; the next tick sends nothing
    for byte in (0x00, 0x04, 0x08, 0x1F):
        uc, st = emu(False)
        uc.mem_write(TRANSPORT, b"\x01")
        uc.mem_write(B20E, b"\x01")
        uc.mem_write(B20F, b"\x01")
        uc.mem_write(B20A, bytes([byte ^ 0x04]))
        uc.mem_write(MASK1, struct.pack("<I", byte))
        uc.mem_write(MASK2, b"\x00" * 4)
        q0 = bytes(uc.mem_read(0x2300B4E9, 0x12A))
        for tick in range(2):
            uc.reg_write(C.UC_ARM_REG_SP, 0x23030000)
            uc.reg_write(C.UC_ARM_REG_LR, 0x2303F001)
            try:
                uc.emu_start(addrs["WRSY"] | 1, 0x2303F000, count=4000)
            except UcError as x:
                F(f"btn-resync with the real send: fault {x}")
            if tick == 0:
                q1 = bytes(uc.mem_read(0x2300B4E9, 0x12A))
        q2 = bytes(uc.mem_read(0x2300B4E9, 0x12A))
        n += 1
        if uc.mem_read(B20A, 1)[0] != byte or q1 == q0 or q2 != q1 or byte not in q1[10:]:
            F(f"btn-resync with the real send, byte {byte:#x}: B20A {uc.mem_read(B20A, 1)[0]:#x}, queue changed {q1 != q0}, second tick changed it {q2 != q1}")
    return n
