#!/usr/bin/env python3
"""ram_dis.py -- disassemble RAM-resident code of the mouse image the way it runs: branches are relative to the RAM address, calls to flash go through `ldr.w pc` thunks.

    ram_dis.py FLASH_START FLASH_END       (flash addresses inside 0x0E086AB4 .. +0x2BCC; output shows RAM addresses, literals and thunk targets resolved)
"""
import struct
import sys
sys.path.insert(0, __import__("os").path.dirname(__import__("os").path.dirname(__import__("os").path.abspath(__file__))))
import ko1_flash
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS

SRC, RUN, LEN = 0x0E086AB4, 0x23000C58, 0x2BCC
STOCK = "official-firmware/54H_mouse_Cpurad_App_v01.09.02.05.hex"


def main(a0, a1, path=STOCK):
    b, img = ko1_flash.load_hex(path)
    code = bytes(img[SRC - b:SRC - b + LEN])
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)

    def word(ram):
        return struct.unpack_from("<I", code, ram - RUN)[0]

    def thunk(ram):
        ins = list(md.disasm(code[ram - RUN:ram - RUN + 8], ram))
        if ins and ins[0].mnemonic == "ldr.w" and ins[0].op_str.startswith("pc, [pc"):
            return word(ram + 4)
        return None
    for i in md.disasm(code[a0 - SRC + 0:a1 - SRC], a0 - SRC + RUN):
        extra = ""
        if i.mnemonic.startswith("ldr") and "[pc" in i.op_str:
            off = int(i.op_str.split("#")[1].rstrip("]"), 16)
            pc = (i.address + 4) & ~3
            if 0 <= pc + off - RUN < LEN - 3:
                extra = f"   ; = {word(pc + off):#x}"
        if i.mnemonic in ("bl", "b.w", "b") and i.op_str.startswith("#"):
            t = int(i.op_str[1:], 16)
            if RUN <= t < RUN + LEN:
                th = thunk(t)
                extra = f"   ; -> flash {th & ~1:#x}" if th else f"   ; -> RAM {t:#x} (flash {t - RUN + SRC:#x})"
        print(f"{i.address:#x} (flash {i.address - RUN + SRC:#x}): {i.mnemonic} {i.op_str}{extra}")


if __name__ == "__main__":
    main(int(sys.argv[1], 0), int(sys.argv[2], 0))
