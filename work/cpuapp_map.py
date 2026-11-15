"""Dock Cpuapp memory map for the display engine (AGENT_TASK_dongle_display.md, section 2, R1..R8).

Re-derives from the stock images: MPU regions, RAM extents, the unused libc malloc arena, the framebuffer page
table, the lcd_app redraw hook sites, the shared IPC block users, and flash references past the Cpuapp image.

    python3 work/cpuapp_map.py [official-firmware/54H_dongle_Cpuapp_App_v01.09.02.05.hex]
"""
import struct
import sys

sys.path.insert(0, "work")
import dongle_dis as d  # noqa: E402

APP = "official-firmware/54H_dongle_Cpuapp_App_v01.09.02.05.hex"
RAD = "official-firmware/54H_dongle_Cpurad_App_v01.09.02.05.hex"
DATA_FLASH, DATA_RAM = 0x0E045AD4, 0x2F000F68        # .data load offset (rx_layout_patch.py)


def ram_init(im, ram):
    """Initial value of a .data word, read from its flash copy."""
    return im.word(ram + DATA_FLASH - DATA_RAM)


def lit_refs(im, lo, hi):
    out = {}
    for a in range(im.base, im.end - 3, 4):
        w = im.word(a)
        if lo <= w < hi:
            out.setdefault(w, []).append(a)
    return out


def main():
    im = d.Image(sys.argv[1] if len(sys.argv) > 1 else APP)
    rad = d.Image(RAD)
    print(f"Cpuapp image {im.base:#x}..{im.end:#x}, MSP {im.word(im.base):#x}, reset {im.word(im.base + 4):#x}")

    print("\nR1 MPU regions (base, name ptr, attr, end):")
    for a in (0x0E0452D0, 0x0E0452E0):
        base, name, attr, end = struct.unpack_from("<IIII", im.buf, a - im.base)
        print(f"  {base:#010x}..{end + 0x1F:#010x} attr {attr:#x}")

    lo, hi = struct.unpack_from("<II", im.buf, 0x0E03FC54 - im.base)
    print(f"\nR2 bss (zeroed by 0x0E03FC44): {lo:#x}..{hi:#x}")

    arena = im.word(0x0E03D9E0)
    heap = im.word(0x0E03D9E4)
    refs = lit_refs(im, heap, heap + 1)
    print(f"\nR3 malloc arena: align8({arena:#x})..0x2F080000 = {(0x2F080000 - ((arena + 7) & ~7)) // 1024} KB; "
          f"heap struct {heap:#x} referenced at {[hex(a) for a in refs.get(heap, [])]} (1 = init only)")

    print("\nR5 framebuffer page table 0x2F0005A0 (initial .data values): cmd ptr, data ptr per page")
    for p in range(8):
        cmd, data = ram_init(im, 0x2F0005A0 + 8 * p), ram_init(im, 0x2F0005A4 + 8 * p)
        print(f"  page {p}: cmd {cmd:#x}  data {data:#x}")

    print("\nR6 lcd_app redraw call sites:")
    for i in d.CS.disasm(im.bytes_at(0x0E03BF68, 0x80), 0x0E03BF68):
        if i.mnemonic == "bl" and i.op_str == "#0xe03ba48":
            print(f"  {i.address:#x} bl redraw")

    print("\nR7 shared block 0x2F0BF000..0x2F0BFFFF literal users:")
    for name, img in (("app", im), ("rad", rad)):
        for w, at in sorted(lit_refs(img, 0x2F0BF000, 0x2F0C0000).items()):
            print(f"  {name} {w:#x} at {[hex(a) for a in at]}")

    print("\nR8 flash literals outside each image (0x0E000000..0x0E1FFFFF):")
    for name, img in (("app", im), ("rad", rad)):
        for w, at in sorted(lit_refs(img, 0x0E000000, 0x0E200000).items()):
            if not img.in_image(w & ~1):
                print(f"  {name} {w:#x} at {hex(at[0])}")


if __name__ == "__main__":
    main()
