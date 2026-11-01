#!/usr/bin/env python3
"""sof_servo_model.py -- reference model of the stock host-SOF servo (dongle radio core + mouse), checked against the real code.

    sof_servo_model.py check [--cases N]      # model == real code in Unicorn: hid_sof_cb, the END branch of the radio ISR, the ACK builder, the mouse's apply and restore
    sof_servo_model.py table                  # the decoded map d -> action, and where each d lands after the correction
    sof_servo_model.py loop                   # closed loop, model only: what it holds at each polling rate and drift

Decoded in out/analysis/sof_servo.md. Addresses are run addresses (RAM block: RAM = flash + 0x14F3C2E4 on the dongle, flash 0x0E086AB4 -> RAM 0x23000C58 on the mouse).
Every function here mirrors one code range, named in its docstring. All times are timer ticks; both timers are 1 MHz by the firmware's own check (123..127 ticks per SOF).
"""
import argparse
import os
import random
import struct
import sys
from dataclasses import dataclass, field, replace

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

DONGLE_HEX = os.path.join(ROOT, "official-firmware", "54H_dongle_Cpurad_App_v01.09.02.05.hex")
MOUSE_HEX = os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex")
PATCHED_HEX = os.path.join(ROOT, "patched_RXABSSOF_RAD.hex")

# polling code -> (slot period, slots per report): dongle f23001700 (0x2300801A, 0x2300841E), mouse f230023d0 (0x2300A962)
RATES = {8: (1000, 8), 4: (1000, 4), 2: (1000, 2), 1: (500, 2), 0x20: (250, 2), 0x40: (125, 2), 0x80: (125, 1)}
HZ = {125: 8, 250: 4, 500: 2, 1000: 1, 2000: 0x20, 4000: 0x40, 8000: 0x80}
SOF_START_CODE = 0x80                                 # 0x23001F48: the SOF state machine is started only for this code

T_CAPTURE_MAX = 0x33                                  # 0x23001DE0: a frame end later than this in the slot does not refresh the arrival phase
BAND_TOP, MID_TOP, D_MAX = 0x4A, 0x5E, 0x7C           # 74, 94, 124
GAP_LO, GAP_SPAN = 0x78, 0x0A                         # two SOF captures 120..130 apart
BYTE_TARGET, BYTE_LATE, BYTE_NO_SOF = 0xC8, 0x28, 0x32   # 200 - d, 40, 50
SOF_INVALID = 0xFF
# the fine servo (out/rx_fine_patch.py): a sigma-delta on the proportional error, inside the band branch only. A reference for the patch, not stock behaviour.
FINE_RATE = 0x40                                      # 4 kHz only: the mouse's apply and restore path for that rate is the one run in emulation (mode byte 1)
FINE_BYTE = 1                                         # every correction: one slot, 1 us
FINE_T = 64                                           # integrator threshold: a loop time constant of 64 evaluations, 16 ms at 4 kHz
FINE_E_LO, FINE_E_HI = -8, 7                          # error clamp (ssat #4): one wild sample moves the integrator by at most this
FINE_WINDOW = 12                                      # d above the set point by more than this: not ours, the integrator is cleared and stock's branches decide
FINE_SP_MIN, FINE_SP_MAX = 15, 50                     # d units, from the fresh capture in rf_eval, which lies in the same interrupt as RX. The top keeps RX 65 with 15 us between the two captures (first misses at RX 70); `age` bounds that gap. Below the bottom, noise wraps d to 124 and stock's +40 brings the sawtooth back (simulated at d 10)
FINE_STALE = 0xFF
RX_OFFSET = 10                                        # RX phase = d + this for stock's arrival capture (H, fit of the 8 kHz teeth; the older reading is 34..40: out/analysis/phase_alignment_sim.md)


@dataclass
class Fine:
    """The fine servo's state. sp, shift: the setting (TIMER131 CC5). acc, last, count: its state (TIMER131 CC4). rate: the polling code."""
    sp: int = 0
    shift: int = 0
    rate: int = FINE_RATE
    acc: int = 0
    last: int = 0
    count: int = 0
    tag: int = 0                                      # CC5 1..7: the low bits of the arrival rf_eval last wrote
    age: int = 0                                      # CC5 24..31: capture minus stock's arrival, or FINE_STALE when stock did not refresh it
    blind: int = 0                                    # CC4 16..23: blind +50s skipped
    fresh: bool = True                                # False: the first RXFINE, which trusted stock's arrival; kept to reproduce that hardware run


def fine_active(f):
    return bool(f.sp) and f.sp <= FINE_SP_MAX and not f.shift and f.rate == FINE_RATE


def fine_eval(f, g, now):
    """rf_eval, before stock's evaluation: stock refreshes arrival only for frames with t <= 51, so a late frame would be judged on an old one (measured: age 212). The evaluation gets a fresh capture instead."""
    if not fine_active(f) or not f.fresh:
        return
    f.age = FINE_STALE if (g.arrival & 0x7F) == f.tag else (now - g.arrival) & 0xFF
    g.arrival, f.tag = now & 0xFF, now & 0x7F


def fine_band(f, d, fix=FINE_BYTE):
    """rf_band: one sample in stock's band, d <= 74. Returns the byte to send, or 0 for stock's behaviour. Never acts above the set point: the byte can only delay the grid."""
    if not fine_active(f):
        return 0
    f.last = d
    e = f.sp - d
    if e < -FINE_WINDOW:
        f.acc = 0
        return 0
    acc = max(f.acc + min(FINE_E_HI, max(FINE_E_LO, e)), -FINE_T)
    if acc >= FINE_T:
        f.acc, f.count = acc - FINE_T, (f.count + 1) & 0xFF
        return fix
    f.acc = acc
    return 0


