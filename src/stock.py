"""stock.py -- the official mouse firmware the source build starts from (plan/41: was out/modbuild.py STOCK_PATH, IMAGE_BASE and
out/stats_patch.py load_image)."""
import os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IMAGE_BASE = 0x0E067000
STOCK_PATH = os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex")


def load_image(path=STOCK_PATH):
    from ko1_flash import load_hex
    base, img = load_hex(path)
    if base != IMAGE_BASE:
        sys.exit(f"{path}: image base 0x{base:08X}")
    return bytes(img)
