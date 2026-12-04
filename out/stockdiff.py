#!/usr/bin/env python3
"""stockdiff.py -- our C against the stock function it replaces (plan/24 step 0), in Unicorn: the same random state through both.

Compared: all RAM outside the stack, peripheral reads and writes in order, calls into the rest of stock (target, arguments the callee's spec
names, basepri there), the return value where the function has one, r4..r11 / sp / basepri at the exit, faults. Not compared: RAM access order,
time (instruction counts are collected). Also collected: which instructions of the stock function the trials reached.

    stockdiff.py mouse|dongle [--trials N] [--only NAME] [--mut SRC:OLD=>NEW]     exit status 1 on any difference
"""
import argparse, collections, os, random, re, struct, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, ROOT]
import cbuild, ko1_flash  # noqa: E402

CODE, RET, SP = 0x0E0F0000, 0x23038000, 0x23030000
AS_STUBS = (0x0E0EFFA0, 0x0E0EFFB0)                        # (anti-slam's handlers in a variant check: as_wlft, as_wlnd)


def thumb_bl(at, to):
    """the 4 bytes of `bl to` at `at` (Thumb-2, +-16 MB)"""
    off = to - (at + 4); assert -(1 << 24) <= off < (1 << 24) and not off & 1
    s_ = (off >> 24) & 1; i1 = (off >> 23) & 1; i2 = (off >> 22) & 1; j1 = (~i1 ^ s_) & 1; j2 = (~i2 ^ s_) & 1
    hi = 0xF000 | s_ << 10 | (off >> 12) & 0x3FF; lo = 0xD000 | j1 << 13 | j2 << 11 | (off >> 1) & 0x7FF
    return struct.pack("<HH", hi, lo)
STK_LO, STK_HI = 0x2302E000, 0x23031000
IMG = {"mouse": (0x0E086AB4, 0x23000C58, 0x2BCC), "dongle": (0x0E0C44BC, 0x230007A0, 0x3B48)}
OUTB = 0x2301A000                                          # scratch the callers pass (inputs, output buffers)


class Fn:
    """stock address, size, argument builder(rng, put) -> [r0..], state builder(rng, put), externals, returns; stop {external: n}: a thread's loop,
    the run ends at that external's n-th call (its callee-saved registers then hold locals: not compared)"""
    def __init__(self, name, addr, size, setup, ret=False, stop=None, stubs=None):
        self.name, self.addr, self.size, self.setup, self.ret, self.stop = name, addr, size, setup, ret, stop or {}
        self.stubs = stubs or {}                           # (externals for this function's test only: a global one changes other functions' tests, where
                                                           #  stock reaches the same function another way, or an existing entry is redefined, 2026-11-29)


# externals: address -> (argument names compared, answers[, registers the callee keeps[, fill: (register, source, n)]]).  'm8@1' = 8 bytes at r1
KEEP = ("R1", "R2", "R3", "R12")                           # (atomic_get 0x230036D8 / 0x23003700: `lda r0, [r0]; bx lr`, stock's callers rely on it)
EXT = {
    "mouse": {0x0E07B370: (["r0"], None), 0x0E0737EC: (["r0"], None), 0x0E0737D0: (["r0"], None), 0x0E07B000: (["r0", "m4@1"], [0, 0, 0, 1]), 0x0E082A86: (["r0"], None),
              0x0E07B3D8: (["r0"], [0]), 0x0E07B17C: (["r0"], [0]), 0x0E07B26C: (["r0"], [0]), 0x0E07BEE0: (["r0", "r1"], None), 0x0E073844: ([], None), 0x0E073384: ([], None), 0x0E06E448: ([], [0, 1, 1, 1, 2]),
              0x0E068B64: ([], None), 0x0E068B9C: ([], None), 0x0E06B964: ([], None), 0x0E06C2F8: (["r0", "r1", "r2"], [0, 1]),
              0x2300284C: (["r0", "r1", "r2"], [0, 1]), 0x23002D10: ([], None), 0x23001D64: ([], None), 0x23002954: ([], None),
              0x0E07CC54: ([], None), 0x0E06A9C4: (["r0"], None), 0x2301B300: ([], None), 0x23001DFC: ([], None), 0x23002930: ([], None), 0x2301B000: (["r0", "r1"], None), 0x2301B100: ([], None), 0x2301B200: ([], None)},
    "dongle": {0x0E0BCFE8: (["r0"], [0, 0x2301C000, 0x2301C000, 0x2301C000]), 0x0E0C29CE: (["r0", "r1"], None),
               0x0E0B22FC: (["r0", "r1"], None), 0x230007EC: (["r0", "m@1"], None), 0x0E0B1DCC: ([], None), 0x0E0BFF3C: (["r0", "r1", "r2", "m8@2"], [0, 0, 5]),
               0x23001700: (["r0"], None), 0x23000E90: ([], None), 0x0E0C2692: (["r0"], None), 0x0E0B4A74: ([], None), 0x23001098: ([], None), 0x23001570: ([], None)},
}

RELINK_ONLY = {"mouse": ("link_hook38", "link_hook3c", "link_hook40", "set_channel", "radio_stop", "radio_off_ch3", "link_set_up", "link_lost", "connect_msg",
                         "search_tick", "search_reset", "long_pick", "ka_frame", "rate_set", "send_chunks", "link_start", "send_now", "rring_put", "rring_get", "msg_take", "long_done", "msg_post", "long_thread", "link_thread",
                         "btn_timer", "pin_level", "btn_tstart", "btn_edge", "btn_send", "btn_liftoff", "btn_main", "status_msg", "btn_sample2", "macro_step", "proto_cmd",
                         "btn_dispatch", "btn_wk_d8c", "btn_wk_dd8", "btn_wk_fe4", "btn_wk_903c", "btn_wk_9094", "btn_fall", "btn_rise", "wheel", "flag_ae83", "dppi_off04",
                         "paw_kick", "evt_post", "boot_mode", "link_mode", "bring_put", "q_reset", "read_disp", "led_thread", "rf_test", "pkt_send", "btn_init", "batt_thread", "led_cmd", "key_cmd", "macro_store_cmd", "key_action_work", "prof_apply_work", "usb_status_cb", "radio_init", "sensor_init", "spi_init", "btn_sense", "gpio_dispatch", "rate_apply")}   # (the vendor batches: LINK_C, source builds only)   # (plan/26 step 5: the source build's (work/relink.py); the patched image's C keeps stock's)


def map_nvic(uc):
    """the NVIC page (radio_stop clears pending interrupts), unless a harness built on Machine has it already"""
    try: uc.mem_map(0xE000E000, 0x1000)
    except Exception: pass  # noqa: BLE001


def u8(v): return bytes([v & 255])
def u16(v): return struct.pack("<H", v & 0xFFFF)
def u32(v): return struct.pack("<I", v & 0xFFFFFFFF)


def ring(r, put, base, stride, slots, slot, hdr, lens=None, size=None):
    cap = r.randint(2, slots)
    h, t = r.randrange(cap), r.randrange(cap)
    k = r.random()
    if k < .2: t = h; st = (0, 1)
    elif k < .4: t = h; st = (1, 0)
    elif h == t: st = (0, 1)
    else: st = (0, 0)
    put(base, bytes([*st, h, t, cap, size if size is not None else r.randint(17, 25)]) + r.randbytes(stride - 6))
    for i in range(slots):
        if lens:
            put(base + hdr + slot * i, u8(r.choice(lens)))


def mq(r, put, lens=None):
    for i in range(3 + 4):
        ring(r, put, 0x2300B4E9 + 0x12A * i, 0x12A, 24, 12, 10, lens)


def dq(r, put, lens=range(1, 24)):
    for i in range(5):
        ring(r, put, 0x23005DDC + 0x280 * i, 0x280, 24, 25, 12, lens)


def rb(r, put, *addrs, vals=(0, 0, 1, 1, 2, 3, 7, 0x80, 0xFF)):
    for a in addrs:
        put(a, u8(r.choice(list(vals) + [r.randrange(256)])))


def m_qput(r, put):
    mq(r, put); put(OUTB, r.randbytes(16)); return [r.randrange(3), r.choice([0, OUTB, OUTB, OUTB]), r.choice([0, 1, 4, 11])]
def m_qget(r, put): mq(r, put); put(OUTB, r.randbytes(32)); return [r.randrange(3), OUTB, r.choice([1, 4])]
def m_qgetl(r, put): mq(r, put, range(0, 12)); put(OUTB, r.randbytes(32)); return [r.randrange(3), OUTB + 2, OUTB]
def m_qcount(r, put): mq(r, put); return [r.randrange(3)]
def m_spi(r, put):
    put(0x23003B4C, u32(0x5F9A5000)); put(0x5F9A5108, u32(r.choice([0, 1, 1, 1]))); put(0x2300AAC7, u8(r.choice([0, 1, 1])))
    put(0x23009D28, u32(OUTB + 0x100)); put(OUTB + 0x144, u32(r.choice([0, 0x2301B001, 0x2301B001]))); put(0x230084C4, u32(OUTB)); put(0x2300AAC6, r.randbytes(1))
    put(0x230084CC, u32(0)); return []
def m_dec(r, put):
    rb(r, put, 0x2300BD2D, vals=(0, 1, 1, 1)); put(OUTB, r.randbytes(8)); put(0x2300A868, u32(r.choice([0, 0x2301B001]))); put(0x2300A8F8, r.randbytes(4))
    put(0x2300BD22, r.randbytes(2)); put(0x2300A966, r.randbytes(6)); return [r.choice([0, OUTB, OUTB, OUTB]), r.choice([0, 6, 6, 6])]
def m_state(r, put): rb(r, put, 0x2300B20E, 0x2300B20F, vals=(0, 0, 1, 1, 2)); return []
def m_send(r, put):
    mq(r, put); rb(r, put, 0x2300B20E, 0x2300B20F, vals=(0, 1, 1, 1, 1)); put(0x2300B20A, u8(r.randrange(3))); put(OUTB, bytes([r.randrange(60), 0, r.randrange(3)]) + r.randbytes(20))
    return [r.choice([5, 7, 7, 8, 8, 9, 9, 9, 3, 4, 6]), OUTB]
def m_mcb(r, put):
    mq(r, put); put(0x2300B20E, u8(r.choice([0, 1, 1, 1, 1, 1, 1]))); put(0x2300B20F, u8(r.choice([0, 1, 1, 1, 2])))
    z = lambda: u16(r.choice([0, 0, 1, 0xFFFF, r.randrange(65536)]))
    put(0x2300A94C, z() + z()); put(0x2300A944, u16(r.randrange(65536)) + u16(r.randrange(65536)))
    for a, bits in ((0x23009D44, (2,)), (0x23009C74, (0x10, 0x20))):
        put(a, u32(sum(b for b in bits if r.random() < .4) | r.getrandbits(32) & ~0x32 & 0xFFFFFFFF))
    put(0x23009D40, r.randbytes(4)); rb(r, put, 0x2300AE88, 0x2300AB84); put(0x2300AE68, r.randbytes(8))
    put(OUTB, u8(r.choice([0, 1])) + u8(r.choice([0, 1])) + z() + z()); return [OUTB]
def m_fb(r, put):
    mq(r, put, range(0, 11)); put(OUTB, r.randbytes(24)); put(0x2300B1F5, r.randbytes(7)); rb(r, put, 0x2300B20C, 0x2300B20D)
    put(0x2300B1F8, u8(r.choice([0, 0, 1, 3, 4, 5]))); put(0x2300B1FA, u8(r.choice([0, 0, 2]))); put(0x2300B1F7, u8(r.choice([0, 0, 1]))); put(0x2300B1FB, u8(r.choice([0, 1])))
    put(0x2300B20B, u8(r.choice([0, 0, 1, 2, 0x1F, 255]))); return [r.choice([OUTB] * 15 + [0])]
def m_slot(r, put):
    for o in (0x144, 0x148, 0x14C, 0x150, 0x154, 0x158): put(0x53028000 + o, u32(r.choice([0, 1])))
    rb(r, put, 0x2300B210, 0x2300B202, vals=(0, 1, 1)); put(0x2300B399, u8(r.choice([0, 1, 1, 2, 2, 3]))); put(0x2300B1FE, u8(r.choice([0, 0, 1])))
    put(0x2300B1FF, u8(r.choice([0xFF, 0, 5]))); put(0x2300B396, r.randbytes(1)); put(0x2300B200, r.randbytes(1)); put(0x2300B172, r.randbytes(1))
    put(0x23009E6C, u32(r.choice([0, 0x2301B101]))); put(0x23009E68, u32(r.choice([0, 0x2301B201]))); put(0x5302C400, r.randbytes(4)); put(0x5302C520, u32(r.choice([0, 0, 4]))); return []

def m_start(r, put):
    mq(r, put, range(0, 11)); g = 0x2300B20E
    put(g, bytes([1, r.choice([0, 1, 1, 1]), r.choice([0, 1, 1, 1, 1]), 0, r.choice([0, 1, 1]), r.choice([0, 1]), r.randrange(40)])); put(0x2300B206, u8(r.randrange(2)))
    put(0x2300B214, u8(r.randrange(60))); put(0x2300B215, r.randbytes(0x7F)); put(0x2300B294, r.randbytes(0x40))
    put(0x2300B2D4, u8(r.randrange(60)) + r.randbytes(0xBF)); put(g + 0x186, u8(r.choice([4, 6, 8, 8, 8, 8, 8, 1, 3, 0, 2])))
    put(0x2300B201, u8(r.choice([0, 2, 3, 255]))); put(0x2300B204, r.randbytes(1)); put(0x2300B203, r.randbytes(1)); put(0x2300B202, r.randbytes(1))
    n = r.choice([0, 1, 5, 40, 0x100]); put(0x23009E8C, u32(r.choice([n, n + 1, n + 2, 1, 40]))); put(0x23009E90, u32(n)); put(0x2300A95A, r.randbytes(2) + u8(r.choice([0, 1, 2, 3, 4, 4, 255])))
    put(0x2300B3A0, r.randbytes(5) + r.randbytes(1)); put(0x23004768, r.randbytes(8)); put(0x2300B396, r.randbytes(1)); put(0x2300B399, u8(r.choice([0, 1, 1, 2, 2])))
    put(0x2300B39A, r.randbytes(1)); put(0x2300B39C, u8(r.choice([0, 1, 5, 255]))); put(0x2300B39D, u8(r.choice([0, 2, 6, 200]))); put(0x2300B39E, u8(r.choice([0, 1, 254, 255]))); put(0x2300B39F, u8(r.choice([0, 0, 1])))
    put(0x2300B172, r.randbytes(1) + u8(r.choice([0, 0, 1]))); put(0x2300B174, u8(r.randrange(60)) + r.randbytes(0x7F))
    put(0x2300B1F4, u8(r.choice([0, 0, 1])) + u8(r.choice([0, 0, 1])) + r.randbytes(10) + u8(r.choice([0, 0, 1]))); put(0x2300B1F8, u8(r.choice([0, 0, 3]))); put(0x2300B1F7, u8(r.choice([0, 0, 1])))
    put(0x2300B20B, u8(r.choice([0, 0, 1]))); put(0x2300A962, r.randbytes(2)); put(0x5302C400, r.randbytes(4)); put(0x5302C70C, r.randbytes(4)); return []