@dataclass
class Sof:
    """The dongle's SOF state (hid_sof_cb, 0x23001908)."""
    enabled: int = 1                                  # 0x230083C5, set by the timer set-up f0e0b4b00
    state: int = 3                                    # 0x230083C2: 0 not started, 1 counting, 2 measuring, 3 running
    counting: int = 0                                 # 0x230083C4
    count: int = 0                                    # 0x23008004
    cur: int = SOF_INVALID                            # 0x230083C1
    prev: int = SOF_INVALID                           # 0x230083C0
    cc3: int = 0                                      # SOFTIMER CC3 (0 = not set by the callback)
    shorts: int = 0                                   # SOFTIMER SHORTS
    clears: int = 0                                   # TASKS_CLEAR writes
    done: int = 0                                     # 0x230083C3


@dataclass
class Dongle:
    """The dongle's servo and link variables touched by the END branch of the radio ISR."""
    sof: Sof = field(default_factory=Sof)
    arrival: int = 0                                  # 0x230083BF
    hits: int = 0                                     # 0x2300841A
    byte: int = 0                                     # 0x2300841B
    flag: int = 0                                     # 0x2300841C: a correction is pending
    seq_down: int = 0                                 # 0x23008414
    seq_up: int = 0                                   # 0x23008415
    linked: int = 1                                   # 0x23008419: latched by a special frame, cleared in the slot-timer ISR
    miss: int = 0                                     # 0x23008418
    retry: int = 0                                    # 0x23006FA8
    retry_max: int = 4                                # 0x23006FA4
    fine: object = None                               # a Fine: the patch's branch. None: stock


def on_sof(s, capture, cc1=None, cc2=None, interval=None):
    """hid_sof_cb, 0x23001908. capture = SOF-sync timer at the software capture; (cc1, cc2) instead of it on the RXABSSOF image, where the USB interrupt took the captures;
    interval = what the measuring state reads from CC0."""
    if not s.enabled:
        return
    if s.state == 3:
        if cc1 is None:
            s.prev, s.cur = s.cur, capture & 0xFF
        else:
            s.prev, s.cur = cc2 & 0xFF, cc1 & 0xFF
    if not s.counting:
        return
    s.count = (s.count + 1) & 0xFFFF
    if s.count <= 0x40:
        return
    if s.state == 1:
        s.clears += 1
        s.state = 2
    elif s.state == 2:
        if 0x7B <= interval <= 0x7F:
            s.cc3 = 250
        elif 0x3E6 <= interval <= 0x3EA:
            s.cc3 = 1000
        else:
            s.state = 1
            return
        s.clears += 1
        s.shorts, s.state, s.counting, s.done = 8, 3, 0, 1


def phase_diff(a, b):
    """The firmware's byte difference on a 250-tick circle: `if a < b: a -= 6; (a - b) & 0xFF`."""
    return ((a - 6 if a < b else a) - b) & 0xFF


def evaluate(d, flag_before_valid=None):
    """Pure decision for one sample, as a name; used by the table."""
    if d > D_MAX:
        return "invalid"
    if d > MID_TOP:
        return "late"
    if d > BAND_TOP:
        return "target"
    return "band"


def servo(g, now=0):
    """0x2300215A..0x230021EA: one evaluation; changes flag, byte, hits, cur. Returns the outcome name. now: the timer at this frame, for the fine servo's capture."""
    s = g.sof
    if g.fine is not None:
        fine_eval(g.fine, g, now & 0xFF)
        if s.cur == SOF_INVALID and g.fine.fresh and fine_active(g.fine):       # no SOF handled: stock would send a blind +50, which threw the hold about 9 times a second on the hardware
            g.fine.blind = (g.fine.blind + 1) & 0xFF
            return "blind-skip"
    if s.cur == SOF_INVALID:
        g.byte, g.flag = BYTE_NO_SOF, 1
        return "no-sof"
    if (phase_diff(s.cur, s.prev) - GAP_LO) & 0xFFFFFFFF > GAP_SPAN:
        s.cur = SOF_INVALID
        return "gap"
    d = phase_diff(g.arrival, s.cur)
    res = evaluate(d)
    if res == "band":
        g.flag, g.hits = 0, 0
        if g.fine is not None:
            b = fine_band(g.fine, d)
            if b:
                g.byte, g.flag = b, 1
    elif res != "invalid":
        g.hits = (g.hits + 1) & 0xFF
        if g.hits > 1:
            g.byte, g.flag, g.hits = (BYTE_LATE if res == "late" else BYTE_TARGET - d), 1, 0
    s.cur = SOF_INVALID
    return res


@dataclass
class Frame:
    """One EVENTS_END in slot state 6, as the ISR sees it."""
    cc4: int = 19                                     # 0x23008006: slot-timer value at the ADDRESS interrupt (the timer is cleared there)
    cc5: int = 25                                     # slot timer at the END interrupt
    crc: int = 1                                      # CRCSTATUS == 1 and RXMATCH == the expected address
    special: int = 0                                  # the 0x02 / length-3 frame: (word & 0xFF00FF00) == 0x02000300
    hdr: int = 0                                      # 0x23006F22: bit 0 up sequence, bit 1 ack of the down sequence
    timer: int = 0                                    # SOF-sync timer at the capture
    period: int = 125                                 # 0x2300801A


