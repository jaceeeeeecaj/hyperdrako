#!/usr/bin/env python3
"""hotpath_ledger.py -- what each firmware image really executes on the hot path, instruction by instruction, in Unicorn. The rule (user, 2026-11-01): the hot path must not grow.

    hotpath_ledger.py mouse  IMAGE.hex [BASE.hex] [--flags N] [--json]     # one image, or the difference from BASE
    hotpath_ledger.py dongle IMAGE.hex [BASE.hex] [--json]

Real code, with the RAM block at its run address, so MRAM and RAM are told apart as on the chip. Each row is one context of the path, run on the state the row before left: a motion sample through the real send, the
frame build at the slot end, the ACK. Counts are executed instructions, split by where they fetch from, plus peripheral accesses and data reads from MRAM. Calls listed in STUBS (kernel) are not entered and count nothing, in both
images alike. It counts instructions, not time: no cache, wait states or preemption. A static tool says nothing of how often a path runs.
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, ROOT, os.path.join(ROOT, "out")]
import sof_servo_model as sm  # noqa: E402

BLOCK = {"mouse": (0x0E086AB4, 0x23000C58, 0x2BCC), "dongle": (sm.FLASH_BLOCK, sm.RAM_BLOCK, sm.BLOCK_LEN)}
RSTATE = 0x2300B20E
TIMER020, TIMER_REPORT = 0x53028000, 0x5F9A2000
MOTION_CB, READ_ISR, SPI_END, SLOT_END, RADIO_ACK = 0x0E0705F8, 0x0E06C0A8, 0x0E06BA8C, 0x23003230, 0x23001E58
RET = 0x23038000
# kernel and logging: k_sem_give, event helpers, the two state queries the callback makes, the driver tail calls. Same in every image.
STUBS = {0x0E07B370: 0, 0x0E06E448: 1, 0x0E084E98: 8, 0x0E07D932: 0, 0x0E07D938: 0, 0x0E06B964: 0, 0x0E068B64: 0, 0x0E068B9C: 0}
STUB_NAMES = "k_sem_give, the transport and state queries, the event flags, the two driver tails"
SEND, QUEUE_GET = 0x0E084EA0, 0x0E089328 + 0x14F7A1A4  # the radio queue is not set up in the emulator: what send is given comes back from queue get, so the row builds a real motion frame. Neither is counted
DATA_FLASH, DATA_RAM = 0x0E08967C, 0x23003858          # .data of the mouse image
OPS_TABLE, PAW_DRV = 0x0E086454, 0x23009D24            # the sensor driver's ops table and the object that points at it


class Run:
    def __init__(self, path, dev):
        from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE
        base, buf = sm.load_hex(path)
        self.base, self.buf, self.dev = base, buf, dev
        self.uc = uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        uc.mem_map(base & ~0xFFF, (len(buf) + 0x2FFF) & ~0xFFF)
        uc.mem_write(base, buf)
        uc.mem_map(0x23000000, 0x40000)
        uc.mem_map(0x50000000, 0x10000000)
        fl, ram, n = BLOCK[dev]
        uc.mem_write(ram, buf[fl - base:fl - base + n])
        if dev == "mouse":
            uc.mem_write(DATA_RAM, buf[DATA_FLASH - base:])
        self.queued, self.sends = None, []
        self.reset()
        uc.hook_add(UC_HOOK_CODE, self._code)
        uc.hook_add(UC_HOOK_MEM_READ, self._read)
        uc.hook_add(UC_HOOK_MEM_WRITE, self._write)

    def reset(self):
        self.c = {"ram": 0, "mram": 0, "periph": 0, "mram_data": 0}

    def _code(self, uc, a, size, _):
        from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_PC, UC_ARM_REG_LR
        if a == SEND and self.dev == "mouse":
            import unicorn.arm_const as C
            r0, r1 = uc.reg_read(UC_ARM_REG_R0), uc.reg_read(C.UC_ARM_REG_R1)
            if r0 == 9:
                self.queued = bytes(uc.mem_read(r1 + 4, 4))
                self.sends.append(self.queued)
            uc.reg_write(UC_ARM_REG_R0, 1)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
            return
        if a == QUEUE_GET and self.dev == "mouse":
            import unicorn.arm_const as C
            r0, r1 = uc.reg_read(UC_ARM_REG_R0), uc.reg_read(C.UC_ARM_REG_R1)
            hit = r0 == 2 and self.queued is not None
            if hit:
                uc.mem_write(r1, self.queued)
                self.queued = None
            uc.reg_write(UC_ARM_REG_R0, 1 if hit else 0)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
            return
        if a in STUBS and a < 0x20000000:
            uc.reg_write(UC_ARM_REG_R0, self.stub_ret.get(a, STUBS[a]))
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
            return
        self.c["ram" if a >= 0x20000000 else "mram"] += 1

    def _read(self, uc, acc, a, size, v, _):
        if a >= 0x50000000:
            self.c["periph"] += 1
        elif a < 0x20000000:
            self.c["mram_data"] += 1

    def _write(self, uc, acc, a, size, v, _):
        if a >= 0x50000000:
            self.c["periph"] += 1

    def call(self, fn, regs=None, ret=None, limit=30000):
        from unicorn import UcError
        import unicorn.arm_const as C
        self.stub_ret = ret or {}
        self.reset()
        for r, v in (regs or {}).items():
            self.uc.reg_write(getattr(C, "UC_ARM_REG_" + r.upper()), v)
        self.uc.reg_write(C.UC_ARM_REG_SP, 0x23030000)
        self.uc.reg_write(C.UC_ARM_REG_LR, RET | 1)
        err = None
        try:
            self.uc.emu_start(fn | 1, RET, count=limit)
        except UcError as e:
            err = f"{e} at {self.uc.reg_read(C.UC_ARM_REG_PC):#x}"
        c = dict(self.c)
        c["total"] = c["ram"] + c["mram"]
        c["fault"] = err
        c["hit_limit"] = c["total"] >= limit
        return c

    def w(self, a, data):
        self.uc.mem_write(a, bytes(data))

    def r(self, a, n=1):
        return int.from_bytes(self.uc.mem_read(a, n), "little")


def mouse_rows(path, flags=None):
    """One motion report through every context, each on the state the last one left. flags: the click build's saved flag byte, 0 for a build that has none."""
    import struct
    import stats_patch as sp
    rows = {}
    e = Run(path, "mouse")
    if flags:
        e.w(sp.STATS + sp.HD_FLAGS, [flags])
    e.w(RSTATE + 1, [1]), e.w(RSTATE + 2, [1]), e.w(RSTATE + 0x186, [8])
    e.w(0x5F9A2000 + 0x140, [1, 0, 0, 0])                # the read timer's compare event
    e.w(PAW_DRV + 4, OPS_TABLE.to_bytes(4, "little"))
    e.w(0x2300A868, (MOTION_CB | 1).to_bytes(4, "little"))
    rows["read timer interrupt"] = e.call(READ_ISR)
    sample = 0x23020000
    e.w(sample, bytes([0x80, 0, 5, 0, 0xFD, 0xFF]))
    e.w(e.r(0x23003B4C, 4) + 0x108, [1, 0, 0, 0])        # EVENTS_END
    e.w(0x2300AAC7, [1]), e.w(0x2300AAC6, [6]), e.w(0x2300BD2D, [1])                # read in progress, its length, the driver is up
    e.w(0x230084C4, (0x23021000).to_bytes(4, "little"))
    e.w(0x23021001, bytes([0x80, 0, 5, 0, 0xFD, 0xFF]))
    spi = e.call(SPI_END)
    direct = e.queued is not None                        # patched direct path: the callback ran inside this interrupt
    rows["SPI end interrupt"] = spi
    if not direct:
        cb = e.call(MOTION_CB, {"r0": 0x2300A966})
        rows["sample to queue (thread hop)"] = {k: spi[k] + cb[k] for k in ("ram", "mram", "periph", "mram_data", "total")} | {"fault": spi["fault"] or cb["fault"], "hit_limit": False}
    else:
        rows["sample to queue (thread hop)"] = {**spi, "note": "direct path: no thread hop"}
    e.queued = None
    rows["motion sample: sum and send"] = e.call(MOTION_CB, {"r0": sample})
    e.w(sample, bytes(6))
    rows["idle sample"] = e.call(MOTION_CB, {"r0": sample})
    e.w(TIMER020 + 0x158, [1, 0, 0, 0])
    e.w(TIMER020 + 0x14C, [0, 0, 0, 0])
    isr = struct.unpack_from("<I", e.buf, 0x0E072590 - e.base)[0] & ~1           # the radio timer handler by its literal, so a wrapper in a patched build counts
    e.slot_entry = isr
    rows["slot end: build the frame"] = e.call(isr)
    rows["slot end: build the frame"]["frame"] = bytes(e.uc.mem_read(0x2300B2D4, 8)).hex()
    return rows


