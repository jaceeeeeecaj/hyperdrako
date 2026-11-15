#!/usr/bin/env python3
"""dongle_emu.py -- Unicorn harness for the receiver's radio-core (Cpurad) motion path.

Runs the real dispatcher `0x0E0C49F0` (one frame per call) against the real ring-queue code, with the kernel calls stubbed:
frames are put into ring queue 0 the way the radio ISR does (layout in out/analysis/abs_position.md), the dispatcher pops one and the
harness records what it hands on through `0x0E0C44BC(type, entry, len)`.

    from dongle_emu import Dongle
    d = Dongle("official-firmware/54H_dongle_Cpurad_App_v01.09.02.05.hex")
    d.put_frame(bytes([7, 0x02, flags, dxlo, dxhi, dylo, dyhi]))     # [len, hdr, flags, dx(2), dy(2)] ...
    out = d.dispatch()
"""
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "work"))

QBASE = 0x23006FC4           # ring queues, 0x280 bytes each (literal at 0x0E0B4DDC; queue 0 = frames from the mouse)
QSTRIDE, ENTRY0, ENTRY = 0x280, 0x0C, 0x19
DISPATCH = 0x0E0C49F0
PUSH_MSG = 0x0E0C44BC        # (type, data, len): hands a message to the protocol thread
STACK_TOP = 0x2303E000


class Dongle:
    def __init__(self, hex_path, patched=None):
        import hexload  # noqa: F401  (the repo's loader, through dongle_dis)
        import dongle_dis
        from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE, UC_HOOK_MEM_UNMAPPED
        self.img = dongle_dis.Image(hex_path)
        buf = bytearray(self.img.buf)
        for off, data in (patched or {}).items():                # {address: bytes} applied over the image (may extend it, erased flash reads 0xFF)
            if off - self.img.base + len(data) > len(buf):
                buf += b"\xff" * (off - self.img.base + len(data) - len(buf))
            buf[off - self.img.base:off - self.img.base + len(data)] = data
        self.uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        size = (len(buf) + 0xFFFF) & ~0xFFFF
        self.uc.mem_map(self.img.base, size)
        self.uc.mem_write(self.img.base, bytes(buf))
        self.uc.mem_map(0x23000000, 0x40000)
        self.uc.mem_map(0x2F000000, 0x100000)
        self.uc.mem_map(0x50000000, 0x10000000)
        self.pushed, self.calls = [], []
        self.stubs = {PUSH_MSG: self._push_msg}
        self.uc.hook_add(UC_HOOK_CODE, self._code)
        self.reset_queue()
        self.uc.mem_write(0x23006E18, struct.pack("<I", 1) + bytes([1]))      # radio-thread state: ready word, link byte (+4)
        self.uc.mem_write(0x23008152, b"\x01")                                # "link up": the dispatcher hands motion on only then

    # -- the ring queue, the same layout the radio ISR's put code writes (0x0E0C61F4)
    def reset_queue(self, q=0):
        base = QBASE + QSTRIDE * q
        self.uc.mem_write(base, bytes(QSTRIDE))
        self.uc.mem_write(base, bytes([0, 1, 0, 0, ENTRY, ENTRY]))          # full, empty, write idx, read idx, capacity, entry size
        self.pushed.clear()

    def put_frame(self, frame, q=0):
        """frame = the bytes the dispatcher sees from sp+0x10: [len, hdr, flags, ...]."""
        base = QBASE + QSTRIDE * q
        hdr = bytes(self.uc.mem_read(base, 6))
        full, empty, w, r, cap, _ = hdr
        if full:
            return False
        ent = base + ENTRY0 + ENTRY * w
        self.uc.mem_write(ent, bytes([len(frame) - 1]) + bytes(frame[1:]) if False else bytes(frame).ljust(ENTRY, b"\x00")[:ENTRY])
        w = (w + 1) % cap
        self.uc.mem_write(base + 2, bytes([w]))
        if w == r:
            self.uc.mem_write(base, bytes([1]))
        self.uc.mem_write(base + 1, bytes([0]))
        return True

    def ring(self, q=0):
        base = QBASE + QSTRIDE * q
        return bytes(self.uc.mem_read(base, QSTRIDE))

    # -- running
    def _push_msg(self, uc):
        from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2
        t, p, n = (uc.reg_read(r) for r in (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2))
        self.pushed.append((t, bytes(uc.mem_read(p, n)) if n else b""))
        return 1

    def _code(self, uc, address, size, _):
        from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_LR, UC_ARM_REG_PC
        fn = self.stubs.get(address)
        if fn is not None:
            uc.reg_write(UC_ARM_REG_R0, fn(uc))
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    def dispatch(self, entry=DISPATCH, regs=None, count=200000):
        """Run the dispatcher once; returns (return value, messages handed on)."""
        from unicorn.arm_const import UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_R0
        import unicorn.arm_const as C
        self.pushed.clear()
        for r, v in (regs or {}).items():
            self.uc.reg_write(getattr(C, "UC_ARM_REG_" + r.upper()), v)
        self.uc.reg_write(UC_ARM_REG_SP, STACK_TOP)
        self.uc.reg_write(UC_ARM_REG_LR, 0x2303F001)
        self.uc.mem_write(0x2303F000, b"\x00\xbf\x00\xbf")
        self.uc.emu_start(entry | 1, 0x2303F000, count=count)
        return self.uc.reg_read(UC_ARM_REG_R0), list(self.pushed)


if __name__ == "__main__":
    d = Dongle(sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(HERE), "official-firmware",
                                                                   "54H_dongle_Cpurad_App_v01.09.02.05.hex"))
    d.put_frame(bytes([7, 0x02, 0x01, 0x34, 0x12, 0x78, 0x56]))
    print(d.dispatch())
