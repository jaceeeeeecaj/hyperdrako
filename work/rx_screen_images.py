"""Dump the receiver dock screen's images (Cpuapp v01.09.02.05) as ASCII art.

    ./.ko1-venv/bin/python3 work/rx_screen_images.py official-firmware/54H_dongle_Cpuapp_App_v01.09.02.05.hex

draw_image(id) (0x0E03B9C0) takes [x, y, w, h] from the table at 0x0E044D48 and the bitmap pointer from the RAM
table at 0x2F000508; both the pointer table and the bitmaps are .data, initialised from flash at RAM + DATA_OFF
(pinned by the k_timer initialiser: RAM 0x2F000F68 <-> flash 0x0E045AD4). Bitmaps are SSD1306 column format:
one byte = 8 vertical pixels (LSB on top), pages of `w` bytes.
"""
import sys

sys.path.insert(0, "work")
from dongle_dis import Image  # noqa: E402

GEOM, PTRS = 0x0E044D48, 0x2F000508
DATA_OFF = 0x0E045AD4 - 0x2F000F68


def images(img):
    out = []
    for i in range(23):
        x, y, w, h = img.buf[GEOM - img.base + 4 * i:GEOM - img.base + 4 * i + 4]
        ram = img.word(PTRS + DATA_OFF + 4 * i)
        out.append((i, x, y, w, h, ram, ram + DATA_OFF))
    return out


def render(img, flash, w, h):
    rows = []
    for yy in range(h):
        rows.append("".join("#" if (img.buf[flash - img.base + (yy // 8) * w + xx] >> (yy % 8)) & 1 else "."
                            for xx in range(w)))
    return rows


if __name__ == "__main__":
    img = Image(sys.argv[1])
    for i, x, y, w, h, ram, flash in images(img):
        print(f"== image {i:#04x}: x={x} y={y} w={w} h={h} bitmap RAM {ram:#010x} flash {flash:#010x}")
        if i:
            for r in render(img, flash, w, h):
                print("   " + r)