def on_end(g, f):
    """State 6 of EVENTS_END, 0x23001D90..0x23001E6C, the part that decides the capture and the evaluation. Returns (captured, evaluated outcome or None, path).
    The bookkeeping at 0x230020CE (retry counter) and the retiming of the slot timer are mirrored only as far as the path name; the check compares the servo variables."""
    if f.special:
        g.linked = 1
    t = (f.cc4 + f.cc5) & 0xFFFF
    p, p2 = f.period, f.period * 2
    captured, go = False, False
    if t < p:
        if t <= T_CAPTURE_MAX:
            if g.sof.state == 3:
                g.arrival, captured = f.timer & 0xFF, True
            go = bool(f.crc)
            path = "on-time"
        elif t < p - 0x50:
            go, path = bool(f.crc), "early-window"
        elif f.special:
            go, path = bool(f.crc), "late-special"
        elif not g.linked:
            go, path = False, "late-unlinked"
        else:
            go, path = bool(f.crc), "late"
    else:
        g.miss = 0
        if t < p2 - 0x50:
            go, path = bool(f.crc), "second-slot"
        elif f.special:
            go, path = bool(f.crc), "second-late-special"
        elif not g.linked:
            go, path = False, "second-late-unlinked"
        else:
            go, path = bool(f.crc), "second-late"
    outcome = None
    if go:
        g.miss = 0
        if g.sof.state == 3 and not f.special:
            acked = not (((g.seq_down + 1) ^ (f.hdr >> 1)) & 1)
            if g.flag and acked:
                g.flag, g.hits, outcome = 0, 0, "acked"
            else:
                outcome = servo(g, f.timer)
        if not ((f.hdr ^ g.seq_up) & 1):
            g.seq_up ^= 1
        if not (((g.seq_down + 1) ^ (f.hdr >> 1)) & 1):
            g.seq_down ^= 1
    return captured, outcome, path


def ack_payload(g):
    """f230015C4: what the ACK carries, from byte 2 of the buffer. A pending correction wins over queued data and the 0xA8 keep-alive."""
    return (0xAA, g.byte) if g.flag else (0xA8,)


def ack_header(g):
    """0x23001EB2: the header byte of the ACK."""
    return g.seq_up | (g.seq_down << 1)


@dataclass
class Mouse:
    cc3: int = 125                                    # TIMER020 CC3 (slot end)
    period: int = 125                                 # 0x2300A962
    seq: int = 0                                      # 0x2300B203
    moved: int = 0                                    # 0x2300B173


def mouse_ack(m, hdr, payload):
    """0x2300217C..0x230021E2: an ACK. True when the correction was taken: CC3 = period + byte for the running slot; the other compares follow CC3."""
    if ((m.seq ^ (hdr >> 1)) & 1) or payload[0] != 0xAA:
        return False
    m.seq ^= 1
    m.cc3 = m.period + payload[1]
    m.moved = 1
    return True


def mouse_cc(m):
    """The compares 0x230021AA..0x230021DA leave: {offset: value}."""
    return {0x54C: m.cc3, 0x548: m.cc3 - 0x11, 0x544: m.cc3 - 0x10, 0x540: 0, 0x550: 0, 0x554: m.cc3 - 0x2F, 0x558: m.cc3 - 0x0A}


def mouse_restore(m):
    """0x23002A32: at the end of a slot in state 4 with mode byte 1, a CC3 that differs from the period goes back to it. The stretch lasts one slot."""
    changed = m.cc3 != m.period
    m.cc3 = m.period
    return changed


def landing(d, byte, period=125):
    """Where a sample lands after the grid moved by `byte` ticks (the ACK stretches one slot): phase within the microframe."""
    return (d + byte) % 125


# ------------------------------------------------------------------------------------------------ closed loop (model only)
@dataclass
class Loop:
    """A tick-resolved closed loop of the servo. The arrival grid of the mouse against the host's SOF: `drift_ppm` > 0 means the mouse is slow (frames come later each slot)."""
    hz: int = 8000
    drift_ppm: float = 0.0
    start_d: float = 50.0
    latency: float = 8.0                              # SOF edge -> capture; usbd thread in stock, the USB ISR in RXABSSOF (U: unmeasured)
    latency_jitter: float = 3.0
    arrival_jitter: float = 1.0
    frame_duty: float = 1.0                           # share of report slots that carry a frame
    isr_capture: bool = False                         # RXABSSOF
    sof_started: bool = True                          # False: the link came up at another rate, the servo never runs
    loss: float = 0.0
    timer_ppm: float = 0.0                            # the dongle's SOF-sync timer against the host's SOF (crystals; U)
    timer_phase: float = 0.0                          # where the SOF lands on that timer at the start (set by the clear at start-up, then it drifts)
    measure_shift: float = 0.0                        # a firmware change, not stock: the arrival is read `shift` us early, so the band moves `shift` us later
    fine_sp: int = 0                                  # a firmware change: the fine servo's set point in d units; 0 = absent
    fine_fresh: bool = True                           # False: without rf_eval's capture
    ontime: float = 1.0                               # share of frames with t <= 51, the only ones that refresh arrival; the rest are second-slot frames (4 kHz: U, the first fine run measured age 212)
    stretch_extra: float = 0.0                        # us a taken correction moves the grid beyond its byte; 4.5 fits the measured 8 kHz teeth (U: not explained, 4 kHz unmeasured)
    seed: int = 1


