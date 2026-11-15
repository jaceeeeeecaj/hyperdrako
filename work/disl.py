#!/usr/bin/env python3
"""disl.py -- disassemble a range with pc-relative literals resolved inline.

    ./.ko1-venv/bin/python3 work/disl.py HEX START END [--run-offset]   (addresses are flash addresses)

For RAM-resident code give flash addresses; the RAM run address is printed as 'R:' when START is inside a known RAM
code block (mouse: flash 0x0E086AB4 -> 0x23000C58).
"""
import struct
import sys
sys.path.insert(0, __file__.rsplit("/", 1)[0])
import dongle_dis as d

MOUSE_RAMCODE = (0x0E086AB4, 0x23000C58, 0x2BCC)


def main():
    im = d.Image(sys.argv[1])
    lo, hi = int(sys.argv[2], 0), int(sys.argv[3], 0)
    f, r, n = MOUSE_RAMCODE
    for i in d.CS.disasm(im.bytes_at(lo, hi - lo), lo):
        txt = f"{i.mnemonic} {i.op_str}"
        if i.mnemonic.startswith("ldr") and "[pc" in i.op_str:
            off = int(i.op_str.split("#")[1].rstrip("]"), 0)
            a = ((i.address + 4) & ~3) + off
            if im.in_image(a):
                txt += f"   ; ={im.word(a):#x}"
        run = f" R:{i.address - f + r:#x}" if f <= i.address < f + n else ""
        print(f"{i.address:08X}{run}  {txt}")


if __name__ == "__main__":
    main()
