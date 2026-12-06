"""rx_crashlog_check.py -- the receiver's crash log (fw/dongle/crashlog.c = fw/mouse/fault.c on the receiver, plan/48) on an emulated source build:
the fault vectors and k_sys_fatal_error_handler's call reach it; each case leaves the right record in retained RAM and ends in the reset
(AIRCR SYSRESETREQ); two early faults in a row write the boot selector's magic; group 6 cmd 0x7E reads the records back.   rx_crashlog_check.py"""
import struct, sys
sys.path[:0] = ["src", "out", "work", "."]
import dongle as sb, relink_boot as rb, dongle_native_check as dn
import unicorn.arm_const as C
from unicorn import UC_HOOK_MEM_WRITE

FL_REC, FL_PREV, BL_WORD, MAGIC, SUMK = 0x2FC0FE00, 0x2FC0FE80, 0x2FC0FFFC, 0x314C464B, 0x5A5A5A5A
GRTC = 0x5F99C770
MODS = ["sof", "servo", "linkstat", "chanset", "display", "xtal", "usbdirect", "pll"]   # (the user's receiver: alpha.5)


def build():
    M = sb.moved(on=MODS, grid125=True, clock=128); return M, rb.sym(M)


class Rig:
    def __init__(self, M, y):
        self.M, self.y = M, y
        uc = self.uc = rb.boot(M, "dongle")
        uc.mem_map(0x2FC00000, 0x10000); uc.mem_map(0xE000E000, 0x1000); uc.mem_map(0x5F99C000, 0x1000); uc.mem_map(0x53013000, 0x1000)
        uc.mem_write(0x2FC00000, b"\xC3" * 0x10000)       # (retained RAM: anything, as after power-up)
        uc.mem_write(0xE000ED0C, struct.pack("<I", 0xFA050300))   # AIRCR: PRIGROUP 3, kept by the reset write
        self.reset_req = None
        uc.hook_add(UC_HOOK_MEM_WRITE, self._w, begin=0xE000ED0C, end=0xE000ED0F)

    def _w(self, uc, access, addr, size, value, data):
        if addr == 0xE000ED0C:
            self.reset_req = value & 0xFFFFFFFF; uc.emu_stop()

    def rd(self, a, n=4): return bytes(self.uc.mem_read(a, n))
    def w32(self, a, v): self.uc.mem_write(a, struct.pack("<I", v & 0xFFFFFFFF))
    def words(self, a, n): return list(struct.unpack(f"<{n}I", self.rd(a, 4 * n)))

    def uptime(self, us): self.w32(GRTC, us & 0xFFFFFFFF); self.w32(GRTC + 4, us >> 32)

    def fault(self, exc=3, frame=0x2303E000, lr=0xFFFFFFF9, regs=None):
        uc = self.uc; self.reset_req = None
        f = [0x1000 + k for k in range(5)] + [0x0E0B4321, 0x0E0B5555, 0x61000000]   # r0..r3, r12, LR, PC, xPSR
        if 0x23000000 <= frame < 0x23040000: uc.mem_write(frame, struct.pack("<8I", *f))
        uc.reg_write(C.UC_ARM_REG_MSP if not lr & 4 else C.UC_ARM_REG_PSP, frame)
        if lr & 4: uc.reg_write(C.UC_ARM_REG_MSP, 0x2303F000)
        uc.reg_write(C.UC_ARM_REG_LR, lr); uc.reg_write(C.UC_ARM_REG_IPSR, exc)
        for k, r in enumerate((C.UC_ARM_REG_R4, C.UC_ARM_REG_R5, C.UC_ARM_REG_R6, C.UC_ARM_REG_R7, C.UC_ARM_REG_R8, C.UC_ARM_REG_R9, C.UC_ARM_REG_R10, C.UC_ARM_REG_R11)):
            uc.reg_write(r, 0x40 + k)
        uc.emu_start(self.vec(exc) | 1, 0x0E0F0000, count=20000)
        assert self.reset_req is not None and self.reset_req & 0xFFFF0004 == 0x05FA0004 and self.reset_req & 0x700 == 0x300, f"no SYSRESETREQ (AIRCR write {self.reset_req})"
        return f

    def vec(self, exc):
        """the handler the RAM vector table would hold: the image's own vector word (stock copies 0x79C bytes of it to 0x23000000)"""
        return struct.unpack("<I", self.M.get(self.M.base + 4 * exc, 4))[0] & ~1

    def fatal(self, reason, frame=0x2303E100):
        uc = self.uc; self.reset_req = None
        f = [0x2000 + k for k in range(5)] + [0x0E0B4444, 0x0E0B6666, 0x61000000]
        uc.mem_write(frame, struct.pack("<8I", *f))
        handler = self.fatal_handler()
        uc.reg_write(C.UC_ARM_REG_R0, reason); uc.reg_write(C.UC_ARM_REG_R1, frame); uc.reg_write(C.UC_ARM_REG_SP, 0x2303E800)
        uc.emu_start(handler | 1, 0x0E0F0000, count=20000)
        assert self.reset_req is not None, "the fatal handler did not reset"
        return f

    def fatal_handler(self):
        """k_sys_fatal_error_handler in the built image: 'push {r3, lr}; bl fl_fatal' (stock: bl arch_system_halt at 0x0E0C26C4)"""
        import capstone
        md = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB | capstone.CS_MODE_MCLASS); b = self.M.buf; t = f"#{self.y['fl_fatal']:#x}"
        hits = [self.M.base + o - 2 for o in range(2, len(b) - 4, 2) for i in md.disasm(bytes(b[o:o + 4]), self.M.base + o, 1)
                if i.mnemonic == "bl" and i.op_str == t and b[o - 2:o] == b"\x08\xb5"]
        assert len(hits) == 1, f"k_sys_fatal_error_handler's call of fl_fatal: {len(hits)} found"
        return hits[0]

    def rec(self, a=FL_REC):
        w = self.words(a, 32); ok = w[0] == MAGIC and (SUMK + sum(w[:31])) & 0xFFFFFFFF == w[31]; return w, ok

    def cmd(self, op, arg=0):
        reply = dn.mv(0x23006D08, dn.shift_of(self.M))
        p = bytearray(48); p[5], p[6], p[7] = 0x7E, op, arg; self.uc.mem_write(reply, bytes(p))
        self.uc.reg_write(C.UC_ARM_REG_SP, 0x2303E800); self.uc.reg_write(C.UC_ARM_REG_LR, 0x0E0F0001)
        self.uc.emu_start(self.y["crash_cmd"] | 1, 0x0E0F0000, count=20000)
        return self.uc.reg_read(C.UC_ARM_REG_R0), self.rd(reply, 48)


