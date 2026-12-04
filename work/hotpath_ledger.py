#!/usr/bin/env python3
"""hotpath_ledger.py -- what each firmware image really executes on the hot path, instruction by instruction, in Unicorn. The rule (user, 2026-11-01): the hot path must not grow.

    hotpath_ledger.py mouse  IMAGE.hex [BASE.hex] [--flags N] [--lag N] [--json]     # one image, or the difference from BASE
    hotpath_ledger.py dongle IMAGE.hex [BASE.hex] [--json]

Real code, with the RAM block at its run address, so MRAM and RAM are told apart as on the chip. Each mouse row is one context of the path at 4 kHz with the link up, run on the
state the row before left: the read tick through the burst start, the SPI end, a motion sample through the real send, the frame build at the slot end, 64 idle slot ends, a slot end
that resends, a button press. Counts are executed instructions, split by where they fetch from, plus peripheral accesses and data reads from MRAM. `pre` is what runs in a slot-end row
before the stock slot handler's first instruction: it delays that handler, which has a deadline. Calls listed in STUBS (kernel) are not entered and count nothing, in both images alike.

Every row names addresses it must reach. A row that did not reach them is marked PATH NOT REACHED and its count is not evidence (plan/15: the first frame row built an empty frame,
the read-timer row stopped at the divider and reported a false +0 for the click core).

The report timer is modelled: its count advances 125 us per slot, and a capture task lands in CC after `--lag` reads of it (0 = at the first read; on the chip it is a slow-domain timer,
so a real capture lands later and every poll costs more than an instruction). It counts instructions, not time: no cache, wait states or preemption.
"""
import argparse
import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, ROOT, os.path.join(ROOT, "out")]
import sof_servo_model as sm  # noqa: E402

VEC44_SHIM, VEC40_SHIM = 0x0E0B4AB0, 0x0E0B4AE4      # the dongle's direct-interrupt shims (they call the radio / slot-timer interrupt through a literal)
BLOCK = {"mouse": (0x0E086AB4, 0x23000C58, 0x2BCC), "dongle": (sm.FLASH_BLOCK, sm.RAM_BLOCK, sm.BLOCK_LEN)}
RSTATE = 0x2300B20E
TIMER020, TIMER_REPORT = 0x53028000, 0x5F9A2000
MOTION_CB, READ_ISR, SPI_END, SLOT_END, RADIO_ACK = 0x0E0705F8, 0x0E06C0A8, 0x0E06BA8C, 0x23003230, 0x23001E58
SLOT_HANDLER = 0x23002D10                              # the stock slot-end handler the radio timer ISR runs for CC6
EDGE_FN, CLICK_REPORT = 0x23000E10, 0x230016AC         # button edge handler (RAM), click report function (RAM)
BURST_SITE, BURST, DECODE_OP = 0x0E07CCF2, 0x0E06BF3C, 0x0E07CA04
HDR_RUN, RTX_RUN = 0x0E088B04 - 0x0E086AB4 + 0x23000C58, 0x0E088C0E - 0x0E086AB4 + 0x23000C58   # the frame-header and resend-copy sites, run addresses
SEND_SITE = 0x0E0706B6
Q2_EMPTY = 0x2300B4E9 + 2 * 0x12A + 1                  # the `empty` flag of radio queue 2 (motion), 1 after 0x0E0725C0 initialises it
RET = 0x23038000
# kernel and logging: k_sem_give, event helpers, the two state queries the callback makes, the driver tail calls. Same in every image.
STUBS = {0x0E07B370: 0, 0x0E06E448: 1, 0x0E084E98: 8, 0x0E07D932: 0, 0x0E07D938: 0, 0x0E06B964: 0, 0x0E068B64: 0, 0x0E068B9C: 0, 0x23000C60: 0, 0x0E07B000: 0}
STUB_NAMES = "k_sem_give, the transport and state queries, the event flags, the two driver tails, the button timer start (k_work_reschedule), k_msgq_put (button event thread)"
SEND, QUEUE_GET = 0x0E084EA0, 0x0E089328 + 0x14F7A1A4  # the radio queue is not set up in the emulator: what send is given comes back from queue get, so the row builds a real motion frame. Neither is counted
DATA_FLASH, DATA_RAM = 0x0E08967C, 0x23003858          # .data of the mouse image
STOCK_END = 0x0E08BCD4                                 # the stock image ends here: .data is never longer (code appended behind it is not .data)
OPS_TABLE, PAW_DRV = 0x0E086454, 0x23009D24            # the sensor driver's ops table and the object that points at it
AE8A_DIV, AACB_TPMS = 0x2300AE8A, 0x2300AACB           # report divider, report ticks per ms (4 = 4 kHz)
TICK_GATES = {0x2300BD2D: 1, 0x2300A8F4: 0, 0x2300BD2C: 0, 0x2300BD23: 0, 0x2300BD22: 0xB7}   # driver up, not suspended, no read in flight, healthy: the tick starts a burst
EDGE_SITE, CLICK_HD_FLAGS = 0x0E086C6C, 0xE0           # a click build jumps away at the edge handler; its shipped default flags (sds, direct path, abs)
SET_PERIOD = 0x0E06C240                                # set-period(r0 = us): stock writes CC0 and the ticks-per-ms byte
SLOT_US, PERIOD_US = 125, 250                          # 4 kHz: a slot end every 125 us, a read every 250 us
IDLE_SLOTS = 130                                       # two cycles of a lock that runs its full path once every 65 interrupts
DONGLE_DISPATCH = 0x0E0C49F0
SOF_ISR_SITE, SOF_CB = 0x0E0B80CE, sm.SOF_CB