def m_bound(r, put):
    g = 0x2300B20E
    put(g, bytes([r.choice([0, 1, 1, 1, 1]), r.choice([0, 1, 1]), r.choice([0, 1, 1])])); put(g + 0x186, u8(r.choice([4, 4, 8, 8, 8, 6, 0])))
    put(0x2300B396, bytes([r.choice([0, 1, 3, 255]), r.choice([0, 1, 2, 9]), r.choice([0, 1, 2, 9]), r.choice([0, 1, 1, 1, 2, 2, 3])])); put(0x2300B39D, u8(r.choice([0, 1, 2, 6])))
    p = r.choice([125, 250, 1000]); put(0x2300A962, u16(p)); put(0x5302854C, u32(r.choice([p, p, p + 30, 5])))
    put(0x2300B172, u8(r.choice([0, 1, 1]))); put(0x2300B1F4, bytes([0, 0, r.choice([0, 1]), r.choice([0, 0, 1])])); put(0x2300B1FE, bytes([r.choice([0, 0, 1]), r.choice([0, 1, 2, 4, 254, 255]), r.randrange(2)]))
    n = r.choice([0, 1, 50, 300, 65535]); put(0x2300A954, u16(r.randrange(600)) + u16(r.choice([n, n + 1 & 65535, n + 2 & 65535, 900])) + u16(n))
    put(0x23009E84, struct.pack("<f", r.choice([0.0, 12.0, 398.0, 399.0, 400.0, 1000.0]))); put(0x23009E88, r.randbytes(4)); put(0x2300B395, u8(r.choice([r.randrange(256), 73, 74, 124, 125, 98, 99, 60, 61, 62, 63]))); put(0x2300AACE, u8(0))
    put(0x23009E08, r.randbytes(4)); put(0x23009E1C, r.randbytes(4)); return []
def m_irq(r, put):
    g = 0x2300B20E
    for o, v in ((0x21C, [0, 1, 1, 1, 1]), (0x208, [0, 1]), (0x20C, [0, 1])): put(0x5302C000 + o, u32(r.choice(v)))
    put(g, bytes([1, r.choice([0, 0, 1]), r.randrange(2), 0, r.randrange(2), r.choice([0, 0, 1, 1])])); st = r.choice([1, 3, 3, 3, 4, 4, 6, 6, 6, 6, 6, 6, 2, 8, 0]); put(g + 0x186, u8(st))
    put(0x5302CE0C, u32(r.choice([0, 1, 1, 1, 1, 1, 1]))); k = r.randrange(8); put(0x2300B207, u8(k)); put(0x5302CE10, u32(r.choice([k] * 7 + [k + 1])))
    ln = r.choice([6, 10, 11, 30]); put(g + 0x86, u8(r.choice([0xA, 0xB, 0xB, 0xA, 7])) + u8(r.choice([0xAD] * 6 + [1])) + u8(r.randrange(8)) + r.randbytes(0x3D)); put(g + 0x46, r.randbytes(0x40))
    put(0x2300B203, r.randbytes(3)); put(0x2300B206, u8(r.randrange(8))); put(0x23004770, bytes(r.randrange(8) for _ in range(8))); put(0x2300B3A0, r.randbytes(6)); put(0x2300B3A7, u8(r.choice([0, 0, 0, 1])))
    put(0x2300B208, u8(r.choice([0, 1]))); put(0x2300B399, u8(r.choice([1, 1, 2, 2, 0]))); put(0x2300B396, r.randbytes(1)); put(0x53028300, u32(r.choice([0, 0x100000, 0xFFFFFFFF])))
    put(g + 0x146, u8(6) + r.randbytes(1) + u8(r.choice([0xA8, 0xA8, 0xAA, 0xAA, 0xA9, 1])) + r.randbytes(20)); put(0x2300B1F4, bytes([0, 0, 0, r.choice([0, 0, 1]), 0, 0, 0, r.randrange(256), r.choice([0, 1]), r.choice([0, 1, 2, 3, 5]), r.choice([0, 1, 1, 2]), r.randrange(256)]))
    put(0x2300B202, r.randbytes(1)); put(0x2300B173, r.randbytes(1)); put(0x2300B1B4, r.randbytes(6)); put(0x23009E64, u32(r.choice([0, 0x2301B101]))); put(0x2300A958, r.randbytes(6)); put(0x2300A962, u16(r.choice([125, 250, 1000])))
    put(0x23009E00, u32(0)); put(0x23009E08, u32(r.choice([0, 1]))); put(0x23009E0C, u32(0)); put(0x23009E14, u32(5)); put(0x23009E90, r.randbytes(8)); put(0x5302C400, r.randbytes(4)); put(0x5302C70C, r.randbytes(4)); put(0x5302854C, u32(r.randrange(100, 2000))); return []

# ---- the link's control (plan/26 step 5)
def ops(r, put):                                          # the link's ops table: hooks either empty or a stub that returns (the scratch's bx lr)
    for o in (0x24, 0x28, 0x2C, 0x30, 0x34, 0x38, 0x3C, 0x40): put(0x23009E20 + o, u32(r.choice([0, 0, 0x2301B301])))
    put(0x23009E20 + 0xE, u16(r.choice([0, 1, 2, 5, 300, r.randrange(65536)]))); put(0x23009E20 + 0x10, u16(r.randrange(65536))); put(0x23009E20 + 0x18, r.randbytes(4))
def m_hook(r, put): ops(r, put); return []
def m_hook40(r, put): ops(r, put); mq(r, put); put(0x2300B1B4, u8(r.choice([0, 1, 5, 12, 20]))); put(0x2300B1B5, r.randbytes(24)); return []
def m_chan(r, put): put(0x5302C70C, r.randbytes(4)); return [r.choice([2, 26, 40, 60, 76, 78, r.randrange(256)])]
def m_rstop(r, put):
    for o in list(range(0x140, 0x15C, 4)) + list(range(0x540, 0x560, 4)): put(0x53028000 + o, r.randbytes(4))
    return []
def m_none(r, put): return []
def m_lflags(r, put): rb(r, put, 0x2300B20E, 0x2300B20F, 0x2300B210, 0x2300B211, 0x2300B212); return []
def m_lost(r, put):
    m_rstop(r, put); rb(r, put, 0x2300B20E, 0x2300B20F, 0x2300B210, 0x2300B211, 0x2300B212, 0x2300B394, 0x2300B204, 0x2300B203, vals=(0, 1, 1, 2, 4, 8))
    put(0x23009E18, r.randbytes(4)); put(0x23009E04, r.randbytes(4)); return []
def m_conn(r, put): ops(r, put); rb(r, put, 0x2300B39B); put(OUTB, r.randbytes(16)); return [r.choice([0, 1, 2]), OUTB]
def m_search(r, put):
    ops(r, put); rb(r, put, 0x2300B213, 0x23004767, vals=(0, 1, 1, 9, 12)); n = r.choice([0, 1, 3, 10, 600]); put(0x23009E20 + 0xE, u16(n))
    put(0x23009E94, u32(r.choice([0, 2 * n - 2, 2 * n - 1, 2 * n, r.getrandbits(32)]) & 0xFFFFFFFF)); return []
def m_long(r, put):
    mq(r, put); rb(r, put, 0x2300B1F8, vals=(0, 0, 0, 3, 5))
    if r.random() < .3:                                    # (a third: queues 3..6 all empty)
        for i in range(3, 7): put(0x2300B4E9 + 0x12A * i, bytes([0, 1, 0, 0, 8, 20]))
    return []
def m_ka(r, put): put(OUTB, r.randbytes(8)); return [OUTB]
def m_qflag(r, put): put(0x2300B3A7, r.randbytes(0x142 * 7)); return [r.randrange(7)]
CODES = [0x80, 0x40, 0x20, 0x10, 0x08, 0x04, 0x02, 0x01, 0x03, 0x07, 0, 0xFF]
def m_rate(r, put): put(0x2300B39A, u8(r.choice(CODES))); return []
def m_ae83(r, put): put(0x2300AE83, r.randbytes(1)); return []
def m_dppi(r, put): put(0x53022508, u32(0)); return []
def m_kick(r, put): put(0x2300BD2D, u8(r.choice([0, 1, 1, 1]))); return []
def m_evt(r, put):
    put(0x2300AE84, u8(r.choice([0, 1, 1, 1]))); put(OUTB, r.randbytes(32)); put(0x2301B800, r.randbytes(0x20))
    return [r.getrandbits(8), r.choice([OUTB, OUTB, 0]), r.choice([0, 1, 5, 16, 17, 40])]
def m_boot(r, put):
    put(0x2FC0FFF4, u32(r.choice([0x13572468, 0, r.getrandbits(32)]))); p = r.randrange(5); put(0x230064F4, u8(p))
    put(0x230064F0 + 0xD6 * p + 0x10, u16(r.choice([0xFFFF, 0, 3, 1000]))); return []
def m_lmode(r, put):
    put(0x23009E94, r.randbytes(4)); put(0x2300B20E, r.randbytes(8)); put(0x23004767, r.randbytes(1)); return [r.choice([0, 0, 1, 1, 2, 7])]
def m_qreset(r, put): put(0x2300B3A7, r.randbytes(0x142 * 7)); return [r.randrange(7)]
def m_bring(r, put):
    i = r.randrange(3); b = 0x2300B4E9 + 0x12A * i; cnt = r.choice([2, 5, 8, 24])
    put(b, u8(r.choice([0, 0, 0, 1])) + u8(r.randrange(2)) + u8(r.randrange(cnt)) + u8(r.randrange(cnt)) + u8(cnt) + r.randbytes(0x12A - 5)); put(OUTB, r.randbytes(16))
    return [i, r.choice([OUTB, OUTB, 0]), r.choice([0, 1, 4, 9, 12])]
def m_disp(r, put):                                       # (the read dispatcher, 0x0E0709B4: the divider, the tick op, the mode, the counts and the button byte)
    put(0x2300AE8A, u8(r.choice([0, 1, 1, 2, 3])) + u8(r.choice([0, 0, 1, 2, 254])))
    put(0x23009D28, u32(r.choice([0, OUTB + 0x100, OUTB + 0x100]))); put(OUTB + 0x140, u32(r.choice([0, 0, 0x2301B301])))
    put(0x2300AE68, r.randbytes(8)); put(0x2300A94C, u16(r.choice([0, 0, 1, 0xFFFF, 300]))); put(0x2300A94E, u16(r.choice([0, 0, 2, 0xFFFE, 1000])))
    put(0x2300AE88, r.randbytes(1)); put(0x2300AB84, r.randbytes(1))
    put(0x23009D44, u32(r.choice([0, 0, 2, 3, 0x12, r.getrandbits(32)]))); put(0x23009C74, u32(r.choice([0, 0, 0x10, 0x11, r.getrandbits(32)]))); return []
def m_btn(r, put):                                         # (a button's GPIOTE edge interrupt, 0x23001058 / 0x23001130: the instance, the record, the lockout, the polarity)
    G = 0x5F934000; ch = r.randrange(8); btn = r.randrange(10)
    put(OUTB, u32(G)); put(OUTB + 0x40, r.randbytes(5) + u8(ch) + u8(btn) + r.randbytes(1))
    put(0x2300A977, r.randbytes(12 * 10)); put(0x2300A977 + 12 * btn + 0xA, u8(r.choice([0, 0, 0, 1])))
    put(G + 0x510 + 4 * ch, u32(r.getrandbits(32) & ~0x30000 | r.choice([0, 1, 2, 2, 1, 3]) << 16))
    return [OUTB, OUTB + 0x40]