def run_loop(c, seconds=2.0):
    """Returns per-frame records (t_us, true phase after SOF, outcome, byte or 0)."""
    rng = random.Random(c.seed)
    code = HZ[c.hz]
    slot, per_report = RATES[code]
    g = Dongle(sof=Sof(state=3 if c.sof_started else 0), fine=Fine(sp=c.fine_sp, rate=code, fresh=c.fine_fresh) if c.fine_sp else None)
    m = Mouse(cc3=slot, period=slot)
    sof_us = 125.0
    t = c.start_d + sof_us * 40                       # first frame end, against SOF number 0 at t = 0
    next_sof, n_sof, tim_cc1, tim_cc2 = 0.0, 0, 0, 0
    out = []
    timer = lambda us: int(us * (1 + c.timer_ppm * 1e-6) + c.timer_phase) % 250
    period = slot * per_report
    while t < seconds * 1e6:
        stretch = 0
        carries = rng.random() < c.frame_duty
        lost = rng.random() < c.loss
        ta = t + rng.gauss(0, c.arrival_jitter)
        while True:                                   # the SOF events the usbd thread has handled by this frame
            cap_t = next_sof + max(0.0, rng.gauss(c.latency, c.latency_jitter))
            if cap_t > ta:
                break
            tim_cc2, tim_cc1 = tim_cc1, next_sof + min(c.latency, 1.0)
            on_sof(g.sof, timer(cap_t), *((timer(tim_cc1), timer(tim_cc2)) if c.isr_capture else ()))
            next_sof += sof_us
            n_sof += 1
        if carries and not lost:
            late_frame = c.ontime < 1.0 and rng.random() >= c.ontime
            f = Frame(cc4=19, cc5=25 + slot if late_frame else 25, crc=1, hdr=(m.seq << 1) | (len(out) & 1), timer=timer(ta - c.measure_shift), period=slot)
            _, oc, _ = on_end(g, f)
            byte = ack_payload(g)[1] if g.flag else 0
            if g.flag and mouse_ack(m, ack_header(g), ack_payload(g)):
                stretch = m.cc3 - m.period + c.stretch_extra
                mouse_restore(m)
            else:
                byte = 0
            out.append((ta, ta % sof_us, oc, byte))
        t += period * (1 + c.drift_ppm * 1e-6) + stretch
    return out