class Count:
    """Instruction / access counter hooked onto any Unicorn instance. `ram_ranges`: flash ranges that run from their RAM copy on the chip."""

    def __init__(self, uc, ram_ranges=()):
        from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE
        self.ram_ranges, self.on, self.seen = ram_ranges, False, set()
        self.reset()
        uc.hook_add(UC_HOOK_CODE, self._code)
        uc.hook_add(UC_HOOK_MEM_READ, self._read)
        uc.hook_add(UC_HOOK_MEM_WRITE, self._write)

    def reset(self, entry=None):
        self.c = {"ram": 0, "mram": 0, "periph": 0, "mram_data": 0, "pre": 0}
        self.entry, self.entered = entry, entry is None
        self.seen = set()

    def is_ram(self, a):
        return a >= 0x20000000 or any(lo <= a < hi for lo, hi in self.ram_ranges)

    def _code(self, uc, a, size, _):
        if not self.on:
            return
        self.seen.add(a)
        if not self.entered:
            if a == self.entry:
                self.entered = True
            else:
                self.c["pre"] += 1
        self.c["ram" if self.is_ram(a) else "mram"] += 1

    def _read(self, uc, acc, a, size, v, _):
        if self.on:
            if a >= 0x50000000:
                self.c["periph"] += 1
            elif a < 0x20000000:
                self.c["mram_data"] += 1

    def _write(self, uc, acc, a, size, v, _):
        if self.on and a >= 0x50000000:
            self.c["periph"] += 1

    def result(self, must=(), fault=None, limit=None):
        c = dict(self.c)
        c["total"] = c["ram"] + c["mram"]
        c["fault"] = fault
        c["hit_limit"] = bool(limit) and c["total"] >= limit
        c["missing"] = [f"{a:#x}" for a in must if a not in self.seen]
        return c


