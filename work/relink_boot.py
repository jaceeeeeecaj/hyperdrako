"""relink_boot.py -- the image's own start-up copies (z_bss_zero, z_data_copy) of a relinked image: RAM code, .data with our variables, .bss with ours zeroed.  main(dev) -> None"""
import os, struct, sys, tempfile
sys.path[:0] = ["out", "work", "."]
import relink, subprocess
from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS
import unicorn.arm_const as C
ZERO, COPY = {"mouse": (0x0E07AD94, 0x0E07C1F8), "dongle": (0x0E0BB740, 0x0E0BCB58)}, None
SRC = """
unsigned long v_init[3] = {0x11223344, 5, 6}; unsigned long v_zero[5]; const unsigned long v_const = 0xC0115747;
unsigned long *v_ptr = &v_init[1];
__attribute__((used, section(".text.v_use"))) unsigned long v_use(void) { return v_init[0] + ++v_zero[2] + v_const + *v_ptr; }
"""


def boot(M, dev):
    uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS); uc.ctl_set_cpu_model(16 if False else C.UC_CPU_ARM_CORTEX_M33)
    uc.mem_map(0x0E060000, 0xB0000); uc.mem_map(0x23000000, 0x40000); uc.mem_write(M.base, M.buf); uc.mem_write(0x23000000, b"\xA5" * 0x40000)
    ret = 0x0E0F0000; uc.mem_write(ret, b"\x00\xbf" * 8)
    for a in ZERO[dev]:
        uc.reg_write(C.UC_ARM_REG_SP, 0x2303F000); uc.reg_write(C.UC_ARM_REG_LR, ret | 1); uc.emu_start(M.A(a) | 1, ret, count=2000000)
    return uc


def sym(M):
    import re
    r = subprocess.run([relink.SDK + "nm", f"{M.t}/a.elf"], capture_output=True, text=True).stdout
    return {m[2]: int(m[1], 16) for m in re.finditer(r"^([0-9a-f]{8}) \w (\w+)$", r, re.M)}


def image_check(M, dev="mouse"):
    """Any built image: after its own start-up copies, the RAM code, .data (stock's and our C's) and .bss (zeroed, nothing past it) are as linked."""
    y = sym(M); uc = boot(M, dev); s = M.s
    rd = lambda a, n: bytes(uc.mem_read(a, n))
    n = y["r_data"] - s.rlo
    assert rd(s.rlo, n) == M.get(s.rlo, n), "RAM code"
    dl = y["r_data_end"] - y["r_data"]; img = M.buf[y["d_databss"] - M.base:y["d_databss"] - M.base + dl]
    assert rd(y["r_data"], dl) == bytes(img), ".data (with ours)"
    assert not any(rd(y["r_bss"], y["r_bss_end"] - y["r_bss"])), ".bss (with ours)"
    assert rd(y["r_bss_end"] + 8, 8) == b"\xA5" * 8, "zeroed too far"
    return y


def check(dev, big=0):
    t = tempfile.mkdtemp(); p = os.path.join(t, "extra.c")
    open(p, "w").write(SRC + (f'__attribute__((used, section(".text.v_big"))) void v_big(void) {{ __asm__ volatile(".rept {big}; nop; .endr"); }}' if big else ""))
    c = relink.c_replacements(dev, extra=[p]); c["keep"] = ["v_use"] + (["v_big"] if big else [])
    M = relink.Moved(dev, 0, None, c); y = sym(M); uc = boot(M, dev); s = M.s
    rd = lambda a, n: bytes(uc.mem_read(a, n))
    n = y["r_data"] - s.rlo
    assert rd(s.rlo, n) == M.get(s.rlo, n), "RAM code"
    dl = relink.DATA[dev][1]; img = M.buf[y["d_databss"] - M.base:y["d_databss"] - M.base + dl]
    assert rd(y["r_data"], dl) == img, ".data"
    assert struct.unpack("<3I", rd(y["v_init"], 12)) == (0x11223344, 5, 6) and struct.unpack("<I", rd(y["v_ptr"], 4))[0] == y["v_init"] + 4, "our .data"
    assert not any(rd(y["r_bss"], y["r_bss_end"] - y["r_bss"])) and y["r_bss"] <= y["v_zero"] < y["r_bss_end"], ".bss with ours"
    assert rd(y["r_bss_end"] + 8, 8) == b"\xA5" * 8, "zeroed too far"
    ret = 0x0E0F0000
    uc.reg_write(C.UC_ARM_REG_LR, ret | 1); uc.emu_start(y["v_use"] | 1, ret, count=100)
    assert uc.reg_read(C.UC_ARM_REG_R0) == (0x11223344 + 1 + 0xC0115747 + 5) & 0xFFFFFFFF
    return M, y


if __name__ == "__main__":
    for dev in ("mouse", "dongle"):
        for big in (0, 4000):
            M, y = check(dev, big); print(dev, "big" if big else "", "ok: RAM code", hex(y["__ramcode_used"] - M.s.rlo), "of", hex(y["r_data"] - M.s.rlo), "data", hex(y["r_data"]), "bss", hex(y["r_bss"]), "noinit", hex(y["r_noinit"]), "image", len(M.buf))