def loop_summary(c, seconds=2.0):
    rows = run_loop(c, seconds)
    tail = rows[len(rows) // 4:]
    ph = sorted(r[1] for r in tail)
    moves = [r[3] for r in tail if r[3]]
    res = {"frames": len(tail), "moves": len(moves), "moves_per_s": len(moves) / (seconds * 0.75), "p1": ph[len(ph) // 100], "median": ph[len(ph) // 2], "p99": ph[-len(ph) // 100]}
    by = {}
    for r in tail:
        by[r[2]] = by.get(r[2], 0) + 1
    res["outcomes"] = by
    res["values"] = sorted(set(moves))[:6]
    return res


# ------------------------------------------------------------------------------------------------ the real code in Unicorn
RAM_DELTA = 0x14F3C2E4
FLASH_BLOCK, RAM_BLOCK, BLOCK_LEN = 0x0E0C44BC, 0x230007A0, 0x3B48
SOF_CB, RADIO_ISR, ACK_BUILD = 0x23001908, 0x230019D8, 0x230015C4
SOFT, TIM, RADIO = 0x5F9A3000, 0x53028000, 0x5302C000
V = dict(cur=0x230083C1, prev=0x230083C0, state=0x230083C2, done=0x230083C3, counting=0x230083C4, enabled=0x230083C5, count=0x23008004, arrival=0x230083BF, hits=0x2300841A, byte=0x2300841B,
         flag=0x2300841C, seq_down=0x23008414, seq_up=0x23008415, linked=0x23008419, miss=0x23008418, retry=0x23006FA8, retry_max=0x23006FA4, period=0x2300801A, period2=0x23008018,
         cc4=0x23008006, slot_state=0x23006FA1, rxbuf=0x23006F60, chan=0x23008417)
SENTINEL = 0x2303F000
RET0 = bytes.fromhex("00207047")                      # movs r0, #0; bx lr
RET1 = bytes.fromhex("01207047")                      # movs r0, #1; bx lr
# calls out of the routines that do not matter for the servo: veneers of the kernel-object helpers. queue ops are stubbed, memcpy (0x23002630) runs for real.
DONGLE_STUBS = {0x23002620: RET0, 0x23002628: RET0, 0x23001088: RET0, 0x230015A4: RET0, 0x2300257C: RET1, 0x230025B8: RET0, 0x23000FEC: RET0}


def load_hex(path):
    sys.path.insert(0, HERE)
    import dongle_dis
    img = dongle_dis.Image(path)
    return img.base, bytes(img.buf)


class DongleCode:
    """The dongle image with its RAM block at the run address. Peripherals are plain memory; the harness presets the capture registers."""

    def __init__(self, path=DONGLE_HEX):
        from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS
        base, buf = load_hex(path)
        self.uc = uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        uc.mem_map(base & ~0xFFF, (len(buf) + 0x2FFF) & ~0xFFF)
        uc.mem_write(base, buf)
        uc.mem_map(0x23000000, 0x40000)
        uc.mem_map(0x50000000, 0x10000000)
        uc.mem_write(RAM_BLOCK, buf[FLASH_BLOCK - base:FLASH_BLOCK - base + BLOCK_LEN])
        for a, code in DONGLE_STUBS.items():
            uc.mem_write(a, code)
        uc.mem_write(SENTINEL, b"\x00\xbf\x00\xbf")
        self.zero = bytes(uc.mem_read(0x23003000, 0x8000))

    def b(self, a, v=None):
        if v is None:
            return self.uc.mem_read(a, 1)[0]
        self.uc.mem_write(a, bytes([v & 0xFF]))

    def h(self, a, v=None):
        if v is None:
            return struct.unpack("<H", self.uc.mem_read(a, 2))[0]
        self.uc.mem_write(a, struct.pack("<H", v & 0xFFFF))

    def w(self, a, v=None):
        if v is None:
            return struct.unpack("<I", self.uc.mem_read(a, 4))[0]
        self.uc.mem_write(a, struct.pack("<I", v & 0xFFFFFFFF))

    def call(self, fn, count=4000):
        import unicorn.arm_const as C
        self.uc.reg_write(C.UC_ARM_REG_SP, 0x2303E000)
        self.uc.reg_write(C.UC_ARM_REG_LR, SENTINEL | 1)
        self.uc.emu_start(fn | 1, SENTINEL, count=count)

    def put_sof(self, s):
        for k in ("cur", "prev", "state", "counting", "enabled"):
            self.b(V[k], getattr(s, k))
        self.h(V["count"], s.count)
        self.b(V["done"], s.done)

    def get_sof(self, s):
        for k in ("cur", "prev", "state", "counting", "enabled", "done"):
            setattr(s, k, self.b(V[k]))
        s.count = self.h(V["count"])
        s.cc3, s.shorts = self.w(SOFT + 0x54C), self.w(SOFT + 0x200)
        s.clears += self.w(SOFT + 0x0C)

    def put(self, g):
        self.put_sof(g.sof)
        for k in ("arrival", "hits", "byte", "flag", "seq_down", "seq_up", "linked", "miss"):
            self.b(V[k], getattr(g, k))
        self.w(V["retry"], g.retry)
        self.w(V["retry_max"], g.retry_max)

    def get(self, g):
        self.get_sof(g.sof)
        for k in ("arrival", "hits", "byte", "flag", "seq_down", "seq_up", "linked", "miss"):
            setattr(g, k, self.b(V[k]))

    def sof(self, s, capture, interval=None, cc1=None, cc2=None):
        self.put_sof(s)
        self.w(SOFT + 0x0C, 0)
        self.w(SOFT + 0x54C, s.cc3)
        self.w(SOFT + 0x200, s.shorts)
        self.w(SOFT + 0x540, capture if interval is None else interval)
        if cc1 is not None:
            self.w(SOFT + 0x544, cc1)
            self.w(SOFT + 0x548, cc2)
        self.call(SOF_CB)
        self.get_sof(s)

    def end(self, g, f, link_up=False):
        """One EVENTS_END: the real ISR from its entry."""
        self.put(g)
        self.w(RADIO + 0x20C, 0)
        self.w(RADIO + 0x218, 1)
        self.b(V["slot_state"], 6)
        self.b(V["chan"], 5)
        self.w(RADIO + 0xE0C, 1 if f.crc else 0)
        self.w(RADIO + 0xE10, 5)
        self.h(V["cc4"], f.cc4)
        self.w(TIM + 0x554, f.cc5)
        self.w(SOFT + 0x540, f.timer)
        self.h(V["period"], f.period)
        self.h(V["period2"], f.period * 2)
        word = 0x02000300 if f.special else 0x00000700
        self.w(V["rxbuf"], word)
        self.b(V["rxbuf"] + 2, f.hdr)
        self.b(0x23006E20, 0)                         # rf_cb_table+0x44: no down-link change pending
        self.b(0x23006E1C, 0 if link_up else 1)       # rf_cb_table+0x40: 1 = the link-up block at 0x23001F24 already ran
        self.call(RADIO_ISR, count=20000)
        self.get(g)
        return bytes(self.uc.mem_read(0x23006F61, 4))


class MouseCode:
    """The mouse image's RAM block, to run the apply and restore ranges."""
    FLASH, RAM, LEN = 0x0E086AB4, 0x23000C58, 0x2BCC
    TIM, SEQ, MOVED, PERIOD, HDR, MODE, STATE = 0x53028000, 0x2300B203, 0x2300B173, 0x2300A962, 0x2300B355, 0x2300B399, 0x2300B394

    def __init__(self, path=MOUSE_HEX):
        from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS
        base, buf = load_hex(path)
        self.uc = uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        uc.mem_map(base & ~0xFFF, (len(buf) + 0x2FFF) & ~0xFFF)
        uc.mem_write(base, buf)
        uc.mem_map(0x23000000, 0x40000)
        uc.mem_map(0x50000000, 0x10000000)
        uc.mem_write(self.RAM, buf[self.FLASH - base:self.FLASH - base + self.LEN])

    def r(self, a, n=4):
        return int.from_bytes(self.uc.mem_read(a, n), "little")

    def wr(self, a, v, n=4):
        self.uc.mem_write(a, int(v).to_bytes(n, "little"))

    def run(self, start, until, regs=None):
        import unicorn.arm_const as C
        self.uc.reg_write(C.UC_ARM_REG_SP, 0x2303E000)
        for k, v in (regs or {}).items():
            self.uc.reg_write(getattr(C, "UC_ARM_REG_" + k.upper()), v)
        self.uc.emu_start(start | 1, until, count=200)

    def ack(self, m, hdr, payload):
        for off in range(0x540, 0x560, 4):
            self.wr(self.TIM + off, 0xDEAD)
        self.wr(self.TIM + 0x54C, m.cc3)
        self.wr(self.SEQ, m.seq, 1)
        self.wr(self.MOVED, m.moved, 1)
        self.wr(self.PERIOD, m.period, 2)
        self.wr(self.HDR, hdr, 1)
        self.uc.mem_write(self.HDR + 1, bytes(payload).ljust(2, b"\0"))
        r4 = self.HDR - 0x147
        self.run(0x2300217C, 0x230021E4 if payload[0] == 0xAA or ((m.seq ^ (hdr >> 1)) & 1) else 0x230022C0, {"r4": r4})
        return {off: self.r(self.TIM + off) for off in (0x540, 0x544, 0x548, 0x54C, 0x550, 0x554, 0x558)}, self.r(self.SEQ, 1), self.r(self.MOVED, 1)

    def restore(self, m):
        self.wr(self.TIM + 0x54C, m.cc3)
        self.wr(self.PERIOD, m.period, 2)
        self.wr(self.MODE, 1, 1)
        self.run(0x23002A2A, 0x23002970, {"r2": 0x2300B20E})
        return self.r(self.TIM + 0x54C), self.r(self.TIM + 0x548), self.r(self.TIM + 0x544), self.r(self.TIM + 0x554), self.r(self.TIM + 0x558)


def rand_dongle(rng, cur=None, prev=None, arrival=None):
    s = Sof(state=3, cur=rng.randrange(256) if cur is None else cur, prev=rng.randrange(256) if prev is None else prev)
    return Dongle(sof=s, arrival=rng.randrange(256) if arrival is None else arrival, hits=rng.randrange(3), byte=rng.randrange(256), flag=rng.randrange(2),
                  seq_down=rng.randrange(2), seq_up=rng.randrange(2), linked=rng.randrange(2))


SERVO_FIELDS = ("arrival", "hits", "byte", "flag", "seq_down", "seq_up")


def same(g, h):
    return all(getattr(g, k) == getattr(h, k) for k in SERVO_FIELDS) and (g.sof.cur, g.sof.prev) == (h.sof.cur, h.sof.prev)


def diff(g, h):
    keys = [k for k in SERVO_FIELDS if getattr(g, k) != getattr(h, k)]
    return {k: (getattr(g, k), getattr(h, k)) for k in keys}, (g.sof.cur, h.sof.cur), (g.sof.prev, h.sof.prev)


def check_grid_d(emu, fails):
    """The whole d grid: every arrival against SOF phases, with the gap valid, in every hit/flag/sequence state; the capture is live (t on time), so d comes from the timer preset."""
    n = 0
    for cur in (0, 1, 5, 6, 60, 125, 130, 200, 249):
        prev = (cur - 125) % 250
        for timer in range(250):
            for hits in (0, 1):
                for flag in (0, 1):
                    for seqd in (0, 1):
                        for hdr in (0, 2):
                            g = Dongle(sof=Sof(state=3, cur=cur, prev=prev), hits=hits, flag=flag, seq_down=seqd, byte=0x11)
                            h = replace(g, sof=replace(g.sof))
                            f = Frame(timer=timer, hdr=hdr)
                            on_end(g, f)
                            buf = emu.end(h, f)
                            n += 1
                            if not same(g, h):
                                fails.append(f"d grid cur {cur} timer {timer} hits {hits} flag {flag} seq {seqd} hdr {hdr}: {diff(g, h)}")
                            want = (3, *ack_payload(g)) if g.flag else (1 + 1, 0xA8)
                            got = (buf[0], buf[2], buf[3]) if g.flag else (buf[0], buf[2])
                            if want != got:
                                fails.append(f"ACK payload for d grid {timer}: {buf.hex()} want {want}")
                            if buf[1] != ack_header(g) and not f.special:
                                fails.append(f"ACK header {buf[1]:#x} want {ack_header(g):#x}")
    return n


def check_gates(emu, fails, rng, cases):
    """The gating: frame timing against every rate, CRC, special frames, link latch; and bytes the SOF side can leave (0xFF, odd gaps)."""
    n = 0
    ts = list(range(0, 60)) + list(range(60, 2300, 7))
    for period in (125, 250, 500, 1000):
        for t in ts:
            for crc in (0, 1):
                for special in (0, 1):
                    for linked in (0, 1):
                        g = rand_dongle(rng)
                        g.linked = linked
                        g.sof.cur, g.sof.prev = 40, 165
                        h = replace(g, sof=replace(g.sof))
                        f = Frame(cc4=min(t, 19), cc5=t - min(t, 19), crc=crc, special=special, hdr=rng.randrange(4), timer=rng.randrange(250), period=period)
                        on_end(g, f)
                        emu.end(h, f)
                        n += 1
                        if not same(g, h):
                            fails.append(f"gate period {period} t {t} crc {crc} special {special} linked {linked}: {diff(g, h)}")
    for _ in range(cases):
        g = rand_dongle(rng)
        g.sof.state = rng.choice((0, 1, 2, 3, 3, 3))
        h = replace(g, sof=replace(g.sof))
        period = rng.choice((125, 125, 250, 500, 1000))
        t = rng.randrange(period * 2 + 60)
        f = Frame(cc4=min(t, 19), cc5=t - min(t, 19), crc=rng.random() < 0.9, special=rng.random() < 0.05, hdr=rng.randrange(4), timer=rng.randrange(250), period=period)
        on_end(g, f)
        emu.end(h, f)
        n += 1
        if not same(g, h):
            fails.append(f"random state {f}: {diff(g, h)}")
    return n


def check_sof(emu, fails, rng, cases):
    """hid_sof_cb: every state, the count edge, every interval class; the capture sequence."""
    n = 0
    for _ in range(cases):
        s = Sof(enabled=rng.randrange(2) | (rng.random() < 0.8), state=rng.randrange(5), counting=rng.randrange(2), count=rng.choice((0, 5, 0x3F, 0x40, 0x41, 0x100, 0xFFFF)),
                cur=rng.randrange(256), prev=rng.randrange(256))
        s.enabled = int(s.enabled)
        t = replace(s)
        cap, iv = rng.randrange(250), rng.choice((0x7A, 0x7B, 0x7D, 0x7F, 0x80, 0x3E5, 0x3E6, 0x3E8, 0x3EA, 0x3EB, 10))
        on_sof(s, cap, interval=iv)
        emu.sof(t, cap if t.state == 3 else iv, interval=None if t.state == 3 else iv)
        n += 1
        keys = ("enabled", "state", "counting", "count", "cur", "prev", "done", "cc3", "shorts", "clears")
        if any(getattr(s, k) != getattr(t, k) for k in keys):
            fails.append(f"sof cb state: model {s} code {t}")
    return n


def check_chain(emu, fails, rng, cases, patched=False):
    """Interleavings: SOFs and frames in a random order on the real routines, the model alongside, state carried over. patched: the RXABSSOF image, captures in CC1/CC2."""
    n = 0
    g = Dongle(sof=Sof(state=3))
    h = replace(g, sof=replace(g.sof))
    tim = 0
    last = 0
    for _ in range(cases):
        if rng.random() < 0.6:
            tim = (tim + rng.choice((125, 125, 125, 126, 124, 250, 40))) % 250
            if patched:
                on_sof(g.sof, 0, cc1=tim, cc2=last)
                emu.sof(h.sof, 0, cc1=tim, cc2=last)
                last = tim
            else:
                on_sof(g.sof, tim)
                emu.sof(h.sof, tim)
        else:
            f = Frame(hdr=rng.randrange(4), timer=(tim + rng.randrange(125)) % 250, cc5=rng.choice((25, 25, 25, 40)), crc=rng.random() < 0.95)
            on_end(g, f)
            emu.end(h, f)
        n += 1
        if not same(g, h):
            fails.append(f"chain{' (patched)' if patched else ''}: {diff(g, h)}")
            g, h = Dongle(sof=Sof(state=3)), Dongle(sof=Sof(state=3))
    return n


def check_link_up(emu, fails):
    """0x23001F24: the first frame of a link starts the SOF state machine for polling code 0x80 and for no other code."""
    n = 0
    for code in sorted(RATES):
        g = Dongle(sof=Sof(state=0, cur=0, prev=0))
        emu.b(0x2300841D, code)
        emu.end(g, Frame(), link_up=True)
        n += 1
        want = (1, 1) if code == SOF_START_CODE else (0, 0)
        if (g.sof.state, g.sof.counting) != want:
            fails.append(f"link-up code {code:#x}: SOF state {g.sof.state} counting {g.sof.counting}, want {want}")
    return n


def check_gap_quirk(emu, fails):
    """The invalid marker 0xFF in prev goes through the byte arithmetic: a gap test against it passes for cur in 125..135 and only there."""
    n = 0
    for cur in range(250):
        g = Dongle(sof=Sof(state=3, cur=cur, prev=SOF_INVALID), hits=1)
        h = replace(g, sof=replace(g.sof))
        f = Frame(timer=cur + 100)
        oc = on_end(g, f)[1]
        emu.end(h, f)
        n += 1
        if not same(g, h):
            fails.append(f"gap quirk cur {cur}: {diff(g, h)}")
        if (oc == "gap") == (125 <= cur <= 135):
            fails.append(f"gap quirk cur {cur}: outcome {oc}")
    return n


def check_mouse(fails, rng):
    """The mouse's apply and restore, every byte value."""
    mc = MouseCode()
    n = 0
    for period in (125, 250, 500, 1000):
        for byte in range(256):
            for seq in (0, 1):
                for bit in (0, 1):
                    m = Mouse(cc3=period, period=period, seq=seq)
                    hdr = bit << 1
                    k = replace(m)
                    took = mouse_ack(m, hdr, (0xAA, byte))
                    cc, sq, mv = mc.ack(k, hdr, (0xAA, byte))
                    n += 1
                    if (sq, mv) != (m.seq, m.moved):
                        fails.append(f"mouse ack: seq/moved {(sq, mv)} model {(m.seq, m.moved)}")
                    if took:
                        want = mouse_cc(m)
                        if cc != want:
                            fails.append(f"mouse ack period {period} byte {byte}: {cc} want {want}")
                    elif cc[0x54C] != period:
                        fails.append("mouse ack refused but CC3 changed")
                    if took:
                        cc3, cc2, cc1, cc5, cc6 = mc.restore(replace(m))
                        mouse_restore(m)
                        if (cc3, cc2, cc1) != (period, period - 0x11, period - 0x10) or (cc5, cc6) != (period - 0x2F, period - 0x0A):
                            fails.append(f"mouse restore period {period}: {(cc3, cc2, cc1, cc5, cc6)}")
    return n


def mutate_check():
    """A wrong model must fail: each mutation is applied to the model only, the real code stays."""
    import types
    global BAND_TOP, MID_TOP, BYTE_TARGET, BYTE_LATE, T_CAPTURE_MAX, GAP_SPAN
    saved = BAND_TOP, MID_TOP, BYTE_TARGET, BYTE_LATE, T_CAPTURE_MAX, GAP_SPAN
    emu = DongleCode()
    res = {}
    for name, vals in (("band top 75", (75, MID_TOP, BYTE_TARGET, BYTE_LATE, T_CAPTURE_MAX, GAP_SPAN)), ("mid top 93", (BAND_TOP, 93, BYTE_TARGET, BYTE_LATE, T_CAPTURE_MAX, GAP_SPAN)),
                       ("target 199", (BAND_TOP, MID_TOP, 199, BYTE_LATE, T_CAPTURE_MAX, GAP_SPAN)), ("late 41", (BAND_TOP, MID_TOP, BYTE_TARGET, 41, T_CAPTURE_MAX, GAP_SPAN)),
                       ("capture limit 52", (BAND_TOP, MID_TOP, BYTE_TARGET, BYTE_LATE, 0x34, GAP_SPAN)), ("gap span 9", (BAND_TOP, MID_TOP, BYTE_TARGET, BYTE_LATE, T_CAPTURE_MAX, 9))):
        BAND_TOP, MID_TOP, BYTE_TARGET, BYTE_LATE, T_CAPTURE_MAX, GAP_SPAN = vals
        f = []
        rng = random.Random(5)
        if name.startswith("capture"):
            check_gates(emu, f, rng, 0)
        elif name.startswith("gap"):
            for gap in range(256):
                g = Dongle(sof=Sof(state=3, cur=gap, prev=0), hits=1)
                h = replace(g, sof=replace(g.sof))
                fr = Frame(timer=gap + 100)
                on_end(g, fr)
                emu.end(h, fr)
                if not same(g, h):
                    f.append(gap)
        else:
            check_grid_d(emu, f)
        res[name] = len(f)
        BAND_TOP, MID_TOP, BYTE_TARGET, BYTE_LATE, T_CAPTURE_MAX, GAP_SPAN = saved
    return res


def cmd_check(a):
    rng = random.Random(a.seed)
    fails = []
    emu = DongleCode()
    counts = {"d grid": check_grid_d(emu, fails), "gating": check_gates(emu, fails, rng, a.cases), "sof callback": check_sof(emu, fails, rng, a.cases), "stock chain": check_chain(emu, fails, rng, a.cases),
              "link-up gate": check_link_up(emu, fails), "gap quirk": check_gap_quirk(emu, fails)}
    if os.path.exists(PATCHED_HEX):
        counts["RXABSSOF chain"] = check_chain(DongleCode(PATCHED_HEX), fails, rng, a.cases, patched=True)
    counts["mouse"] = check_mouse(fails, rng)
    for k, v in counts.items():
        print(f"{k:16s} {v:7d} cases")
    muts = mutate_check()
    for k, v in muts.items():
        print(f"mutation {k:18s} {v:6d} differences" + ("" if v else "   <- NOT CAUGHT"))
        if not v:
            fails.append(f"mutation not caught: {k}")
    for f in fails[:20]:
        print("FAIL:", f)
    print("RESULT:", "PASS" if not fails else f"FAIL ({len(fails)})")
    return 0 if not fails else 1


def cmd_table(a):
    print(" d  decision after 2 hits       byte  lands (mod 125)")
    for lo, hi in ((0, 74), (75, 94), (95, 124), (125, 249)):
        for d in sorted({lo, hi}):
            res = evaluate(d)
            b = {"target": BYTE_TARGET - d, "late": BYTE_LATE}.get(res)
            print(f"{d:3d}  {res:24s} {b if b is not None else '-':>5}  {landing(d, b) if b is not None else '-'}")
    return 0


def cmd_loop(a):
    print("hz    drift  start  capture  frames   moves/s   true phase p1/median/p99   values")
    for hz, started in ((8000, True), (4000, False), (4000, True), (2000, True), (1000, True)):
        for drift in (-20, -2, 2, 20):
            for duty, capture in ((1.0, False), (0.5, False), (1.0, True)):
                r = loop_summary(Loop(hz=hz, drift_ppm=drift, sof_started=started, frame_duty=duty, isr_capture=capture), a.seconds)
                print(f"{hz:5d} {drift:+4d}  {'on ' if started else 'off'}  {'isr' if capture else 'thr'} d{duty:.1f} {r['frames']:6d} {r['moves_per_s']:9.2f}   {r['p1']:6.1f} {r['median']:6.1f} {r['p99']:6.1f}   {r['values']} {r['outcomes']}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--cases", type=int, default=4000)
    c.add_argument("--seed", type=int, default=7)
    sub.add_parser("table")
    l = sub.add_parser("loop")
    l.add_argument("--seconds", type=float, default=6.0)
    a = ap.parse_args(argv)
    return {"check": cmd_check, "table": cmd_table, "loop": cmd_loop}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