class Run:
    def __init__(self, path, dev, lag=0):
        from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE
        base, buf = sm.load_hex(path)
        self.base, self.buf, self.dev, self.lag = base, buf, dev, lag
        self.uc = uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        uc.mem_map(base & ~0xFFF, (len(buf) + 0x2FFF) & ~0xFFF)
        uc.mem_write(base, buf)
        uc.mem_map(0x23000000, 0x40000)
        uc.mem_map(0x50000000, 0x10000000)
        uc.mem_map(0xE000E000, 0x1000)                     # NVIC / SCB: a module that starts its own interrupt from a counted path (pin-poll) writes here; counted as periph
        fl, ram, n = BLOCK[dev]
        uc.mem_write(ram, buf[fl - base:fl - base + n])
        if dev == "mouse":
            uc.mem_write(DATA_RAM, buf[DATA_FLASH - base:STOCK_END - base])
        self.queued, self.sends = None, []
        self.now, self.pending = 0, {}                         # report-timer count (us into the period); capture channel -> reads left before it lands
        uc.hook_add(UC_HOOK_CODE, self._code)
        self.n = Count(uc)
        uc.hook_add(UC_HOOK_MEM_READ, self._read, begin=TIMER_REPORT, end=TIMER_REPORT + 0xFFF)
        uc.hook_add(UC_HOOK_MEM_WRITE, self._write, begin=TIMER_REPORT, end=TIMER_REPORT + 0xFFF)

    def _code(self, uc, a, size, _):
        from unicorn.arm_const import UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_PC, UC_ARM_REG_LR
        if a == SEND and self.dev == "mouse":
            r0, r1 = uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1)
            if r0 == 9:
                self.queued = bytes(uc.mem_read(r1 + 4, 4))
                self.sends.append(self.queued)
            uc.reg_write(UC_ARM_REG_R0, 1)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
            return
        if a == QUEUE_GET and self.dev == "mouse":
            r0, r1 = uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1)
            hit = r0 == 2 and self.queued is not None
            if hit:
                uc.mem_write(r1, self.queued)
                self.queued = None
            uc.reg_write(UC_ARM_REG_R0, 1 if hit else 0)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
            return
        if a in STUBS:
            uc.reg_write(UC_ARM_REG_R0, self.stub_ret.get(a, STUBS[a]))
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    # the report timer: TASKS_CAPTURE[n] at +0x40 + 4n, CC[n] at +0x540 + 4n
    def _write(self, uc, acc, a, size, v, _):
        off = a - TIMER_REPORT
        if off == 0x00C and v:
            self.now = 0                                   # TASKS_CLEAR
        if 0x40 <= off < 0x58 and v:
            self.pending[(off - 0x40) // 4] = self.lag

    def _read(self, uc, acc, a, size, v, _):
        off = a - TIMER_REPORT
        if 0x540 <= off < 0x558:
            ch = (off - 0x540) // 4
            if ch in self.pending:
                if self.pending[ch] == 0:
                    del self.pending[ch]
                    uc.mem_write(a, struct.pack("<I", self.now))
                else:
                    self.pending[ch] -= 1

    def call(self, fn, regs=None, ret=None, limit=30000, must=(), entry=None):
        from unicorn import UcError
        import unicorn.arm_const as C
        self.stub_ret = ret or {}
        self.n.reset(entry)
        for r, v in (regs or {}).items():
            self.uc.reg_write(getattr(C, "UC_ARM_REG_" + r.upper()), v)
        self.uc.reg_write(C.UC_ARM_REG_SP, 0x23030000)
        self.uc.reg_write(C.UC_ARM_REG_LR, RET | 1)
        err = None
        self.n.on = True
        try:
            self.uc.emu_start(fn | 1, RET, count=limit)
        except UcError as e:
            err = f"{e} at {self.uc.reg_read(C.UC_ARM_REG_PC):#x}"
        self.n.on = False
        return self.n.result(must, err, limit)

    def w(self, a, data):
        self.uc.mem_write(a, bytes(data))

    def w32(self, a, v):
        self.uc.mem_write(a, struct.pack("<I", v & 0xFFFFFFFF))

    def r(self, a, n=1):
        return int.from_bytes(self.uc.mem_read(a, n), "little")


def is_click(path):
    base, buf = sm.load_hex(path)
    return buf[EDGE_SITE - base:EDGE_SITE - base + 4] == bytes.fromhex("dff800f0")


def _slot_regs(e, pre_state, motion):
    e.w(RSTATE + 0x186, [pre_state])
    e.w32(TIMER020 + 0x158, 1)                         # EVENTS_COMPARE[6]: a slot end is pending
    e.w32(TIMER020 + 0x14C, 0)
    e.w(0x2300B73D + 1, [0 if motion else 1])          # radio TX queue 2 (motion): empty flag


def mouse_rows(path, flags=None, lag=0, pre=()):
    """One motion report through every context at 4 kHz with the link up, each on the state the last one left. flags: the click build's saved flag byte
    (None = the build's shipped default; 0 for a build that has none). pre: [(address, bytes)] written first (a module's state after its one-time
    set-up, to measure its steady cost)."""
    STATS, HD_FLAGS = 0x2300B7A8, 0x7F                 # (the patched click build's settings block, out/stats_patch.py until plan/41)
    rows = {}
    e = Run(path, "mouse", lag)
    for a_, data in pre:
        e.w(a_, data)
    if flags is None:
        flags = CLICK_HD_FLAGS if is_click(path) else 0
    if flags:
        e.w(STATS + HD_FLAGS, [flags])
    e.w(RSTATE + 1, [1]), e.w(RSTATE + 2, [1]), e.w(RSTATE + 0x186, [8])
    e.w(AE8A_DIV, [1]), e.w(AACB_TPMS, [4])
    e.w(Q2_EMPTY, [1])                                 # radio queue 2 empty, as its init leaves it (stock never reads it here; the abs module's send test does)
    for a, v in TICK_GATES.items():
        e.w(a, [v])
    e.call(SET_PERIOD, {"r0": PERIOD_US})                  # 4 kHz, through the image's own set-period function (not counted)
    e.w32(TIMER_REPORT + 0x140, 1)                     # the read timer's compare event
    e.w(PAW_DRV + 4, OPS_TABLE.to_bytes(4, "little"))
    e.w(0x2300A868, (MOTION_CB | 1).to_bytes(4, "little"))
    rows["read timer interrupt"] = e.call(READ_ISR, must=(BURST_SITE, BURST))
    sample = 0x23020000
    e.w(sample, bytes([0x80, 0, 5, 0, 0xFD, 0xFF]))
    e.w(e.r(0x23003B4C, 4) + 0x108, [1, 0, 0, 0])        # EVENTS_END
    e.w(0x2300AAC7, [1]), e.w(0x2300AAC6, [6]), e.w(0x2300BD2D, [1])                # read in progress, its length, the driver is up
    e.w(0x230084C4, (0x23021000).to_bytes(4, "little"))
    e.w(0x23021001, bytes([0x80, 0, 5, 0, 0xFD, 0xFF]))
    spi = e.call(SPI_END, must=(DECODE_OP,))
    direct = e.queued is not None                        # patched direct path: the callback ran inside this interrupt
    rows["SPI end interrupt"] = spi
    if not direct:
        cb = e.call(MOTION_CB, {"r0": 0x2300A966})
        rows["sample to queue (thread hop)"] = {k: spi[k] + cb[k] for k in ("ram", "mram", "periph", "mram_data", "total")} \
            | {"fault": spi["fault"] or cb["fault"], "hit_limit": False, "missing": spi["missing"] + cb["missing"]}
    else:
        rows["sample to queue (thread hop)"] = {**spi, "note": "direct path: no thread hop"}
    e.queued = None
    rows["motion sample: sum and send"] = e.call(MOTION_CB, {"r0": sample}, must=(SEND_SITE,))
    e.w(sample, bytes(6))
    rows["idle sample"] = e.call(MOTION_CB, {"r0": sample})
    isr = struct.unpack_from("<I", e.buf, 0x0E072590 - e.base)[0] & ~1           # the radio timer handler by its literal, so a wrapper in a patched build counts
    e.now = 40                                          # the read was 40 us ago
    _slot_regs(e, 8, True)
    r = rows["slot end: build the frame"] = e.call(isr, must=(SLOT_HANDLER, HDR_RUN), entry=SLOT_END)
    r["frame"] = bytes(e.uc.mem_read(0x2300B2D4, 8)).hex()
    # a run of idle slot ends: the read timer runs on, CC0 as the build leaves it
    tot = {k: 0 for k in ("ram", "mram", "periph", "mram_data", "pre", "total")}
    mx, missing, fault = None, set(), None
    for i in range(IDLE_SLOTS):
        per = e.r(TIMER_REPORT + 0x544, 4) or e.r(TIMER_REPORT + 0x540, 4) or PERIOD_US     # a build may move the period to CC1
        e.now = (e.now + SLOT_US) % per
        _slot_regs(e, 8, False)
        c = e.call(isr, must=(SLOT_HANDLER,), entry=SLOT_END)
        for k in tot:
            tot[k] += c[k]
        mx = c if mx is None or c["total"] > mx["total"] else mx
        missing |= set(c["missing"])
        fault = fault or c["fault"]
    rows[f"slot end: idle, mean of {IDLE_SLOTS}"] = {k: round(v / IDLE_SLOTS) for k, v in tot.items()} | {"fault": fault, "hit_limit": False, "missing": sorted(missing)}
    rows[f"slot end: idle, worst of {IDLE_SLOTS}"] = mx
    # a slot end after a send that got no ACK: the staged motion frame is copied to the radio buffer again
    e.w(0x2300B2D4, bytes([7, 0, 0x0A if flags & 0x40 else 0x02, 0, 5, 0, 0xFD, 0xFF]))
    e.w(RSTATE + 0xC6, [7])
    e.now = (e.now + SLOT_US) % PERIOD_US
    _slot_regs(e, 6, False)
    rows["slot end: no ACK, resend"] = e.call(isr, must=(SLOT_HANDLER, RTX_RUN), entry=SLOT_END)
    # a press of the left button (btn 2, level 0) at the edge, press defer 0: reported at once
    e.w(0x2300A977 + 12 * 2, [1, 0]), e.w(0x2300A977 + 12 * 2 + 0xA, [0])        # armed, not reported down, no lockout
    rows["button edge: left press"] = e.call(EDGE_FN, {"r0": 2, "r1": 0}, must=(CLICK_REPORT,))
    return rows


def dongle_rows(path):
    rows = {}
    d = sm.DongleCode(path)
    fl, ram, n = BLOCK["dongle"]
    cnt = Count(d.uc, ((fl, fl + n),))
    g = sm.Dongle(sof=sm.Sof(state=3, cur=60, prev=185))
    cnt.on = True
    d.end(g, sm.Frame(timer=110))
    cnt.on = False
    rows["frame received: radio interrupt"] = cnt.result()
    # the same through the vector shims, so a wrapper on a shim's literal (out/rx_linkstat_patch.py) is counted: a frame (vector 44), then a slot end
    # with no frame in it (vector 40, TIMER020 COMPARE[2], slot state 4)
    d2 = sm.DongleCode(path)
    c2 = Count(d2.uc, ((fl, fl + n),))
    d2.end(sm.Dongle(sof=sm.Sof(state=3, cur=60, prev=185)), sm.Frame(timer=110), entry=VEC44_SHIM)      # warm-up, not counted (one-time set-up of a wrapper)
    c2.on = True
    d2.end(sm.Dongle(sof=sm.Sof(state=3, cur=60, prev=185)), sm.Frame(timer=110), entry=VEC44_SHIM)
    c2.on = False
    rows["frame received: via vector 44"] = c2.result()
    d2.w(0x53028148, 1), d2.b(0x23006E18 + 0x189, 4)
    c2.reset(), setattr(c2, "on", True)
    err = None
    try:
        d2.call(VEC40_SHIM, count=20000)
    except Exception as x:  # noqa: BLE001
        err = str(x)
    c2.on = False
    rows["slot end, no frame: via vector 40"] = c2.result((), err)
    s = sm.Sof(state=3, cur=60, prev=185)
    cnt.reset(), setattr(cnt, "on", True)
    d.sof(s, 70, interval=250)
    cnt.on = False
    rows["SOF callback (servo)"] = cnt.result((SOF_CB,))
    # the USB interrupt's SOF branch: two stock instructions, or the bl to the capture function that replaces them
    import unicorn.arm_const as C
    cnt.reset(), d.uc.reg_write(C.UC_ARM_REG_R4, 0x23030000), d.uc.reg_write(C.UC_ARM_REG_SP, 0x2303E000)
    cnt.on = True
    err = None
    try:
        d.uc.emu_start(SOF_ISR_SITE | 1, SOF_ISR_SITE + 4, count=200)
    except Exception as x:  # noqa: BLE001
        err = str(x)
    cnt.on = False
    rows["USB interrupt: SOF branch"] = cnt.result((SOF_ISR_SITE,), err)
    # the receive dispatcher (radio thread), from its RAM copy: a delta frame, then two totals frames (the first one sets the baseline)
    import dongle_emu
    de = dongle_emu.Dongle(path)
    dc = Count(de.uc, ((fl, fl + n),))
    for name, frames in (("dispatcher: delta frame", [bytes([7, 0x02, 0, 5, 0, 0xFD, 0xFF])]),
                         ("dispatcher: totals frame", [bytes([7, 0x0A, 0, 5, 0, 0xFD, 0xFF]), bytes([7, 0x0A, 0, 9, 0, 0xF9, 0xFF])])):
        for i, f in enumerate(frames):
            de.put_frame(f)
            dc.reset(), setattr(dc, "on", i == len(frames) - 1)
            de.dispatch()
            dc.on = False
        rows[name] = dc.result((DONGLE_DISPATCH,))
    return rows


def show(rows, base=None):
    print(f"{'path':34s} {'total':>6s} {'RAM':>6s} {'MRAM':>6s} {'periph':>6s} {'MRAM data':>9s} {'pre':>5s}")
    for k, c in rows.items():
        note = (" FAULT " + c["fault"] if c.get("fault") else "") + (" LIMIT" if c.get("hit_limit") else "") \
            + (" PATH NOT REACHED " + ",".join(c["missing"]) if c.get("missing") else "")
        print(f"{k:34s} {c['total']:6d} {c['ram']:6d} {c['mram']:6d} {c['periph']:6d} {c['mram_data']:9d} {c.get('pre', 0):5d}{note}"
              + (f"   frame {c['frame']}" if "frame" in c else ""))
        if base and k in base:
            b = base[k]
            print(f"{'  against base':34s} {c['total'] - b['total']:+6d} {c['ram'] - b['ram']:+6d} {c['mram'] - b['mram']:+6d} {c['periph'] - b['periph']:+6d}"
                  f" {c['mram_data'] - b['mram_data']:+9d} {c.get('pre', 0) - b.get('pre', 0):+5d}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("device", choices=("mouse", "dongle"))
    ap.add_argument("image")
    ap.add_argument("base", nargs="?")
    ap.add_argument("--flags", type=lambda x: int(x, 0), default=None, help="click build flag byte (default: the build's shipped default)")
    ap.add_argument("--lag", type=int, default=0, help="report-timer reads before a capture lands (default 0)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.device == "mouse":
        rows = mouse_rows(a.image, a.flags, a.lag)
        base = mouse_rows(a.base, None, a.lag) if a.base else None
    else:
        rows = dongle_rows(a.image)
        base = dongle_rows(a.base) if a.base else None
    if a.json:
        print(json.dumps({"rows": rows, "base": base}, indent=1))
    else:
        show(rows, base)
    bad = [k for k, c in rows.items() if c.get("missing") or c.get("fault")]
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