_STOCK = {}
def STOCK_RO(a, n):                                        # (bytes of the stock mouse image, e.g. its constant tables)
    if "m" not in _STOCK: _STOCK["m"] = ko1_flash.load_hex(os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex"))[:2]
    base, buf = _STOCK["m"]; return buf[a - base:a - base + n]
WKS = {0x23000F3C: (["r0", "r1"], [0, 1, 2, 3, 4, 5, 6]), 0x23000E10: (["r0", "r1"], None), 0x0E068664: (["r0", "r1"], [0, 1])}
def m_btimer(r, put):                                      # (the debounce timer, 0x23000F3C: the state bytes, the binding set and bytes)
    b = r.randrange(10); put(0x2300A977, r.randbytes(12 * 10))
    put(0x2300A977 + 12 * b, u8(r.choice([0, 1, 1, 2])) + u8(r.choice([0, 1])) + r.randbytes(8) + u8(r.choice([0, 0, 1])))
    put(0x2300AE77, u8(r.randrange(3))); put(0x2300AA21, r.randbytes(7 * 3 + 16 * 10))
    return [b | r.choice([0, 0, 0x80]), r.choice([0, 1])]
def m_tstart(r, put):                                      # (the lockout start, 0x23000C60: two fast-path records and callbacks, five work-item records)
    b = r.randrange(10) | r.choice([0, 0, 0x80])
    recs = [0x23008394, 0x23008390, 0x230083BC, 0x230083B8, 0x230083AC, 0x230083A8, 0x23008384, 0x2300837C, 0x23008378]
    for k, p in enumerate(recs):
        put(p, u32(OUTB + 0x40 + 8 * k)); put(OUTB + 0x40 + 8 * k + 6, u8(r.choice([b, r.randrange(256), r.randrange(256)])))
    for p in (0x230083BC, 0x230083B8):
        if r.random() < .3: put(p, u32(0))
    for p in (0x230083D0, 0x230083CC): put(p, u32(r.choice([0, 0x23003731])))
    return [b, r.choice([0, 0, 0, 1, 5, 30, 1000, 0x8000, 0x30000, r.getrandbits(32)])]
def m_bedge(r, put):                                       # (a button's edge, 0x23000E10: the state bytes, the binding set and bytes)
    b = r.randrange(10); put(0x2300A977, r.randbytes(12 * 10))
    put(0x2300A977 + 12 * b, u8(r.choice([0, 1, 1, 2])) + u8(r.choice([0, 1])) + r.randbytes(8) + u8(r.choice([0, 0, 1])))
    put(0x2300AE77, u8(r.randrange(3))); put(0x2300AA21, r.randbytes(7 * 3 + 16 * 10))
    return [b | r.choice([0, 0, 0x80]), r.choice([0, 1])]
def m_bdisp(r, put):                                        # (the dispatch, 0x230016AC: the binding's bytes, the pressed mask, the atomic button word)
    put(OUTB + 0x40, u8(r.choice([1, 2, 3, 8, 0x10, 0x11, 0, r.randrange(1, 9)])) + r.randbytes(7))
    put(0x2300A91E, r.randbytes(2)); put(0x23009D40, r.randbytes(4))
    return [r.choice([0, 1, 1, 1, 2, 5]), r.choice([0, 1, 1, 2]), r.randrange(16), OUTB + 0x40]
def m_bsend(r, put):                                        # (the thread's send, 0x0E06A604: the binding's bytes, the atomic button word)
    put(OUTB + 0x40, u8(r.choice([1, 2, 3, 8, 0x10, 0x11, 0, r.randrange(1, 9)])) + r.randbytes(7)); put(0x23009D40, r.randbytes(4))
    return [r.choice([0, 1, 1, 1, 2, 5]), r.choice([0, 1, 1, 2]), OUTB + 0x40]
def m_liftoff(r, put):                                     # (the lift-off thread, 0x0E068A00: the binding records, the mode's records, the profile's lift byte)
    put(0x2300452D, bytes(r.choice([0, 1, 2, 3, 3, 4, 8, 0x10, 0x11, r.randrange(256)]) if j % 7 == 0 else r.randrange(256) for j in range(7 * 12)))
    recs = [0x2300452D + 7 * r.randrange(12) for _ in range(4)]
    for p in (0x230083AC, 0x230083A8, 0x230083BC, 0x230083B8, 0x23008394, 0x23008390): put(p, u32(r.choice(recs + [0, 0x2300452D + 7 * r.randrange(12)])))
    put(0x230064F0, r.randbytes(0xD6 * 5 + 0x20)); put(0x230064F4, u8(r.randrange(5))); put(0x2300A977, r.randbytes(12 * 128))   # (the profile area first: it covers the index)
    return []
def m_bmain(r, put):                                       # (the button event thread, 0x0E069F78: one queue message, the DPI table, the key slots, the hold records)
    t = r.choice([1, 1, 2, 4, 5, 6, 7, 7, 7, 8, 13, 15, 16, 17, 18, 3, 9, 0, 19])
    b0 = r.choice([1, 2, 3, 8, 0x10, 0x11, 0, 4, r.randrange(256)]) if t != 7 else r.choice([1, 2, 3, 4, 5, 6, 7, 0, 8])
    put(OUTB + 0x500, r.randbytes(0x44))                   # (what the macro lookup 0x0E07D8CA writes: its stub copies it to r1)
    put(OUTB + 0x300, bytes([r.choice([0, 1, 1, 2]), t]) + u16(r.randrange(7)) + bytes([b0]) + r.randbytes(4) + bytes(3))
    n = r.choice([1, 2, 3, 5, 7, 0]); put(0x2300AE46, bytes([n, r.choice([0, max(0, n - 1), r.randrange(8)])]) + r.randbytes(4 * 8))
    put(0x2300AE8C, bytes(r.choice([0, 0, r.randrange(256)]) for _ in range(8))); put(0x2300A9CD, bytes(r.choice([0, 0, 0xFF, r.randrange(256)]) if r.random() < .5 or k % 12 else 0 for k in range(84)))   # (the records' first bytes often all 0: the first hold starts the timer)
    put(0x23009D28, u32(r.choice([0, OUTB + 0x400]))); put(OUTB + 0x410, u32(r.choice([0, 0x23003731])))
    put(0x230064F0, r.randbytes(0xD6 * 5 + 0x60)); put(0x230064F4, u8(r.randrange(5))); put(0x2300AE88, r.randbytes(1)); put(0x23009D44, r.randbytes(4)); put(0x23009D40, r.randbytes(4))
    return []
def m_status(r, put):                                      # (the status message, 0x0E06E608: the ring, its head, the flags, the profile)
    put(0x2300AE8C, r.randbytes(0x50)); put(0x2300AE41, u8(r.choice([0, 1, 5, 6, 7, 7, 8, 9])))
    put(0x2300AE84, u8(r.choice([0, 0, 1]))); put(0x2300AE83, u8(r.choice([0, 1, 1, 2]))); put(0x2300AE46, r.randbytes(6))
    put(0x230064F0, r.randbytes(0xD6 * 5 + 0x60)); put(0x230064F4, u8(r.randrange(5)))
    for a_ in (0x2300473C, 0x2300AE80, 0x2300AE81, 0x2300B395): put(a_, r.randbytes(1))
    put(0x23006780 + 0x19, u8(r.choice([2, 2, 0, 1]))); put(0x2300A974, u8(r.choice([1, 1, 0, 2])))
    return [r.choice(list(range(0, 37)) + [1, 9, 9, 6, 25, 33])]
def m_sample2(r, put):                                     # (the two-pin sample, 0x230014C8: two records, the channel descriptor, the GPIOTE base, the levels, the lockouts)
    for k, p in enumerate((0x230083AC, 0x230083A8)):
        put(p, u32(OUTB + 0x40 + 8 * k)); put(OUTB + 0x40 + 8 * k, r.randbytes(6) + u8(r.choice([0, 1, 2, 0x81, 0x85, r.randrange(256)])) + r.randbytes(1))
    put(0x2300839C, u32(OUTB + 0x60)); put(OUTB + 0x60, r.randbytes(8)); put(0x23008398, u32(OUTB + 0x70)); put(OUTB + 0x70, u32(0x5F934000))
    put(0x2300452C, u8(r.choice([0, 1]))); put(0x2300452B, u8(r.choice([0, 1]))); put(0x2300A977, bytes(r.choice([0, 0, 1]) for _ in range(12 * 128)))
    put(0x2300AE77, u8(r.randrange(3))); put(0x2300AA21, bytes(r.choice([1, 1, 0, 2, r.randrange(256)]) for _ in range(7 * 3 + 16 * 128)))
    return []
def m_macro(r, put):                                       # (the macro tick, 0x0E06DB14: the slots, what they hold, the counts, the reports' state; one fetched instruction)
    sl = bytearray()
    for k in range(20):
        on = r.random() < .35
        d = r.choice([0, 1, 1, 2, 5]); pos = r.choice([0, 2, 10, 50]); end = r.choice([pos + 4, pos + 40, pos, pos - 2 if pos else 0])
        sl += bytes([1 if on else 0, r.randrange(256), r.choice([1, 2, 3, 4, 0, 5]), r.choice([0, 1, 2, 3])]) + r.randbytes(2) + u32(d) + u32(pos) + u32(r.getrandbits(32)) + u32(r.getrandbits(32)) + u32(end & 0xFFFFFFFF)
    put(0x2300AC39, bytes(sl))
    put(0x2300AB09, bytes(r.choice([0, 0, 1, 2, 0xFF]) for _ in range(0x2300AC39 - 0x2300AB09)))   # (the counts and what the slots hold)
    put(0x2300AB85, bytes(r.choice([0, 0, 0, r.randrange(256)]) for _ in range(9 * 20)))
    put(0x2300AE8C, bytes(r.choice([0, 0, r.randrange(256)]) for _ in range(0x20)))
    put(0x23005E88, r.randbytes(1)); put(0x23009C60, r.randbytes(4)); put(0x23009C70, r.randbytes(8)); put(0x23009D40, r.randbytes(4))
    put(0x2300A944, r.randbytes(4)); put(0x2300AB84, r.randbytes(1))
    put(OUTB + 0x300, bytes([r.choice([1, 1, 2, 2, 3, 3, 4, 5, 6, 7, 8, 9, 9, 10, 10, 16, 32, 33, 34, 35, 0, 12, 40])]) + bytes(r.choice([0, 1, 2, 0x1F, r.randrange(256)]) for _ in range(7)))
    return []
PROTO_CMDS = [0x00, 0x02, 0x05, 0x06, 0x07, 0x08, 0x0D, 0x0E, 0x15, 0x19, 0x1A, 0x1B, 0x1C, 0x1D, 0x7F, 0x80, 0x81, 0x82, 0x83, 0x85, 0x86, 0x87, 0x88, 0x8A, 0x8E,
              0x95, 0x99, 0x9A, 0x9B, 0x9C, 0x9D, 0xFF, 0x01, 0x10, 0x1E, 0x50, 0x7E, 0x84, 0x90, 0x9E, 0xC0, 0xFE]
def m_ledcmd(r, put):                                      # (the protocol's LED command, 0x0E06F810: the packet's op, profile and slot, the profiles, the wake flags)
    put(0x230064F0, r.randbytes(0xD6 * 5)); put(0x230064F4, u8(r.randrange(5)))
    pk = bytearray(r.randbytes(0x40))
    pk[5] = r.choice([0, 0, 1, 2, 3, 0x80, 0x80, 0x81, 0x82, 4, 0x7F, 0x83, 0xFF]); pk[6] = r.choice([0, 1, 1, 2, 3, 3, r.randrange(256)])
    pk[7] = r.choice([0, 1, 2, 3, 0xFF, r.randrange(256)])
    put(0x23009CE4, bytes(pk)); put(0x2300473D, u8(r.choice([0, 1]))); put(0x2300AE81, u8(r.choice([0, 1])))
    return []


def m_keycmd(r, put):                                      # (the protocol's key-record command, 0x0E06F690: the op, profile, key and entry; records with that key)
    key = r.randrange(256)
    prof = bytearray(r.randbytes(0xD6 * 5))
    for p_ in range(5):
        for k in range(7):
            if r.random() < .4: prof[0xD6 * p_ + 0x6D + 16 * k] = key
    put(0x230064F0, bytes(prof)); put(0x230064F4, u8(r.randrange(5)))
    pk = bytearray(r.randbytes(0x40))
    pk[5] = r.choice([0, 0, 0x80, 0x80, 1, 0x81, 3, 0x83, 2, 0x82, 0xFF]); pk[6] = r.choice([0, 1, 1, 2, 3, 3, r.randrange(256)])
    pk[7] = r.choice([key, key, key, r.randrange(256)]); pk[8] = r.choice([0, 1, 2, r.randrange(24)])
    put(0x23009CE4, bytes(pk)); return []


def m_mscmd(r, put):                                       # (the protocol's macro-store command, 0x0E06FA38: the op, the id, the value; the helpers' answers)
    pk = bytearray(r.randbytes(0x40)); pk[5] = r.choice([0, 1, 2, 3, 4, 5, 6, 0x80, 0x81, 0x82, 0x83, 0x84, 0x85, 0x86, 0x87, 0xFF])
    put(0x23009CE4, bytes(pk)); put(OUTB + 0x200, r.randbytes(0x30)); return []


def m_kaw(r, put):                                         # (the key-action work item, 0x0E069DE4: the action, the DPI stages, the rate indexes, the LOD codes, the driver)
    T = bytes(STOCK_RO(0x0E086704, 4))
    prof = bytearray(r.randbytes(0xD6 * 5))
    for p_ in range(5): prof[0xD6 * p_ + 0x59] = r.choice(list(T[:3]) + [r.randrange(256)])
    put(0x230064F0, bytes(prof)); put(0x230064F4, u8(r.randrange(5)))
    put(0x2300AA91, bytes([r.choice([0, 1, 1, 1]), r.choice([1, 1, 2, 2, 3, 3, 4, 4, 0, 5]), r.randrange(256), r.randrange(256), r.randrange(256)]))
    n = r.randint(1, 7); put(0x2300AE46, bytes([n, r.choice([0, n - 1, n, r.randrange(8)])]) + r.randbytes(4 * 9))
    put(0x2300AE74, bytes(r.choice([0, 3, 5, 6, 7, r.randrange(256)]) for _ in range(5))); put(0x2300AE84, u8(r.choice([0, 1])))
    put(0x23009D24, u8(r.choice([2, 3, 3, 4]))); q = r.choice([0, OUTB + 0x400, OUTB + 0x400, OUTB + 0x400]); put(0x23009D28, u32(q))
    put(OUTB + 0x410, u32(r.choice([0, 0x2301B001]))); put(OUTB + 0x418, u32(r.choice([0, 0x2301B001])))
    return []


def m_papply(r, put):                                      # (the profile-apply work item, 0x0E06EA9C: the profiles, the active one, the driver's hooks)
    prof = bytearray(r.randbytes(0xD6 * 5))
    for p_ in range(5): prof[0xD6 * p_ + 0x3E] = r.choice([0, 1, 2, 4, 7, r.randrange(256)]); prof[0xD6 * p_ + 0x5C] = r.choice([0, 0, 1])
    put(0x230064F0, bytes(prof)); put(0x230064F4, u8(r.randrange(5)))
    put(0x23009D28, u32(OUTB + 0x400))
    hk = lambda o: r.choice([0, 0x2301B001 if o == 0x10 else 0x2301B401, 0x2301B001 if o == 0x10 else 0x2301B401])   # (+0x10 the DPI: two arguments; the rest one)
    put(OUTB + 0x400, b"".join(u32(hk(4 * k)) for k in range(12)))
    return [0x23007490]


def m_usbcb(r, put):                                       # (the USB status callback, 0x0E070D90: the event, the mode, USB on, the HID busy flags)
    put(OUTB, u8(r.choice([0, 1, 2, 3, 4, 5, 6, 0xFF])))
    put(0x2300AE71, bytes([r.choice([0, 1, 2, 3, 3, 7]), r.choice([0, 1]), r.choice([0, 1, 2, 3, 3, 4])]))
    for o in (0x5A, 0xB6, 0x112): put(0x23003BDC + o, u8(r.choice([0, 0, 0, 1])))
    put(0x23009D34, u32(r.choice([0, 0x23012345]))); put(0x23009D2C, r.randbytes(8))
    return [r.getrandbits(32), OUTB]


def m_rinit(r, put):                                       # (the radio's set-up, 0x0E071EA4: the address word, FICR's trims, the radio's registers read back)
    put(0x23009E20 + 0x18, r.randbytes(4))
    for k in range(10): put(0x0FFFE458 + 4 * k, u32(r.choice([0xFFFFFFFF, 0xFFFFFFFF, r.getrandbits(32)])))
    put(0x5302C7E4, r.randbytes(4)); put(0x5302C8A0, u32(r.choice([0x80000000, 0x58120E, 0x58090E, r.getrandbits(32)])))
    put(0x5302C500, u32(r.choice([9, r.getrandbits(32)])))
    return []


def m_sinit(r, put):                                       # (the sensor's start-up, 0x0E070808: the type, the active profile, the driver's answers)
    prof = bytearray(r.randbytes(0xD6 * 5))
    for p_ in range(5): prof[0xD6 * p_ + 0x5C] = r.choice([0, 0, 1])
    put(0x230064F0, bytes(prof)); put(0x230064F4, u8(r.randrange(5))); put(0x2300AE70, r.randbytes(0x20)); put(0x23009D24, r.randbytes(8))
    return [r.choice([2, 3, 3, 3, 3, 0, 1, 4])]


def m_spiinit(r, put):                                     # (the sensor SPI's set-up, 0x0E06BB0C; the 0x8E instances (0x5F8E....) refuse the retained-RAM buffers: the 0 path)
    base = r.choice([0x5F9A5000, 0x5F9A5000, 0x5F9A5000, 0x5F8E6000, 0x5F8E7000])   # (the mouse's: 0x5F9A5000, read 2026-12-03; its byte 2 is the "instance" test's)
    put(0x23003B4C, u32(base))
    put(0x230084C0, u32(r.choice([0, 0, 1]))); put(0x230084C4, r.randbytes(12)); put(0x2300AAC8, u8(r.randrange(256)))
    return []


def m_bsense(r, put):                                      # (stock's GPIO edge handler, 0x23001208: the record (type, port, pin, button), the pin's SENSE, the key records)
    port = r.choice([0, 1, 2, 6, 7, 9]); pin = r.randrange(32)
    base = struct.unpack("<I", bytes(STOCK_RO(0x0E085B8C + 4 * port, 4)))[0]
    put(base + 0x80 + 4 * pin, u32(r.getrandbits(32) & ~0x30000 | r.choice([0, 1, 2, 3, 2, 3]) << 16))
    put(OUTB, bytes([r.choice([0, 1, 3, 3, 7]), port, pin, 0, 0, 0, r.randrange(7)]) + r.randbytes(9))
    put(0x2300A977, bytes(r.choice([0, 0, 0, 1]) if k % 12 == 0xA else r.randrange(256) for k in range(12 * 8)))
    put(0x2300AE77, u8(r.randrange(4)))
    put(0x2300AA21, bytes(r.choice([1, 1, 0, 2]) if k % 7 == 2 else r.choice([0, 1, 2, 5, 8, 9]) if k % 7 == 4 else r.randrange(256) for k in range(0x200)))
    put(0x230083D4, r.randbytes(8) + u32(r.choice([0, 1])) + u32(r.choice([0, 1]))); put(0x23009C70, r.randbytes(4))
    return [OUTB]


def m_gdisp(r, put):                                       # (the port interrupt's pin dispatch, 0x23001348: the key, the records' pin keys, the link mode and flags)
    key = r.choice([0x0105, 0x0912, 0x0000, r.randrange(0x10000)])
    for j, a in enumerate((0x230083BC, 0x230083B8, 0x23008394, 0x23008390, 0x23008384, 0x2300837C, 0x23008378)):
        buf = OUTB + 0x100 + 0x20 * j
        put(buf, r.randbytes(3) + u16(r.choice([key, key, key, r.randrange(0x10000)])) + r.randbytes(3))
        put(a, u32(buf if j >= 4 or r.random() < .8 else 0))
    for a in (0x230083B4, 0x230083B0, 0x2300838C, 0x23008388): put(a, u32(r.getrandbits(32)))
    return [key]


def m_rate(r, put):                                        # (the report-rate apply, 0x0E06E920: wired / radio mode, the profile's rate code and sensor-mode byte, the driver)
    prof = bytearray(r.randbytes(0xD6 * 5))
    for p_ in range(5):
        prof[0xD6 * p_ + 0x53] = r.choice([1, 2, 4, 8, 0x10, 0x20, 0x40, 0x80, 0, 3, 0x11, 0xFF]); prof[0xD6 * p_ + 0x5B] = r.choice([0, 0, 1])
    put(0x230064F0, bytes(prof)); put(0x230064F4, u8(r.randrange(5)))
    put(0x2300AE83, bytes([r.choice([0, 1, 1, 2]), r.choice([0, 0, 1])])); put(0x2300AE89, r.randbytes(2))
    put(0x23009D28, u32(r.choice([0, OUTB + 0x400, OUTB + 0x400, OUTB + 0x400])))
    put(OUTB + 0x400, u32(0) + u32(0) + u32(0x2301B501) + u32(r.choice([0, 0x2301B401, 0x2301B401])) + bytes(0x28) + u32(r.choice([0, 0x2301B401])))
    return []


def m_batt(r, put):                                        # (the battery thread, 0x0E06834C: the state, the sample index, the levels, the flags)
    lv = lambda: r.choice([0, 1, 2, 5, 15, 16, 50, 98, 99, 100, 100, r.randrange(256)])
    put(0x2300A970, bytes([r.choice([0, 0xFF, 0xFF, r.randrange(256)]), r.choice([0, 0, 1]), r.choice([0, 1, 2, 3, 3, 3, 3]), r.choice([0, 5, 15, 16, 0x20]),
                           r.choice([0, 1, 1, 2])]))
    put(0x2300473B, bytes([r.choice([0, 1]), lv(), r.choice([0, 0, 1])]))
    put(0x2300AE7D, bytes([r.choice([0, 1, 2]), r.choice([0, 1]), r.choice([0, 1, 2]), r.choice([0, 1, 2]), r.choice([0, 1]), lv()]))
    put(0x23004520, u8(r.randrange(256))); put(OUTB + 0x100, bytes([lv(), lv()])); put(0x23003AA8, r.randbytes(12))
    return []


def m_binit(r, put):                                       # (the buttons' init, 0x0E069B04: the sensor mode, the bindings' keys / timer bytes / codes, the profile flags)
    put(0x23006799, u8(r.choice([0, 1, 2, 3, 0xFF])))
    put(0x2300452D, bytes(r.choice([0, 0x10, 0x11, 1, 2, 3, 4, 5, 6, r.randrange(256)]) if j % 7 == 0 else r.choice([0xFF, r.randrange(256)]) if j % 7 == 5
                          else r.choice([0xFE, 0xFE, r.randrange(256)]) if j % 7 == 6 else r.randrange(256) for j in range(7 * 12)))
    put(0x230064F0, bytes(r.choice([0, 0, 1, r.randrange(256)]) for _ in range(0xD6 * 5))); put(0x230064F4, u8(r.randrange(5)))
    put(0x2300A970, r.randbytes(0x60)); put(0x23008368, r.randbytes(0x80))
    return []


def m_pkt(r, put):                                         # (the packet send, 0x0E06C348: the op, the data, the frame queue's ring and its newest frame)
    cap = r.randint(1, 8); h = r.randrange(cap)
    put(0x230087E0, bytes([r.choice([0, 0, 1]), r.choice([0, 1]), h, r.randrange(cap), cap]))
    for k in range(8):
        put(0x230087EC + 0x19 * k, r.randbytes(2) + u8(r.choice([3, 3, 0x43, 0x83, r.randrange(256)])) + r.randbytes(3)
            + r.choice([u16(r.choice([0x7FFF, 0x8000, 0x7F00, 0x80F0])), r.randbytes(2)]) + r.choice([u16(r.choice([0x7FFF, 0x8000, 0x7F00, 0x80F0])), r.randbytes(2)]) + r.randbytes(15))
    put(OUTB, r.randbytes(2) + r.choice([u16(r.choice([0x7FFF, 0x8000, 0x100, 0xFF00])), r.randbytes(2)]) * 2 + r.randbytes(58)); put(0x2300AACF, r.randbytes(1))
    return [r.choice([2, 2, 3, 3, 3, 3, 4, 5, 6, 7, 8, 9, 10, 0, 1, 11, 0xFFFFFFFF]), OUTB, r.choice([1, 2, 7, 8, 9, 12, 13, 16, 24, 25, 40, r.randint(1, 60)])]


def m_rftest(r, put):                                      # (the radio test thread, 0x0E0702C4: FICR's trims, the radio's words, the queue's messages)
    for k in range(10): put(0x0FFFE458 + 4 * k, u32(r.choice([0xFFFFFFFF, 0xFFFFFFFF, r.getrandbits(32)])))
    put(0x5302C7E4, r.randbytes(4)); put(0x5302C8A0, u32(r.choice([0x80000000, 0x58120E, 0x58090E, r.getrandbits(32)])))
    for j in range(3):
        put(OUTB + 0x300 + 0x20 * j, r.randbytes(5) + bytes([r.choice([0, 1, 2, 2, 2, 3, 4, 5, 0xFF]), r.choice([0, 3, 6, 7, 40]), r.choice([0, 1, 4, 8, 0xD8, 0xF4, 0x77]),
                                                   r.randrange(256), r.choice([0, 0, 1, 7]), r.randrange(256), r.choice([0, 0, 3]), r.choice([0, 1, 2, 3, 0xFF])]) + r.randbytes(19))
    put(0x2300AE66, u8(r.choice([0, 1]))); put(0x23009CBC, r.randbytes(0x14))
    return []


def m_led(r, put):                                         # (the LED thread, 0x0E06B104: the effect flags, the colours, the state counters)
    put(0x230064F0, bytes(r.choice([0, 1, r.randrange(256)]) if j % 0xD6 == 0x1B else r.randrange(256) for j in range(0xD6 * 5)))
    put(0x230064F4, u8(r.randrange(5)))
    put(0x2300A930, r.randbytes(0x10)); put(0x2300AA9F, u8(r.choice([0, 1, 2, 3, 4, r.randrange(256)])))
    put(0x2300AAAA, u8(r.choice([0, 1, 2, 3, 3, 4]))); put(0x2300AAB0, r.randbytes(3)); put(0x2300AAB7, r.randbytes(0x30))
    put(0x2300AABD, bytes([r.choice([0, 1]), r.choice([0, 0, 0, 1]), r.choice([0, 1, r.randrange(256)]), r.randrange(256), r.choice([0, 1, r.randrange(256)]),
                           r.choice([0, 0, 1, 2]), r.choice([0, 1]), r.choice([0x26, 0x27, 0x28, 0, 0xFF, r.randrange(256)]), r.choice([0, 1, 1, 1, 2])]))
    put(0x2300A936, u16(r.choice([0, 0xBB6, 0xBB7, 0xBB8, r.randrange(0x10000)])))
    put(0x2300A938, u16(r.choice([0x62, 0x63, 0x64, 0x3E6, 0x3E7, 0x3E8, r.randrange(0x10000)])))
    put(0x2300A93A, u16(r.choice([0xA5, 0xA6, 0xA7, 0x3E6, 0x3E7, 0x3E8, r.randrange(0x10000)])))
    put(0x2300A93C, u16(r.choice([0, 0xBB6, 0xBB7, 0xBB8, r.randrange(0x10000)])))
    put(0x23004581, u8(r.choice([0, 0, 1]))); put(0x2300473D, u8(r.choice([0, 1]))); put(0x2300849C, r.randbytes(4)); put(0x2300846C, r.randbytes(0x30))
    for a in (0x23008475, 0x23008481, 0x2300848D, 0x23008499): put(a, u8(r.choice([0, 0, 1])))
    put(0x2300AE7D, bytes([r.choice([0, 1]), 0, 0, r.choice([0, 1]), r.choice([0, 1]), 0, 0, r.choice([0, 1])]))
    put(0x23004508, u16(r.choice([0, 1, 0x3E6, 0x3E7, 0x3E8, r.randrange(0x10000)])) + u16(r.choice([0, 1, 5])))
    return []


def m_proto(r, put):                                       # (the protocol command, 0x0E06FC50: the shared packet, the profiles, the flags)
    c = r.choice(PROTO_CMDS)
    put(0x23009CE4, bytes([r.randrange(256), 0, 0, r.choice([0, 1, 4, 8, 0x16, 0x20, 0x30]), r.randrange(256), c, r.choice([0, 1, 2, 3, 4, 0xB0, 0xA0, 0xC0, r.randrange(256)]),
                           r.choice([0, 1, 2, 3, r.randrange(256)])]) + r.randbytes(56))
    put(0x230064F0, r.randbytes(0xD6 * 5 + 0x60)); put(0x230064F4, u8(r.randrange(5)))
    for a_ in (0x2300AE78, 0x2300AE81, 0x2300473C): put(a_, r.randbytes(1))
    put(0x2300A974, u8(r.choice([1, 1, 0]))); put(0x2300836C, u32(r.choice([3, 3, 1, 2]))); put(0x23006782, r.randbytes(0x50))
    if r.random() < .3: put(0x230064F0 + 0xD6 * r.randrange(5) + 0x10, u16(0xFFFF))
    return []
def m_pin(r, put):                                         # (a pin's level, 0x0E068664: a port with an entry in stock's table, its IN register;
    port = r.choice([0, 1, 2, 6, 7, 9])                    #  ports 3, 4, 5, 8 have none (0): stock reads 0xC there, never used)
    base = struct.unpack("<I", bytes(STOCK_RO(0x0E085B8C + 4 * port, 4)))[0]
    put(base + 0xC, r.randbytes(4)); return [port, r.randrange(32)]
def m_wk(recp, lvlp=None):                                 # (the debounce work items: the record, its port / pin / button, a cached level)
    def f(r, put):
        put(recp, u32(OUTB + 0x40)); put(OUTB + 0x40, r.randbytes(1) + u8(r.randrange(10)) + u8(r.randrange(32)) + r.randbytes(3) + u8(r.randrange(10)) + r.randbytes(1))
        if lvlp: put(lvlp, u8(r.choice([0, 1])))
        return []
    return f
def m_wheel(r, put):                                       # (the wheel, 0x0E06A9C4: the profile's mode and timeout, the pins, the history, the hold and flag state)
    p = r.randrange(5); put(0x230064F4, u8(p)); base = 0x230064F0 + 0xD6 * p
    put(base + 0x14, u8(r.choice([0, 0, 1, 1, 2, 2, 3, 3, 4, 7]))); put(base + 0x15, u16(r.choice([0, 1, 5, 100, 0xFFFF])))
    put(0x5F93820C, u32(r.choice([0, 4, 8, 12]) | r.getrandbits(32) & ~0xC))
    put(0x2300AE86, u8(r.randrange(4))); put(0x2300AE87, u8(r.choice([0, 1, 2, 3, 3, 0])))
    put(0x2300AE85, u8(r.choice([0x07, 0x38, 0x34, 0x0B, 0x0D, 0x1C, 0x01, 0x0E, 0x32, r.getrandbits(8)])))
    put(0x2300A922, u16(r.choice([0, 1, 1]))); put(0x2300A9CC, u8(r.choice([0, 2, 3, 3, 4]))); put(0x2300A9CB, u8(r.choice([0, 1])))
    put(0x2300A920, u16(r.choice([0, 1, 5, 99, 100, 101, 0xFFFF])))
    put(0x2300452D + 0x53, u8(r.randrange(4))); put(0x2300452D + 0x4C, u8(r.randrange(4))); put(0x2300AE77, u8(r.randrange(3)))
    put(0x2300AA21, r.randbytes(7 * 3 + 16 * 4))
    if r.random() < .25:                                   # (a step held to a detent with the "recent" flag still valid: mode 1 / 3's flagged sends)
        last = r.choice([0, 3]); put(0x2300AE86, u8(last)); put(0x2300AE87, u8(last)); put(0x5F93820C, u32(0xC if last == 3 else 0))
        put(0x2300AE85, u8(0x01 if last == 3 else 0x0E)); put(0x2300A922, u16(1)); put(0x2300A9CC, u8(3)); put(0x2300A9CB, u8(1))
        put(base + 0x14, u8(r.choice([1, 3]))); put(base + 0x15, u16(0xFFFF)); put(0x2300A920, u16(r.choice([0, 5])))
    return [r.getrandbits(32)]
def m_chunks(r, put):
    mq(r, put); put(OUTB, r.randbytes(80)); return [r.randrange(8), OUTB, r.choice([1, 2, 4, 5, 6, 9, 10, 11, 14, 23, 40])]
def m_lstart(r, put):
    ops(r, put); m_rstop(r, put)
    rb(r, put, 0x2300B20E, 0x2300B211, vals=(0, 1, 1, 1)); rb(r, put, 0x2300B213, vals=(0, 1)); rb(r, put, 0x2300B39B, 0x2300B206, 0x2300B3A6, vals=(0, 1, 2))
    put(0x2300B39A, u8(r.choice(CODES))); put(0x2300A960, u16(r.choice([250, 125, 500]))); put(0x5302C400, r.randbytes(4)); put(0x5302C220, u32(0))
    return []
def m_now(r, put):
    slot = r.choice([125, 250, 500, 1000]); put(0x2300A962, u16(slot)); put(0x5302855C, u32(r.choice([0, 10, slot - 96, slot - 95, slot - 94, slot // 2, slot, slot + 20])))
    put(0x5302C520, u32(r.choice([0, 0, 0, 1, 3]))); put(0x5302C400, r.randbytes(4)); put(0x23009E90, u32(r.choice([0, 1, 5])))
    rb(r, put, 0x2300B20D, 0x2300B39F, 0x2300B204, 0x2300B203, vals=(0, 1, 2, 0x13, 0x3F)); put(0x2300B39A, u8(r.choice(CODES))); put(0x2300B2D4, r.randbytes(16))
    return [r.choice([0, 1, 2, 0x10, 0x1F, 0xFF])]
def rrings(r, put):
    for i in range(3):
        cap = r.choice([0, 1, 2, 5, 24]); h, tl = (r.randrange(cap) if cap else 0), (r.randrange(cap) if cap else 0)
        put(0x2300B3A7 + 0x142 * i, bytes([r.choice([0, 0, 1]), r.choice([0, 0, 1]), h, tl, cap]) + bytes(r.choice([0, 1, 5, 12]) if k % 13 == 5 else r.randrange(256) for k in range(0x13D)))
def m_rput(r, put): rrings(r, put); put(OUTB, r.randbytes(16)); return [r.randrange(3), r.choice([0, OUTB, OUTB]), r.choice([0, 1, 5, 12])]
def m_rget(r, put): rrings(r, put); put(OUTB, r.randbytes(16)); return [r.randrange(3), r.choice([0, OUTB, OUTB, OUTB]), r.choice([0, OUTB + 0x80, OUTB + 0x80])]
def m_take(r, put):
    rrings(r, put); rb(r, put, 0x2300B20E, 0x2300B20F, vals=(0, 1, 1, 1)); put(OUTB + 0x100, u32(r.choice([0, OUTB, OUTB]))); put(OUTB, r.randbytes(16))
    return [r.choice([0, OUTB + 0x100, OUTB + 0x100])]
def m_ldone(r, put): rb(r, put, 0x2300AE67, vals=(0, 0, 1)); put(OUTB, r.randbytes(64)); put(0x23009CE4, r.randbytes(64)); return [OUTB, r.choice([0, 1, 7, 20, 64])]
def m_post(r, put): put(0x2300855C, u32(r.choice([0, 1, 1]))); put(OUTB, r.randbytes(4)); return [OUTB]
def m_lthread(r, put):
    m_lstart(r, put)
    for a_, v in ((0x23009E04, (0, 0, 1)), (0x23009E18, (0, 1, 2, 5)), (0x23009E0C, (0, 0, 1, 7)), (0x23009E08, (0, 1)), (0x23009E1C, (0, 98, 99, 100)),
                  (0x23009E00, (0, 1)), (0x23009E14, (0, 8, 9, 10)), (0x23009DFC, (0, 1)), (0x23009E10, (0, 8, 9, 12))):
        put(a_, u32(r.choice(v)))
    return []
def m_lmsg(r, put):
    rrings(r, put); rb(r, put, 0x2300B20E, 0x2300B20F, vals=(1, 1, 1, 0)); rb(r, put, 0x2300AE67, vals=(0, 0, 1)); put(0x2300855C, u32(r.choice([0, 1, 1])))
    b = 0x2300B3A7                                         # (ring 0's next entry: a message with a header)
    cap = r.choice([2, 5, 24]); tl = r.randrange(cap); n = r.choice([1, 2, 4, 6, 12])
    hdr = r.choice([4, 5, 5, 3]) | r.choice([0, 8]) << 0 | r.choice([1, 1, 2, 3, 9]) << 4
    put(b, bytes([0, 0, (tl + 1) % cap, tl, cap])); put(b + 13 * tl + 0xA, bytes([n + 1, hdr]) + r.randbytes(n + 2))
    for a_ in (0x2300B0E4, 0x2300B0E5, 0x2300B0E6, 0x2300B0E7): put(a_, u8(r.choice([0, 0, 3, 10, 30, 70])))
    put(0x2300B0E8, bytes([r.randrange(80), r.choice([0, 1, 1])]) + r.randbytes(6)); put(0x2300B12D, u8(r.randrange(80))); put(0x23009D9D, u8(r.choice([0, 6, 20, 64, 255])))
    return []
def m_read(r, put):
    put(0x5F9A2140, u32(r.choice([0, 1, 1, 1, 1]))); put(0x23009D28, u32(r.choice([0, OUTB + 0x100, OUTB + 0x100, OUTB + 0x100]))); put(OUTB + 0x140, u32(r.choice([0, 0x2301B301, 0x2301B301])))
    put(0x2300AE8A, u8(r.choice([0, 1, 1, 2, 255])) + u8(r.choice([0, 0, 1, 254, 255]))); put(0x2300AACB, u8(r.choice([0, 1, 2, 8])) + u8(r.choice([0, 1, 6, 7, 255]))); put(0x2300AAC9, u8(r.choice([0, 1, 4, 255])))
    p = r.randrange(5); put(0x230064F4, u8(p)); put(0x230064F0 + 0xD6 * p + 0x17, u8(r.choice([0, 0, 1, 2, 5]))); m_mcb(r, put); return []
def spi_st(r, put):
    put(0x2300AAC8, u8(r.choice([0, 1, 1, 1, 1]))); put(0x2300AAC7, u8(r.choice([0, 0, 0, 1]))); put(0x2300AAC6, r.randbytes(1)); put(0x230084CC, u32(r.choice([0, 1, 1, 1]))); put(0x230084C8, u32(OUTB + 0x200)); put(0x230084C4, u32(OUTB + 0x300)); put(OUTB + 0x200, r.randbytes(32))
    put(0x23003B4C, u32(0x5F9A5000)); put(0x5F938408, u32(0))
def m_burst(r, put): spi_st(r, put); return [r.choice([0x16, 0x96, 2]), r.choice([0, 6, 6, 6, 1, 13])]
def m_tick(r, put):
    spi_st(r, put); put(0x2300BD2D, u8(r.choice([0, 1, 1, 1, 1, 1]))); put(0x2300A8F4, u32(r.choice([0, 0, 0, 0, 1]))); put(0x2300BD2C, u8(r.choice([0, 0, 0, 0, 1]))); put(0x2300BD23, u8(r.choice([0, 0, 0, 1, 2])))
    put(0x2300BD22, u8(r.choice([0xB7, 0xB7, 0xBF, 0xBF, 0, 0xB6]))); put(0x2300A964, u16(r.choice([0, 2, 3, 65535]))); put(0x2300A860, u32(r.choice([0, 0x2301B101]))); put(0x2300A864, u32(0x2301B201)); put(0x2300BD1F, u8(r.choice([0, 1, 255]))); put(0x2300A8F8, r.randbytes(4)); return []


def d_put(r, put):
    for i in range(5): ring(r, put, 0x23005DDC + 0x280 * i, 0x280, 24, 25, 12, None, size=25)
    put(OUTB, r.randbytes(32)); return [r.randrange(5), r.choice([0, OUTB, OUTB, OUTB]), r.choice([0, 1, 16, 23])]
def rq(r, put, lens=range(1, 24)):
    for i in range(2):
        ring(r, put, 0x23006FC4 + 0x280 * i, 0x280, 24, 25, 12, lens)
def d_peek(r, put): dq(r, put); put(OUTB, r.randbytes(40)); return [r.randrange(5), r.choice([0, OUTB, OUTB, OUTB])]
def d_pop(r, put): dq(r, put); return [r.randrange(5)]
def d_take(r, put): rq(r, put); return [r.randrange(5), r.choice([0, OUTB + 1, OUTB + 1, OUTB + 1]), r.choice([0, OUTB, OUTB, OUTB])]
def d_push(r, put): put(OUTB, r.randbytes(40)); put(0x2301C000, r.randbytes(32)); return [r.randrange(8), r.choice([0, OUTB, OUTB, OUTB]), r.choice([0, 1, 8, 15, 16, 17, 30])]
def d_get(r, put):
    rq(r, put); put(0x23006E18, u32(r.choice([0, 1, 1, 1]))); put(0x23006E1C, u8(r.choice([0, 1, 1, 1]))); put(OUTB + 0x80, u32(OUTB)); return [r.choice([0, OUTB + 0x80, OUTB + 0x80])]
def d_disp(r, put):
    rq(r, put, range(1, 20)); put(0x23006E18, u32(r.choice([0] + [1] * 9))); put(0x23006E1C, u8(r.choice([0] + [1] * 9)))
    put(0x23006FC4, u8(0) + u8(0)); t = r.randrange(2); put(0x23006FC4 + 2, bytes([r.randrange(3), t, 4]))
    ln = r.choice([1, 1, 2, 2, 7, 7, 7, 10, 16]); put(0x23006FC4 + 12 + 25 * t, u8(ln))
    put(0x23006FC4 + 13 + 25 * t, u8(r.choice([2, 2, 2, 3, 4, 5, 6, 0, 1, 7]) | r.choice([0, 8]) | r.choice([0, 1, 1, 2, 15]) << 4))
    put(0x23008152, u8(r.choice([0, 1, 1]))); put(0x2300835E, bytes(r.choice([0, 0, 3, 255]) for _ in range(3))); put(0x23008361, r.randbytes(0x60)); put(0x2301C000, r.randbytes(32)); return []
def d_rb(r, put):
    for i in range(5): ring(r, put, 0x23005DDC + 0x280 * i, 0x280, 24, 25, 12, None, size=25)
    put(OUTB, r.randbytes(80)); return [r.choice([2, 2, 3, 4, 5, 6, 7, 0, 1, 8]), r.choice([0] + [OUTB] * 7), r.randint(1, 60)]
def d_sub(r, put): put(0x23006D4C, u32(r.choice([0, 0, 1, 2]))); put(0x2300296C, r.randbytes(4)); put(OUTB, r.randbytes(8)); return [r.choice([0, OUTB, OUTB]), r.randrange(0x20000)]
def d_inc(r, put):
    dq(r, put, range(1, 24)); put(0x23006D4C, u32(r.choice([0, 1, 1, 1, 1]))); put(0x2300296C, r.randbytes(4)); put(0x23008037, r.randbytes(40)); return []
def d_sof(r, put):
    put(0x230083C0, r.randbytes(2) + bytes([r.choice([0, 1, 2, 2, 2, 3]), r.randrange(256), r.choice([0, 1, 1, 1]), r.choice([0, 1, 1, 1])]))
    put(0x23008004, u16(r.choice([0, 0x3F, 0x40, 0x41, 0xFFFF, 300]))); put(0x5F9A3540, u32(r.choice([0x7A, 0x7B, 0x7F, 0x80, 0x3E5, 0x3E6, 0x3EA, 0x3EB, 0]))); return []
def d_ack(r, put): rq(r, put); put(0x2300841B, r.randbytes(1) + u8(r.choice([0, 0, 1]))); put(OUTB, r.randbytes(16)); return [OUTB]

H = 0x23006E18
def link(r, put):
    put(H, u32(r.choice([0, 1, 1, 1, 1, 1])) + bytes([r.choice([0, 1, 1]), r.choice([0, 1, 1]), 0, 1, r.choice([0, 0, 1]), 0])); put(H + 9, r.randbytes(0x40))
    rq(r, put); put(0x23008006, r.randbytes(6)); put(0x2300800A, u8(r.choice([0, 1, 3, 4, 255]))); p = r.choice([125, 250, 1000]); put(0x23008018, u16(2 * p) + u16(p))
    n = r.choice([0, 3, 12, 60]); put(0x23006FA4, u32(r.choice([n, n + 1, n + 2, n + 3, 12])) + u32(n)); put(0x2300840D, r.randbytes(0x18)); put(0x23008418, u8(r.choice([0, 0, 1, 5]))); put(0x23008419, u8(r.choice([0, 1])))
    put(0x2300840E, u8(r.choice([0, 2, 3, 255]))); put(0x2300841F, u8(r.choice([0, 1, 255]))); put(0x230083C6, r.randbytes(5)); put(0x23006DE2, r.randbytes(4)); put(0x23006DE6, u8(r.choice([0, 1, 2])))
    put(0x23002E80, r.randbytes(0x2F)); put(0x23002EAF, bytes(r.randrange(8) for _ in range(4))); put(0x5302C400, r.randbytes(4)); put(0x5302C70C, r.randbytes(4)); put(0x23006DB4, r.randbytes(0x24)); put(0x23008010, u16(r.choice([0, 50, 500]))); put(0x23008012, u16(r.choice([0, 47, 48, 50, 600])))
    return p
def d_irq(r, put):
    p = link(r, put); st = r.choice([1, 1, 1, 3, 4, 6, 6, 6, 6, 6, 6, 6, 8, 2, 5]); put(H + 0x189, u8(st))
    put(0x5302C20C, u32(r.choice([0, 1]))); put(0x5302C218, u32(r.choice([0] + [1] * 6))); k = r.randrange(8); put(0x23008417, u8(k)); put(0x5302CE0C, u32(r.choice([0, 1, 1, 1, 1, 1]))); put(0x5302CE10, u32(r.choice([k] * 6 + [k + 1])))
    put(H + 0x89, bytes([r.choice([3, 10, 10, 20]), r.choice([0xDA] * 7 + [0])]) + r.randbytes(40)); put(0x23008006, u16(r.choice([0, 5, p - 5, p, r.randrange(2 * p)])))
    put(0x53028550, u32(r.choice([0, 0x10, 0x11, 0x15, 0x16, p - 1, p, p + 40, 2 * p - 30, 2 * p - 28, 2 * p - 1, r.randrange(2 * p)]))); put(0x5302854C, u32(r.choice([p, 2 * p])))
    put(0x53028554, u32(r.choice([0, 20, 0x33, 0x34, 0xD2, 0xD3, 0x1CC, 0x1CD, p - 0x51, p - 0x50, p - 1, p, p + 30, 2 * p - 0x51, 2 * p - 0x50, r.randrange(2 * p)]) & 0xFFFF))
    put(0x230083BF, r.choice([bytes([r.randrange(256), r.randrange(256), r.choice([255, r.randrange(256)])]), (lambda a, b, c: bytes([(a + b + c) & 255, a, (a + b) & 255]))(r.randrange(256), r.randint(0x74, 0x84), r.choice([0x40, 0x4A, 0x4B, 0x55, 0x5E, 0x5F, 0x70, 0x7C, 0x7D]))])); put(0x230083C2, u8(r.choice([3, 3, 3, 1]))); put(0x5F9A3540, r.randbytes(4))
    put(0x2300841A, u8(r.choice([0, 1, 255]))); put(0x2300841C, u8(r.choice([0, 1]))); put(0x2300841D, u8(r.choice([8, 0x80]))); put(0x230083CC, u8(r.choice([0, 1, 2]))); put(0x230083CD, r.randbytes(40))
    put(H + 0x149, bytes([r.choice([0, 1, 2, 3, 3, 7, 7, 10, 24]), r.choice([0, 0, 0, 2, r.randrange(256)]), r.choice([2, 2, 2, 3, 0xA8, 0xA9, 0xAA, 0x13])]) + r.randbytes(30)); put(H + 0x109, r.randbytes(40))
    if r.random() < .15: put(H + 0x148, u32(0x02000300 | r.getrandbits(32) & 0x00FF00FF))
    return []
def d_miss(r, put): link(r, put); put(H + 0x189, u8(r.choice([1, 3, 4, 4, 6, 6, 8, 8, 0, 2, 9]))); return []
def d_next(r, put):
    p = link(r, put); put(H + 0x189, u8(r.choice([1, 1, 6, 6, 8, 8, 3]))); put(0x5302854C, u32(r.choice([p, 2 * p]))); put(0x53028554, u32(r.choice([0, 2 * p - 11, 2 * p - 10, 0x3D3, 0x3D4, 0x7BB, 0x7BC, 3000])))
    put(0x230083CB, bytes([r.choice([0, 0, 1]), r.choice([0, 1, 1])])); put(0x5302C218, u32(1)); put(0x2300800E, r.randbytes(2)); return []
def d_slot(r, put):
    d_next(r, put); put(H + 0x189, u8(r.choice([1, 3, 4, 6, 8, 8])))
    for o in (0x144, 0x148, 0x14C): put(0x53028000 + o, u32(r.choice([0, 1])))
    return []


FNS = {"mouse": [Fn("q_put", 0x23003458, 0x70, m_qput, 1), Fn("q_get", 0x230034CC, 0x50, m_qget, 1), Fn("q_get_len", 0x23003520, 0x68, m_qgetl, 1),
                 Fn("q_count", 0x2300358C, 0x30, m_qcount, 1), Fn("spi_end_isr", 0x0E06BA8C, 0x62, m_spi), Fn("paw_decode", 0x0E07CA04, 0x52, m_dec),
                 Fn("radio_state", 0x23002834, 0x12, m_state, 1), Fn("radio_send", 0x230028BC, 0x6A, m_send, 1), Fn("motion_cb", 0x0E0705F8, 0x1D2, m_mcb),
                 Fn("frame_build", 0x23002BC4, 0x11C, m_fb, 1), Fn("slot_timer", 0x23003230, 0xE2, m_slot),
                 Fn("slot_start", 0x23002D10, 0x4E8, m_start),
                 Fn("slot_boundary", 0x23002954, 0x20C, m_bound), Fn("radio_irq", 0x23001E58, 0x4D6, m_irq),
                 Fn("spi_burst", 0x0E06BF3C, 0xA2, m_burst, 1), Fn("paw_tick", 0x0E07CC84, 0x9E, m_tick), Fn("read_isr", 0x0E06C0A8, 0x7A, m_read),
                 Fn("link_hook38", 0x23001C5C, 0xE, m_hook, 1), Fn("link_hook3c", 0x23001C70, 0xE, m_hook, 1), Fn("link_hook40", 0x23001C84, 0x1A, m_hook40, 1),
                 Fn("set_channel", 0x23001CA8, 0x18, m_chan), Fn("radio_stop", 0x23001CC4, 0x70, m_rstop), Fn("radio_off_ch3", 0x23001D3C, 0x12, m_none),
                 Fn("link_set_up", 0x23001D54, 0xC, m_lflags), Fn("link_lost", 0x23001D64, 0x3A, m_lost, 1), Fn("connect_msg", 0x23001DB4, 0x40, m_conn),
                 Fn("search_tick", 0x23001DFC, 0x2A, m_search), Fn("search_reset", 0x23001E38, 0x12, m_search), Fn("long_pick", 0x23002930, 0x20, m_long),
                 Fn("ka_frame", 0x23002D04, 0xC, m_ka, 1), Fn("btn_timer", 0x23000F3C, 0x10C, m_btimer, True, stubs={0x23003738: (["r0", "r1"], None), 0x230016AC: (["r0", "r1", "r2", "r3"], None), 0x230036C0: ([], [0, 5, 30]), 0x23003730: ([], [0, 8]), 0x23000C60: (["r0", "r1"], None)}),
                 Fn("pin_level", 0x0E068664, 0x1A, m_pin, True),
                 Fn("btn_tstart", 0x23000C60, 0x168, m_tstart, False, stubs={0x230036D8: (["r0"], [0, 1, 1], KEEP), 0x23003730: (["r0"], [0, 2]),
                    0x23003718: (["r0", "r1", "r2", "r3"], [0, 7, 0x12345]), 0x230037E0: (["r0", "r1", "r2", "r3"], [0, 1])}),
                 Fn("btn_edge", 0x23000E10, 0x116, m_bedge, True, stubs={0x230036D8: (["r0"], [0, 1], KEEP), 0x23003738: (["r0", "r1"], None), 0x230036B8: ([], [0, 0, 3]),
                    0x23003800: ([], [0, 0, 4]), 0x230016AC: (["r0", "r1", "r2", "r3"], None), 0x23000C60: (["r0", "r1"], None)}),
                 Fn("btn_send", 0x0E06A604, 0xCE, m_bsend, False, stubs={0x0E06E448: ([], [0, 1, 1, 2]), 0x0E084E98: ([], [0, 7, 3]), 0x0E07D772: (["r0"], [0, 1, 0x10, 0xFF], KEEP),
                    0x0E084EA0: (["r0", "m1@1+2"], None), 0x0E06C2F8: (["r0", "m1@1", "r2"], None), 0x0E07B000: (["r0", "m9@1", "r2", "r3"], [0, 0, 0, 1]), 0x0E082A86: (["r0"], None)}),
                 Fn("btn_liftoff", 0x0E068A00, 0x120, m_liftoff, False, stop={0x0E07B3D8: 2}, stubs={0x0E07B3D8: (["r0", "r2", "r3"], [0]),
                    0x0E07D6E2: (["r0"], [0, 1, 1, 2, 3, 3], KEEP), 0x0E06A8A8: (["r0"], None), 0x0E06A86C: ([], None), 0x23000C60: (["r0", "r1"], None),
                    0x0E07D73E: (["r0", "r1"], [0, 1])}),
                 Fn("btn_main", 0x0E069F78, 0x684, m_bmain, False, stop={0x0E07B0B4: 2}, stubs={0x0E07B0B4: (["r0", "r2", "r3"], [0], (), (1, OUTB + 0x300, 12)),
                    0x0E06E448: ([], [0, 1, 1, 2]), 0x0E084E98: ([], [0, 7, 3]), 0x0E07D772: (["r0"], [0, 1, 0x10, 0xFF], KEEP), 0x0E06B964: ([], None),
                    0x0E084EA0: (["r0", "m1@1+2|r0=7", "m1@1|r0=3", "m1@1|r0=6", "m2@1+2|r0=6"], None), 0x0E06C2F8: (["r0", "r2", "m1@1|r0=2", "m2@1|r0=9"], None),
                    0x0E07C580: (["r0", "r2", "r3"], None), 0x0E06EA40: (["r1"], None), 0x0E0711A4: (["r0", "r1"], None), 0x0E06E608: (["r0"], None),
                    0x0E06D3FC: (["r0", "r1"], [0, 0, 1]), 0x0E07D8CA: (["r0"], [0, 1, 1], (), (1, OUTB + 0x500, 0x44)), 0x0E06D430: (["m14@0", "m8@0+18"], None), 0x0E06D520: (["r0", "r1"], None),
                    0x23003730: (["r0", "r1"], None)}),
                 Fn("status_msg", 0x0E06E608, 0x314, m_status, False, stubs={0x0E084E98: ([], [8, 8, 7, 3]), 0x0E06C2F8: (["r0", "r2", "m8@1"], None),
                    0x0E084EA0: (["r0", "m1@1", "m8@1+2"], None)}),
                 Fn("btn_sample2", 0x230014C8, 0x1A6, m_sample2, False, stubs={0x230036D8: (["r0"], [2, 2, 1, 1, 0, 1], KEEP), 0x230037D8: (["r0", "r1"], [0, 1]),
                    0x230036B8: ([], [0, 0, 3]), 0x23003748: ([], [1, 1, 0]), 0x23003344: (["r0"], None), 0x230037A8: ([], None), 0x230036B0: ([], None)}),
                 Fn("macro_step", 0x0E06DB14, 0x6F8, m_macro, False, stubs={0x0E06D5BC: (["r0"], None, (), (1, OUTB + 0x300, 8)), 0x0E06D4AC: (["r0"], None),
                    0x0E07D8BA: (["r0", "r1"], None, ("R0",) + KEEP), 0x0E06E448: ([], [0, 1, 1, 2]), 0x0E084E98: ([], [0, 7, 3]),
                    0x0E084EA0: (["r0", "m1@1+2|r0=7", "m1@1|r0=3"], None), 0x0E06B964: ([], None), 0x0E06C2F8: (["r0", "r2", "m1@1|r0=2"], None), 0x0E06EA40: (["r1"], None)}),
                 Fn("led_cmd", 0x0E06F810, 0x1FA, m_ledcmd, False, stubs={0x0E06B038: (["r0"], None), 0x0E0711A4: (["r0", "r1"], None)}),
                 Fn("key_cmd", 0x0E06F690, 0x174, m_keycmd, False, stubs={0x0E0711A4: (["r0", "r1"], None)}),
                 Fn("macro_store_cmd", 0x0E06FA38, 0x14C, m_mscmd, False, stubs={0x0E06D3C8: (["r0"], [0, 1, 1]), 0x0E06D5F8: (["r0"], [0, 1]),
                    0x0E06D7BC: (["r0", "r1"], [0, 1, 1]), 0x0E06E448: ([], [0, 1, 1]), 0x0E06B964: ([], None), 0x0E06D8C4: (["r0", "r1", "r2", "r3"], [0, 1]),
                    0x0E06D6AC: (["r0", "r1", "r2"], None), 0x0E06DAD8: ([], None, (), (0, OUTB + 0x200, 4)), 0x0E07D8D4: (["r0"], [0, 5, 0x12345678]),
                    0x0E06D9D8: (["r0", "r1", "r2", "m1@3"], [0, 1], (), (3, OUTB + 0x210, 1)), 0x0E06DAA4: ([], [0, 0x1234, 7]),
                    0x0E06DA38: (["r0", "r1", "r2"], [0, 3, 0x7F]), 0x0E06D718: (["r0", "r1", "r2"], None, (), (2, OUTB + 0x220, 1))}),
                 Fn("key_action_work", 0x0E069DE4, 0x170, m_kaw, False, stubs={0x0E06E448: ([], [0, 1, 1]), 0x0E0724DC: (["r0"], [0, 1, 2]), 0x0E06D568: (["r0"], None),
                    0x0E0711A4: (["r0", "r1"], None), 0x0E06E608: (["r0"], None), 0x0E06E410: (["r0"], None)}),
                 Fn("prof_apply_work", 0x0E06EA9C, 0x114, m_papply, False, stubs={0x0E06D568: (["r0"], None), 0x0E07D8F0: ([], None), 0x0E06E428: (["r0"], [0, 1, 3, 6]),
                    0x0E06E410: (["r0"], None), 0x0E06E608: (["r0"], None), 0x2301B400: (["r0"], None)}),
                 Fn("usb_status_cb", 0x0E070D90, 0x112, m_usbcb, False, stubs={0x0E07EBAA: (["r0"], [0, 0xFFFFFF8C, 0xFFFFFF8C, 5]), 0x0E07EC06: (["r0"], [0, 0, 3]),
                    0x0E06BA20: ([], None), 0x0E06B9E4: ([], None), 0x0E06E454: (["r0"], None), 0x0E06E518: (["r0", "r1"], None), 0x0E06E4C0: (["r0"], None)}),
                 Fn("radio_init", 0x0E071EA4, 0x1C6, m_rinit, False, stubs={0x0E0737EC: (["r0"], None), 0x0E073814: (["r0", "r1", "r2"], None), 0x0E0737D0: (["r0"], None),
                    0x0E071DD0: ([], None)}),
                 Fn("sensor_init", 0x0E070808, 0x118, m_sinit, True, stubs={0x0E0705E4: (["r0"], None), 0x0E0707F4: (["r0"], None), 0x0E07D92E: (["r0"], None),
                    0x0E07CBF8: (["m12@0+4"], [0, 1, 1, 2]), 0x0E07C934: (["r0", "r1"], None), 0x0E07C904: (["r0"], None), 0x0E07C8D4: (["r0"], None),
                    0x0E07C874: (["r0"], None), 0x0E07C844: (["r0"], None), 0x0E07C8A4: (["r0"], None), 0x0E07C814: (["r0"], None)}),
                 Fn("spi_init", 0x0E06BB0C, 0x132, m_spiinit, True, stubs={0x0E06BA58: (["r0", "r1", "r2", "r3"], None), 0x0E07D83A: (["r0"], None), 0x0E07D852: (["r0"], None),
                    0x0E07D86A: (["r0", "r1"], None), 0x0E073814: (["r0", "r1", "r2"], None), 0x0E07D89A: (["r0", "r1"], None, ("R1",)), 0x0E0737D0: (["r0"], None)}),
                 Fn("btn_sense", 0x23001208, 0x106, m_bsense, False, stubs={0x230036D8: (["r0"], [0, 1, 1], KEEP), 0x23003738: (["r0", "r1"], None), 0x230036B8: ([], [0, 0, 1]),
                    0x23003748: ([], [0, 1, 1, 2]), 0x23003344: (["r0"], None), 0x23000E10: (["r0", "r1"], None)}),
                 Fn("gpio_dispatch", 0x23001348, 0x100, m_gdisp, False, stubs={0x230036D8: (["r0"], [0, 1, 1, 3, 3], KEEP), 0x23001058: (["r0", "r1"], None),
                    0x23001130: (["r0", "r1"], None), 0x23001208: (["r0"], None)}),
                 Fn("rate_apply", 0x0E06E920, 0x106, m_rate, False, stubs={0x0E07D74C: (["r0"], None), 0x0E06E608: (["r0"], None), 0x0E07254C: (["r0"], None),
                    0x0E06C240: (["r0"], None), 0x2301B400: (["r0"], None), 0x2301B500: ([], [2, 4, 5])}),
                 Fn("batt_thread", 0x0E06834C, 0x21A, m_batt, False, stop={0x0E07BEE0: 3}, stubs={0x0E0681A0: ([], [0, 0, 0, 0, 1]), 0x0E0831B4: (["r0"], None),
                    0x0E07C580: (["r0", "r2", "r3", "m8@sp"], None), 0x0E068144: ([], [0, 0, 1, 1, 5], ("R1", "R2", "R12")), 0x0E06818C: ([], None), 0x0E07B3D8: (["r0", "r2", "r3"], [0]),
                    0x0E0682C0: (["r0", "r1", "r2", "r3"], None, ("R1",), (1, OUTB + 0x101, 1)), 0x0E0681F8: (["r0", "r1", "r2", "r3"], None, (), (1, OUTB + 0x100, 1)),
                    0x0E06E608: (["r0"], None), 0x0E06B9C0: ([], None)}),
                 Fn("btn_init", 0x0E069B04, 0x22C, m_binit, False, stubs={0x0E07D73E: (["r0", "r1"], None, KEEP), 0x0E07D6E2: (["r0"], [0, 1, 2, 2, 3], KEEP),
                    0x0E069798: ([], None), 0x0E07B870: (["r0", "r1", "r2", "r3", "m20@sp", "m8@sp+24"], None), 0x0E082E58: (["r0", "r1"], None), 0x0E07BF3C: (["r0"], None),
                    0x0E078B30: (["r0", "r1"], None), 0x0E06A93C: ([], None)}),
                 Fn("pkt_send", 0x0E06C348, 0x238, m_pkt, True, stubs={0x0E06CF08: (["r0", "m16@1", "r2"], [0, 1, 1, 1]), 0x0E06D06C: (["r0"], [0, 1])}),
                 Fn("rf_test", 0x0E0702C4, 0x31C, m_rftest, False, stop={0x0E07B30C: 4}, stubs={0x0E07B30C: (["r0", "r2", "r3"], [OUTB + 0x300, OUTB + 0x320, OUTB + 0x340]),
                    0x0E071B28: (["r0"], None), 0x0E071ADC: ([], None), 0x0E07194C: (["r0", "m20@0"], None)}),
                 Fn("led_thread", 0x0E06B104, 0x390, m_led, False, stop={0x0E07BEE0: 3}, stubs={0x0E06B654: ([], [0, 1, 1, 1, 1, 1, 1]), 0x0E06B0CC: ([], None),
                    0x0E06AFBC: (["r0", "r1", "r2"], None), 0x0E07D7EA: (["r0"], None), 0x0E06AE68: ([], None), 0x0E06B098: ([], None), 0x0E084E98: ([], [0, 7, 3]),
                    0x0E06B5D8: ([], None), 0x0E06E448: ([], [0, 1, 1, 1, 1, 2])}),
                 Fn("proto_cmd", 0x0E06FC50, 0x5A8, m_proto, False, stubs={0x0E0711A4: (["r0", "r1"], None), 0x0E084CA4: (["r0", "r1", "r2"], None), 0x0E082800: (["r0"], None),
                    0x0E06EDB4: ([], None), 0x0E06FB98: (["r0"], None), 0x0E071144: ([], None), 0x0E06ED4C: (["r0"], None), 0x0E06EC8C: (["r0", "r1", "r2"], [0, 1]),
                    0x0E06E448: ([], [0, 1, 1]), 0x0E06B964: ([], None), 0x0E06ECEC: (["r0", "r1", "r2"], [0, 1]), 0x0E06B85C: ([], None), 0x0E06A86C: ([], None),
                    0x0E069AAC: (["r0", "r1"], None), 0x0E06996C: (["r0", "r1"], None)}),
                 Fn("btn_dispatch", 0x230016AC, 0x12A, m_bdisp, False, stubs={0x23003748: ([], [0, 1, 1, 2]), 0x23002834: ([], [0, 7, 3]), 0x23003700: (["r0"], [0, 1, 0x10, 0xFF], KEEP),
                    0x230028BC: (["r0", "m1@1+2"], None), 0x23003750: (["r0"], [0, 1]), 0x230037C0: (["m8@0", "r1"], None), 0x230036D0: (["r0"], None),
                    0x23003778: (["r0", "m1@1", "r2"], None), 0x230037F0: (["r0", "m9@1", "r2", "r3"], [0, 0, 0, 1]), 0x23003780: (["r0"], None), 0x23003758: (["r0", "r1"], [0])}),
                 Fn("btn_wk_d8c", 0x0E068D8C, 0x3A, m_wk(0x230083AC, 0x2300452C), stubs=WKS), Fn("btn_wk_dd8", 0x0E068DD8, 0x3A, m_wk(0x230083A8, 0x2300452B), stubs=WKS),
                 Fn("btn_wk_fe4", 0x0E068FE4, 0x4C, m_wk(0x23008384), stubs=WKS), Fn("btn_wk_903c", 0x0E06903C, 0x4C, m_wk(0x2300837C), stubs=WKS),
                 Fn("btn_wk_9094", 0x0E069094, 0x4C, m_wk(0x23008378), stubs=WKS),
                 Fn("btn_fall", 0x23001058, 0xD2, m_btn, stubs={0x23000E10: (["r0", "r1"], [0, 1, 2, 3, 4, 5])}),
                 Fn("btn_rise", 0x23001130, 0xD2, m_btn, stubs={0x23000E10: (["r0", "r1"], [0, 1, 2, 3, 4, 5])}), Fn("wheel", 0x0E06A9C4, 0x1C2, m_wheel, stubs={0x230016AC: (["r0", "r1", "r2", "r3"], None)}),
                 Fn("flag_ae83", 0x0E06E448, 0x6, m_ae83, True), Fn("dppi_off04", 0x0E0720A8, 0x22, m_dppi), Fn("paw_kick", 0x0E07CC54, 0x2A, m_kick, stubs={0x0E07C7D8: (["m12@0", "r2", "r3"], [0, 0, 5]), 0x0E07C7CC: ([], None)}),
                 Fn("evt_post", 0x0E06C2F8, 0x46, m_evt, True, stubs={0x0E07C688: (["r0"], [0, 0x2301B800, 0x2301B800]), 0x0E082C3C: (["r0", "r1"], None)}), Fn("boot_mode", 0x0E06B964, 0x4A, m_boot, True, stubs={0x0E084E98: ([], [8, 8, 7, 3]), 0x0E07D826: (["r0"], [0, 0, 0, 1, 0xFFFFFFEA]), 0x0E06B688: (["r0"], [0, 3]), 0x0E06B810: (["r0"], [0, 7])}), Fn("link_mode", 0x0E0724DC, 0x3A, m_lmode, True, stubs={0x0E072360: (["r0"], [0, 1]), 0x0E07DA5E: (["r0", "r1"], [0, 1])}),
                 Fn("bring_put", 0x0E072608, 0x7A, m_bring, True), Fn("q_reset", 0x0E072688, 0x20, m_qreset), Fn("read_disp", 0x0E0709B4, 0x1B4, m_disp, stubs={0x0E084EA0: (["r0", "m1@1+3|r0=8", "m4@1+4|r0=9"], [1, 1, 0]), 0x0E06C2F8: (["r0", "m8@1", "r2"], [0, 1, 1]), 0x0E06B964: ([], None), 0x0E084E98: ([], [8, 8, 0, 3, 7, 7])}), Fn("rate_set", 0x230023D0, 0x10C, m_rate), Fn("send_chunks", 0x2300284C, 0x6E, m_chunks, 1),
                 Fn("link_start", 0x23002508, 0x1A8, m_lstart), Fn("send_now", 0x23003344, 0xDA, m_now, 1),
                 Fn("rring_put", 0x230035C0, 0x64, m_rput, 1), Fn("rring_get", 0x23003628, 0x6E, m_rget, 1), Fn("msg_take", 0x2300239C, 0x30, m_take, 1),
                 Fn("long_done", 0x230018D8, 0x32, m_ldone), Fn("msg_post", 0x2300188C, 0x44, m_post, 1),
                 Fn("long_thread", 0x23001918, 0x194, m_lmsg, stop={0x0E07B3D8: 2}), Fn("link_thread", 0x23002714, 0xEA, m_lthread, stop={0x0E07BEE0: 1})],                                                # (q_flag 0x2300369C stays stock: its unit carries a veneer that 0x230014C8 jumps through)
       "dongle": [Fn("ring_put", 0x23000B74, 0x8C, d_put, 1), Fn("ring_peek", 0x23000C04, 0x44, d_peek, 1), Fn("ring_pop", 0x23000C4C, 0x38, d_pop, 1),
                  Fn("ring_take", 0x0E0B4D50, 0x8C, d_take, 1), Fn("push_msg", 0x230007A0, 0x48, d_push, 1), Fn("frame_get", 0x230016C8, 0x34, d_get, 1),
                  Fn("rx_dispatch", 0x23000CD4, 0x17A, d_disp, 1), Fn("report_build", 0x23000898, 0x100, d_rb, 1), Fn("report_submit", 0x23000C88, 0x42, d_sub, 1),
                  Fn("hid_in_complete", 0x23000838, 0x4E, d_inc, 1), Fn("hid_sof", 0x23001908, 0xAE, d_sof), Fn("ack_payload", 0x230015C4, 0x46, d_ack),
                  Fn("radio_irq", 0x230019D8, 0x814, d_irq), Fn("slot_miss", 0x230010D8, 0x132, d_miss), Fn("slot_next", 0x23002220, 0x15C, d_next),
                  Fn("slot_irq", 0x230023B4, 0x36, d_slot)]}


class Machine:
    stubs_local = {}
    def __init__(self, dev, blob):
        from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE
        from unicorn.arm_const import UC_CPU_ARM_CORTEX_M33
        import unicorn.arm_const as C
        self.C, self.dev = C, dev
        base, buf = ko1_flash.load_hex(os.path.join(ROOT, "official-firmware", f"54H_{dev}_Cpurad_App_v01.09.02.05.hex"))[:2]
        buf = bytes(buf)
        self.uc = uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_M33)
        uc.mem_map(0x0E060000, 0xB0000); uc.mem_write(base, buf); uc.mem_write(CODE, blob)
        if dev == "mouse":                                  # (retained RAM: the boot magic at 0x2FC0FFF4, boot_mode)
            try: uc.mem_map(0x2FC0F000, 0x1000)
            except Exception: pass  # noqa: BLE001  (a harness on top maps it as part of a larger region)
        uc.mem_map(0x23000000, 0x40000); uc.mem_map(0x50000000, 0x10000000)
        fl, self.ram, self.n = IMG[dev]
        uc.mem_write(self.ram, buf[fl - base:fl - base + self.n])
        assert self.unicorn_fix() or dev != "dongle"
        uc.mem_write(RET, b"\x00\xbf\x00\xbf")
        self.snap = uc.mem_read(0x23000000, 0x40000)
        self.uc_hook = uc.hook_add(UC_HOOK_CODE, self._code)
        uc.hook_add(UC_HOOK_MEM_READ | UC_HOOK_MEM_WRITE, self._mem, begin=0x50000000, end=0x5FFFFFFF)
        self.pages = set()

    def reg(self, k): return self.uc.reg_read(getattr(self.C, "UC_ARM_REG_" + k.upper()))

    stop = {}
    radio_model = False                                    # (the per-function checks: the radio's DISABLE sets EVENTS_DISABLED at once; the simulators model it)
    def _mem(self, uc, acc, a, size, v, _):
        from unicorn import UC_MEM_WRITE
        self.pages.add(a & ~0xFFF)
        self.log.append(("w", a, size, v & (1 << 8 * size) - 1) if acc == UC_MEM_WRITE else ("r", a, size))
        if self.radio_model and acc == UC_MEM_WRITE and a == 0x5302C010 and v & 1: uc.mem_write(0x5302C220, b"\1\0\0\0")    # (the radio's DISABLE -> EVENTS_DISABLED: a wait for it ends)

    def _code(self, uc, a, size, _):
        if self.done:
            return
        if a == RET:
            self.done = True; uc.emu_stop(); return
        spec = self.stubs_local.get(a) or EXT[self.dev].get(a)
        if spec and a != self.entry:
            args = []
            for s in spec[0]:
                if s.startswith("m"):                      # m<n>@<reg>[+<offset>][|r0=<v>]: n bytes at reg + offset, compared only when r0 is v
                    n, r, off, cond = re.match(r"m(\d*)@(\d|sp)(?:\+(\d+))?(?:\|r0=(\d+))?$", s).groups()   # (@sp: stack arguments)
                    if cond is not None and self.reg("r0") != int(cond):
                        args.append(None); continue
                    n = int(n) if n else self.reg("r2")
                    args.append((n, bytes(uc.mem_read(self.reg(r if r == "sp" else "r" + r) + int(off or 0), min(n, 64)))))
                else:
                    args.append(self.reg(s))
            self.log.append(("call", a, tuple(args), self.reg("basepri")))
            self.ncall[a] += 1
            if self.ncall[a] >= self.stop.get(a, 1 << 30):  # (a thread: one pass of its loop)
                self.done = True; uc.emu_stop(); return
            if len(spec) > 3 and spec[3]:                  # (fill: (register, source, n): the callee writes n bytes to the address in the register, e.g. a queue get)
                rg, src, nb = spec[3]
                uc.mem_write(self.reg(f"r{rg}"), bytes(uc.mem_read(src, nb)))
            ans = spec[1]
            if ans:
                i = self.cnt[a]; self.cnt[a] += 1
                v = random.Random((self.seed << 8) + i + a).choice(ans)
                uc.reg_write(self.C.UC_ARM_REG_R0, v)
            lr = self.reg("lr")
            for k in ("R1", "R2", "R3", "R12"):            # (a call destroys them, unless the spec's third field says the callee keeps them: a leaf stock relies on)
                if k not in (spec[2] if len(spec) > 2 else ()):
                    uc.reg_write(getattr(self.C, "UC_ARM_REG_" + k), 0xDEAD0000 + len(self.log))
            if not ans and "R0" not in (spec[2] if len(spec) > 2 else ()):   # (a callee that keeps r0 too: stock's atomic_or 0x0E07D8BA)
                uc.reg_write(self.C.UC_ARM_REG_R0, 0xDEADBEEF)
            uc.reg_write(self.C.UC_ARM_REG_PC, lr | 1)
            return
        self.steps += 1
        self.seen.add(a)

    def unicorn_fix(self):
        """Stock's slot_next: Unicorn drops instructions behind its pair of IT blocks, depending on its translation cache (the same run differs with a trace hook on)."""
        uc = self.uc
        if self.dev == "dongle" and bytes(uc.mem_read(0x23002352, 2)) == b"\x3f\xbf" and bytes(uc.mem_read(0x23002360, 2)) == b"\x3c\xbf":
            uc.mem_write(0x23002352, b"\x09\xd2")          # itttt lo -> bhs 0x23002368: the same instructions, now behind a branch
            uc.mem_write(0x23002360, b"\x00\xbf")          # itt lo -> nop
            return True


    def run(self, entry, seed, args, mem):
        uc, C = self.uc, self.C
        uc.mem_write(0x23000000, bytes(self.snap))
        for p in self.pages: uc.mem_write(p, bytes(0x1000))
        for a, d in mem: uc.mem_write(a, d)
        self.pages |= {a & ~0xFFF for a, _ in mem if a >= 0x50000000}
        self.log, self.cnt, self.seed, self.done, self.steps, self.seen, self.entry = [], collections.Counter(), seed, False, 0, set(), entry
        self.ncall = collections.Counter()
        for k in range(13): uc.reg_write(getattr(C, f"UC_ARM_REG_R{k}"), 0x11110000 + k)
        for k, v in enumerate(args): uc.reg_write(getattr(C, f"UC_ARM_REG_R{k}"), v)
        uc.reg_write(C.UC_ARM_REG_SP, SP); uc.reg_write(C.UC_ARM_REG_LR, RET | 1); uc.reg_write(C.UC_ARM_REG_BASEPRI, 0)
        fault = None
        try:
            uc.emu_start(entry | 1, 0, count=60000)
        except Exception as e:  # noqa: BLE001
            fault = f"{e} at {self.reg('pc'):#x}"
        if not self.done and not fault:
            fault = "no return"
        ram = bytearray(uc.mem_read(0x23000000, 0x40000))
        ram[STK_LO - 0x23000000:STK_HI - 0x23000000] = bytes(STK_HI - STK_LO)
        return dict(fault=fault, ram=bytes(ram), log=self.log, regs=tuple(self.reg(f"r{k}") for k in range(4, 12)) + (self.reg("sp"), self.reg("basepri")),
                    r0=self.reg("r0"), steps=self.steps, seen=self.seen)


def build(dev, mut=None, cc="gcc", defines=()):
    d = os.path.join(ROOT, "fw", "motion"); src = os.path.join(d, f"{dev}_motion.c")
    t = tempfile.mkdtemp(prefix="stockdiff_")
    text = open(src).read()
    if mut:
        old, new = mut
        assert text.count(old) >= 1, f"mutation site not found: {old}"
        text = text.replace(old, new, 1)
    p = os.path.join(t, f"{dev}_motion.c"); open(p, "w").write(text)
    objs = (cbuild.compile_gcc if cc == "gcc" else cbuild.compile_c)([p], incs=[d], outdir=t, defines=list(defines))
    sec, place, a = cbuild.sections(objs[0]), {}, CODE
    for n in sorted(sec):
        place[n] = a; a = (a + sec[n] + 15) & ~15
    syms = {"ck_poll": (CODE - 0x20) | 1} if any(x.startswith("MOD_CLICK") for x in defines) else {}     # (a module's C the variant calls elsewhere: not reached here)
    if any(x.startswith("MOD_ANTISLAM") for x in defines):  # (anti-slam's lift / landing handlers: stubs the check also points stock's call sites at)
        syms.update(as_wlft=AS_STUBS[0] | 1, as_wlnd=AS_STUBS[1] | 1)
    out = cbuild.link(objs, place, syms, outdir=t)
    blob = bytearray(a - CODE)
    for n, b in out.items(): blob[place[n] - CODE:place[n] - CODE + len(b)] = b
    return bytes(blob), {n[6:]: place[n] for n in sec if n.startswith(".text.")}, sec


def check(dev, trials=1500, only=None, mut=None, limit=3, verbose=True, cc="gcc", patches=(), defines=()):
    """patches: (address, bytes) written into stock's RAM code (a module's value edit: compared against our C built with `defines`)."""
    blob, at, sec = build(dev, mut, cc, defines)
    m = Machine(dev, blob)
    if dev == "mouse":                                     # (the 4-byte id the protocol's 0x8A reads; here only: harnesses built on Machine map larger regions there)
        try: m.uc.mem_map(0x0FFFE000, 0x1000); m.uc.mem_write(0x0FFFE010, bytes.fromhex("11223344"))
        except Exception: pass  # noqa: BLE001
    for a_, d_ in patches:
        m.uc.mem_write(a_, d_)
    if patches: m.snap = m.uc.mem_read(0x23000000, 0x40000)
    map_nvic(m.uc); m.radio_model = True
    import capstone
    cs = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB | capstone.CS_MODE_MCLASS)
    bad, table = [], []
    for f in FNS[dev]:
        if only and f.name != only: continue
        diffs, seen, sa, sb, worse = 0, set(), 0, 0, 0
        for k in range(trials):
            rng = random.Random(f"{f.name}{k}"); mem = []
            args = f.setup(rng, lambda a, d: mem.append((a, d)))
            m.stop = f.stop; m.stubs_local = f.stubs
            A, B = m.run(f.addr, k, args, mem), m.run(at[f.name], k, args, mem)
            if f.stop: A["regs"] = B["regs"] = None
            seen |= A["seen"]; sa += A["steps"]; sb += B["steps"]; worse = max(worse, B["steps"] - A["steps"])
            why = [w for w in ("fault", "log", "regs", "ram") if A[w] != B[w]] + (["r0"] if f.ret and A["r0"] != B["r0"] else []) + (["stock fault"] if A["fault"] else [])
            if why:
                diffs += 1
                if diffs <= limit:
                    d = {"ram": next((hex(0x23000000 + i) for i in range(0x40000) if A["ram"][i] != B["ram"][i]), ""), "log": next(((x, y) for x, y in zip(A["log"] + [None], B["log"] + [None]) if x != y), ""),
                         "r0": (A["r0"], B["r0"]), "fault": (A["fault"], B["fault"]), "regs": (A["regs"], B["regs"])}
                    bad.append(f"{f.name} trial {k}: {why} " + " ".join(str(d.get(w, "")) for w in why))
        # (literal pools and jump tables inside a function are not code; 0x23002C86 is the skipped-or-not `rsbs` of an IT block, which the hook does not see)
        DATA = [(0x23002FDE, 0x23003060), (0x23001E7C, 0x23001E88), (0x23001A4A, 0x23001A56), (0x23001FBE, 0x23002050), (0x230010EA, 0x230010F2), (0x2300206E, 0x230020BC), (0x23000D06, 0x23000D0C), (0x230008B8, 0x230008BE), (0x23002C86, 0x23002C88), (0x230023EC, 0x230023F4),
                (0x0E069FA2, 0x0E069FEC), (0x0E06A0BA, 0x0E06A0C8), (0x0E06A23A, 0x0E06A270), (0x0E06A560, 0x0E06A568),   # (btn_main: its type table, the DPI tbh, two pools)
                (0x0E06E62E, 0x0E06E674), (0x0E06E8D2, 0x0E06E908),   # (status_msg: its tbh, its pool)
                (0x0E06DB90, 0x0E06DBD6), (0x0E06DDAA, 0x0E06DDD4), (0x0E06E108, 0x0E06E130),   # (macro_step: its tbh, two pools)
                (0x0E06FC74, 0x0E06FCF0), (0x0E06FCFA, 0x0E06FD74), (0x0E06FF1A, 0x0E06FF64), (0x0E0701D0, 0x0E0701F8),   # (proto_cmd: two tables, two pools)
                (0x0E06B3AA, 0x0E06B420),   # (led_thread: its pool)
                (0x0E068668, 0x0E06866E),   # (pin_level: a port past 9 faults (udf), stock's own trap: not a path to compare)
                (0x0E0703F4, 0x0E0703FA), (0x0E070578, 0x0E0705A4),   # (rf_test: its tbb, its pool)
                (0x0E06C35E, 0x0E06C370),   # (pkt_send: its tbh)
                (0x0E06F824, 0x0E06F82A),   # (led_cmd: its tbh)
                (0x0E06FA4E, 0x0E06FA54), (0x0E06FA5C, 0x0E06FA64),   # (macro_store_cmd: its two tbb)
                (0x0E070DA0, 0x0E070DA6), (0x0E070E46, 0x0E070E4A),   # (usb_status_cb: its two tbb)
                (0x0E06BB50, 0x0E06BB60), (0x0E06BBEC, 0x0E06BBEE), (0x0E06BC3A, 0x0E06BC3E),
                (0x23001218, 0x23001220), (0x23001236, 0x23001240)]   # (btn_sense: a port past 9 traps (udf), stock's own: not a path to compare; its tbb)   # (spi_init: dead in stock: its buffers are a constant the 0x8E instances refuse, so their 0x28 too)
        body = [i.address for i in cs.disasm(bytes(m.uc.mem_read(f.addr, f.size)), f.addr) if not any(lo <= i.address < hi for lo, hi in DATA)]
        # instructions reached (literal pools and jump tables at the end are outside size)
        cov = sum(x in seen for x in body) / len(body)
        miss = [hex(x) for x in body if x not in seen]
        table.append((f.name, f.addr, diffs, cov, sa / trials, sb / trials, worse, sec[".text." + f.name], f.size, miss))
        if verbose:
            print(f"{f.name:16} {f.addr:#010x} diffs {diffs}/{trials}  stock code reached {100 * cov:5.1f} %  instr/run {sa / trials:6.1f} -> {sb / trials:6.1f}  worst +{worse}  bytes {f.size} -> {sec['.text.' + f.name]}" + (f"  missed {miss[:6]}" if miss else ""))
    return bad, table


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("dev", choices=FNS); ap.add_argument("--trials", type=int, default=1500); ap.add_argument("--only"); ap.add_argument("--mut"); ap.add_argument("--cc", choices=("gcc", "clang"), default="gcc")
    a = ap.parse_args()
    bad, _ = check(a.dev, a.trials, a.only, tuple(a.mut.split("=>")) if a.mut else None, cc=a.cc)
    print("\n".join(bad)); sys.exit(bool(bad))
