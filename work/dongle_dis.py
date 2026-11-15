"""Generic Cortex-M (Thumb/Thumb-2) loader + disassembler for the receiver (dongle) images.
Unlike the mouse-era scripts (fwdis.py, decode.py, ...), this is NOT hardcoded to one image:
it takes the hex path and works for both 54H_dongle_Cpuapp_* and 54H_dongle_Cpurad_*.

Usage (from the repo root; `./ko1 setup` makes the venv):
    ./.ko1-venv/bin/python3 work/dongle_dis.py official-firmware/54H_dongle_Cpuapp_App_v01.09.02.05.hex 0x0E04161A 0x0E0416C0
"""
import struct
import sys

sys.path.insert(0, "work")
import hexload  # noqa: E402

import capstone  # noqa: E402

CS = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB | capstone.CS_MODE_MCLASS)
CS.detail = True
CS.skipdata = True      # without it capstone stops at the first undecodable word and whole-image scans truncate


class Image:
    def __init__(self, path):
        self.path = path
        self.base, self.buf, self.recs, self.blob, self.segs, self.holes = hexload.load_hex(path)
        self.end = self.base + len(self.buf)

    def word(self, addr):
        return struct.unpack_from("<I", self.buf, addr - self.base)[0]

    def bytes_at(self, addr, n):
        o = addr - self.base
        return bytes(self.buf[o:o + n])

    def in_image(self, addr):
        return self.base <= addr < self.end

    def find_bytes(self, needle):
        """All image addresses where `needle` occurs."""
        out, i = [], 0
        while True:
            i = self.buf.find(needle, i)
            if i < 0:
                return out
            out.append(self.base + i)
            i += 1

    def find_word_refs(self, target):
        """Every 4-byte-aligned word in the image whose value is exactly `target`
        (a literal-pool pointer to that address, e.g. a string or function pointer)."""
        out = []
        for off in range(0, len(self.buf) - 3):
            if struct.unpack_from("<I", self.buf, off)[0] == target:
                out.append(self.base + off)
        return out

    def disasm(self, start, end, show=True):
        off = start - self.base
        out = []
        for i in CS.disasm(bytes(self.buf[off:end - self.base]), start):
            out.append(i)
            if show:
                print("%08X  %-14s %-8s %s" % (i.address, i.bytes.hex(), i.mnemonic, i.op_str))
        return out


def main():
    if len(sys.argv) < 4:
        sys.exit("usage: dongle_dis.py HEX.hex START END  (hex addresses, e.g. 0x0E04161A 0x0E0416C0)")
    img = Image(sys.argv[1])
    start, end = int(sys.argv[2], 16), int(sys.argv[3], 16)
    img.disasm(start & ~1, end)


if __name__ == "__main__":
    main()