def main():
    M, y = build(); R = Rig(M, y); out = []
    for v in range(3, 8):
        assert R.vec(v) == y["fl_vec"] & ~1, f"vector {v}: {R.vec(v):#x}, not fl_vec {y['fl_vec']:#x}"
    assert R.vec(2) == y["fl_wdt"] & ~1, f"NMI vector {R.vec(2):#x}, not fl_wdt"
    for v in (1, 11, 14, 15):
        assert R.vec(v) != y["fl_vec"] & ~1, f"vector {v} moved to fl_vec"
    out.append("vectors 3..7 -> fl_vec; reset / NMI / SVC / PendSV / SysTick untouched")
    # 1. a late fault (10 s after boot): a record, streak 0, no magic
    R.w32(BL_WORD, 0); R.uptime(10_000_000); R.w32(0x53013328, 0); f = R.fault(exc=3)
    assert R.words(0x53013328, 1)[0] == 1, "the crash reset did not clear the watchdog's NMI enable first (plan/50)"
    w, ok = R.rec(); assert ok and w[1] == 1 and w[2] == 0 and w[3] == 3 and w[4] == f[6] and w[5] == f[5] and w[6] == f[7], w[:8]
    assert w[7:12] == f[:5] and w[20:28] == list(range(0x40, 0x48)) and w[13] == 0xFFFFFFF9 and w[28] == 10_000_000, w
    assert R.words(BL_WORD, 1)[0] == 0, "magic after a late fault"
    out.append("late HardFault: record #1, frame and r4..r11 right, streak 0, no bootloader magic, the watchdog NMI enable cleared, SYSRESETREQ")
    # 2. an early one (1 s), from a thread (PSP frame): streak 1, still no magic; the late one moved to the second slot
    R.uptime(1_000_000); R.fault(exc=6, lr=0xFFFFFFFD, frame=0x2303D000)
    w, ok = R.rec(); p, pok = R.rec(FL_PREV); assert ok and pok and w[1] == 2 and w[2] == 1 and w[3] == 6 and w[12] == 0x2303D000 and p[3] == 3, (w[:4], p[:4])
    assert R.words(BL_WORD, 1)[0] == 0, "magic after one early fault"
    out.append("early UsageFault on PSP: record #2, streak 1, no magic; the late one kept as the one before")
    # 3. early again: streak 2 -> magic, cause bit 31
    R.uptime(2_000_000); R.fault(exc=4)
    w, ok = R.rec(); assert ok and w[2] == 2 and w[3] == 0x80000004 and R.words(BL_WORD, 1)[0] == 0xA55AA55A, (w[:4], hex(R.words(BL_WORD, 1)[0]))
    out.append("early MemManage again: streak 2 -> boot selector magic 0xA55AA55A at 0x2FC0FFFC, cause marked")
    # 4. a wild stack (MSP = 0x10): the frame is not read, the record is still written and the core resets
    R.w32(BL_WORD, 0); R.uptime(30_000_000); R.fault(exc=3, frame=0x10)
    w, ok = R.rec(); assert ok and w[4:12] == [0] * 8 and w[12] == 0x10 and w[2] == 0, w[:13]
    out.append("wild stack (MSP 0x10): record without frame words, reset")
    # 5. Zephyr's fatal error (k_panic: reason 4) through k_sys_fatal_error_handler
    R.uptime(40_000_000); f = R.fatal(4)
    w, ok = R.rec(); assert ok and w[3] == 0x104 and w[4] == f[6] and w[13] == 0, w[:14]
    out.append("software fatal error (reason 4) through k_sys_fatal_error_handler: cause 0x104, frame right, reset")
    # 5b. the watchdog's NMI (plan/50): the hang record, the NMI enable cleared, no reset of ours (the watchdog's own), the crash record untouched
    R.uptime(50_000_000); before = R.words(FL_REC, 32)
    R.w32(0x53013328, 0)
    fr = [0x3000 + k for k in range(5)] + [0x0E0B7777, 0x0E0B8888, 0x61000000]
    R.uc.mem_write(0x2303D800, struct.pack("<8I", *fr)); R.uc.reg_write(C.UC_ARM_REG_PSP, 0x2303D800); R.uc.reg_write(C.UC_ARM_REG_LR, 0xFFFFFFFD)
    R.reset_req = None
    R.uc.emu_start(R.vec(2) | 1, 0x0E0F0000, count=200)    # (it ends in its wait loop: the instruction count runs out)
    wd = R.words(0x2FC0FCE0, 4)
    assert wd[0] == 0x31445F4B and wd[1] == fr[6] and wd[2] == fr[5] and wd[3] == 50_000_000, [hex(x) for x in wd]
    assert R.words(0x53013328, 1)[0] == 1 and R.reset_req is None and R.words(FL_REC, 32) == before, "NMIENCLR / a reset of ours / the record touched"
    out.append("watchdog NMI: hang record (PC, LR, uptime), the watchdog's NMI enable cleared, no software reset, the crash record left alone")
    # 6. cmd 0x7E: the records page by page, an unknown page, clear
    got = b""
    for pg in range(8):
        r0, rep = R.cmd(0, pg); assert r0 == 1 and rep[6] == 0x46 and rep[7] == pg, rep[:8]; got += rep[8:40]
    assert got == R.rd(FL_REC, 256), "pages"
    r0, rep = R.cmd(0, 10); assert rep[7] == 0xEE
    r0, rep = R.cmd(9); assert rep[6] == 0x46 and rep[7] == 0xEE, rep[:8]
    r0, rep = R.cmd(1); assert rep[7] == 1 and not any(R.rd(FL_REC, 256)), "clear"
    out.append("cmd 0x7E: 8 pages = both records byte for byte; page 10 and op 9 -> 0xEE; op 1 clears both")
    # 7. another cmd falls through to the rest of group 6 untouched
    reply = dn.mv(0x23006D08, dn.shift_of(M)); p = bytearray(48); p[5] = 0x7D; R.uc.mem_write(reply, bytes(p))
    R.uc.reg_write(C.UC_ARM_REG_SP, 0x2303E800); R.uc.reg_write(C.UC_ARM_REG_LR, 0x0E0F0001); R.uc.emu_start(y["crash_cmd"] | 1, 0x0E0F0000, count=2000)
    assert R.uc.reg_read(C.UC_ARM_REG_R0) == 0 and R.rd(reply, 48) == bytes(p), "cmd 0x7D touched"
    out.append("other cmds: crash_cmd returns 0 and leaves the request alone")
    for o in out: print("  ok  ", o)
    print(f"PASS: receiver crash log, {len(out)} cases (fl_vec {y['fl_vec']:#x}, fl_fatal {y['fl_fatal']:#x}, crash_cmd {y['crash_cmd']:#x})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