def dongle_rows(path):
    rows = {}
    e = Run(path, "dongle")
    d = sm.DongleCode(path)
    g = sm.Dongle(sof=sm.Sof(state=3, cur=60, prev=185))
    from unicorn import UC_HOOK_CODE
    n = [0, 0]

    def hook(uc, a, size, _):
        n[0 if a >= 0x20000000 else 1] += 1
    d.uc.hook_add(UC_HOOK_CODE, hook)
    d.end(g, sm.Frame(timer=110))
    rows["frame received: radio interrupt"] = {"ram": n[0], "mram": n[1], "total": sum(n), "periph": 0, "mram_data": 0, "fault": None, "hit_limit": False}
    return rows


def show(rows, base=None):
    print(f"{'path':34s} {'total':>6s} {'RAM':>6s} {'MRAM':>6s} {'periph':>6s} {'MRAM data':>9s}")
    for k, c in rows.items():
        note = " FAULT " + c["fault"] if c["fault"] else " LIMIT" if c["hit_limit"] else ""
        print(f"{k:34s} {c['total']:6d} {c['ram']:6d} {c['mram']:6d} {c['periph']:6d} {c['mram_data']:9d}{note}" + (f"   frame {c['frame']}" if "frame" in c else ""))
        if base and k in base:
            b = base[k]
            print(f"{'  against base':34s} {c['total'] - b['total']:+6d} {c['ram'] - b['ram']:+6d} {c['mram'] - b['mram']:+6d} {c['periph'] - b['periph']:+6d} {c['mram_data'] - b['mram_data']:+9d}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("device", choices=("mouse", "dongle"))
    ap.add_argument("image")
    ap.add_argument("base", nargs="?")
    ap.add_argument("--flags", type=lambda x: int(x, 0), default=0)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    fn = (lambda p, fl=a.flags: mouse_rows(p, fl)) if a.device == "mouse" else dongle_rows
    rows = fn(a.image)
    base = (mouse_rows(a.base, 0) if a.device == "mouse" else dongle_rows(a.base)) if a.base else None
    if a.json:
        print(json.dumps({"rows": rows, "base": base}, indent=1))
    else:
        show(rows, base)
    return 0


if __name__ == "__main__":
    sys.exit(main())
