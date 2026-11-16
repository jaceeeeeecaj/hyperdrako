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
FINE_RATE = 0x40                                      # 4 kHz: the rate of the first three versions
FINE_RATES = (0x40, 0x80)                             # v4 also holds 8 kHz, where stock's own servo already sends 0xAA every few seconds (M: the sawtooth). The mouse restores the stretch in both slot modes (V, emulated)
FINE_BYTE = 1                                       # every correction: one slot, 1 us
FINE_T = 64                                           # integrator threshold: a loop time constant of 64 evaluations, 16 ms at 4 kHz
FINE_E_LO, FINE_E_HI = -8, 7                          # error clamp (ssat #4): one wild sample moves the integrator by at most this
FINE_WINDOW = 12                                      # d above the set point by more than this: not ours, the integrator is cleared and stock's branches decide
FINE_SP_MIN, FINE_SP_MAX = 15, 50                     # d units, from the fresh capture in rf_eval, which lies in the same interrupt as RX. The top keeps RX 65 with 15 us between the two captures (first misses at RX 70); `age` bounds that gap. Below the bottom, noise wraps d to 124 and stock's +40 brings the sawtooth back (simulated at d 10)
FINE_STALE = 0xFF
FINE_HITS = 16                                        # v5: with the fine servo active and holding, stock's coarse branches (d 75..124) need this many out-of-band samples in a row instead of 2. A band sample resets the count, a rejected pair leaves it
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
    rej: int = 0                                      # CC4 16..23, wraps at 256. v4: evaluations whose interrupt SOF pair failed stock's 120..130 gap check (a late USB interrupt, or one still pending). v3: blind +50s skipped
    fresh: bool = True                                # False: the first RXFINE, which trusted stock's arrival; kept to reproduce that hardware run
    hold: bool = False                                # v5, CC4 bit 7: the last band sample was in the fine servo's window (d <= sp + FINE_WINDOW). Off: stock's 2-hit rule (a slow mouse, or above the set point)
    guard: bool = True                                # v5: FINE_HITS for stock's coarse branches while active, and `last` records every evaluated sample. False: v4
    isr: bool = True                                  # v4: cur and prev come from the USB interrupt's captures (CC1, CC2) at each evaluation, not from the usbd thread. False: v3 (thread, blind +50 skipped), 4 kHz only
    ki: float = 0.0                                   # MODEL ONLY, never built: an integral term on top of the law (out/analysis/xhci_clock_sync.md). 0 = the firmware's law
    integ: float = 0.0


def fine_active(f):
    return bool(f.sp) and f.sp <= FINE_SP_MAX and not f.shift and f.rate in (FINE_RATES if f.isr else (FINE_RATE,))


def fine_eval(f, g, now, cc1=None, cc2=None, usb_pending=False, usb_sof=True):
    """rf_eval, before stock's evaluation: stock refreshes arrival only for frames with t <= 51, so a late frame would be judged on an old one (measured: age 212). The evaluation gets a fresh capture instead.
    v4: cur and prev are reloaded from the USB interrupt's captures, so a frame that beats the usbd thread is judged against the latest SOF instead of finding cur = 0xFF. cc1, cc2: those registers (None: the thread is up to date)."""
    if not fine_active(f) or not f.fresh:
        return
    f.age = FINE_STALE if (g.arrival & 0x7F) == f.tag else (now - g.arrival) & 0xFF
    g.arrival, f.tag = now & 0xFF, now & 0x7F
    if f.isr:
        s = g.sof
        if cc1 is not None:
            s.cur, s.prev = cc1 & 0xFF, cc2 & 0xFF
        if f.guard and usb_pending and usb_sof:       # v6: the newest SOF is not captured yet (IRQ 134 pending or active, and GINTSTS.SOF still set): prev = cur, so the pair fails the gap check and is counted
            s.prev = s.cur
        gap = (s.cur - s.prev) + (250 if s.cur < s.prev else 0)
        if not GAP_LO <= gap <= GAP_LO + GAP_SPAN:
            f.rej = (f.rej + 1) & 0xFF
        elif f.guard:                                 # v5: every sample stock will evaluate is shown, the out-of-band ones too (v4 showed band samples only)
            f.last = phase_diff(g.arrival, s.cur)


def fine_band(f, d, fix=FINE_BYTE):
    """rf_band: one sample in stock's band, d <= 74. Returns the byte to send, or 0 for stock's behaviour. Never acts above the set point: the byte can only delay the grid."""
    if not fine_active(f):
        return 0
    f.last = d
    e = f.sp - d
    if e < -FINE_WINDOW:
        f.acc, f.integ, f.hold = 0, 0.0, False
        return 0
    f.hold = True
    ec = min(FINE_E_HI, max(FINE_E_LO, e))
    if f.ki:                                          # model only: the integral learns the drift as a steady drive, so the mean error goes to zero instead of drift / gain. Clamped at 0 (the byte cannot pull the grid earlier) and at one correction per evaluation
        f.integ = min(max(f.integ + ec, 0.0), FINE_T / f.ki)
        ec = ec + f.ki * f.integ
    acc = max(f.acc + ec, -FINE_T)
    if acc >= FINE_T:
        f.acc, f.count = acc - FINE_T, (f.count + 1) & 0xFF
        return fix
    f.acc = acc
    return 0


# ---- v8: one gated phase estimator owns the decision; stock's servo does not run while it is set (out/analysis/sof_sync_research.md). Integers only, as the firmware will do it.
F8_Q = 256                                            # phase in 1/256 us
F8_PER = 125 * F8_Q                                   # one microframe
F8_ALPHA = 3                                          # locked: phi += e >> 3
F8_GATE = 8 * F8_Q                                    # |innovation| above this: the sample does not touch the estimate
F8_AGREE = 16                                         # samples outside the gate that agree with each other (within F8_GATE of their own running estimate): the grid really moved, adopt it
F8_JUMP_AT = 15                                       # the estimate further than this from the set point, either side: one computed stretch lands on it (a stretch moves the phase either way, mod 125)
F8_T = FINE_T * F8_Q                                  # sigma-delta threshold: one 1 us stretch per 64 us of summed error, as v4..v7
F8_E_LO, F8_E_HI = FINE_E_LO * F8_Q, FINE_E_HI * F8_Q
F8_OFF, F8_ACQ, F8_LOCK, F8_JUMP = 0, 1, 2, 3


def f8_wrap(x):
    """Into [-62.5, 62.5) us, Q8."""
    return (x + F8_PER // 2) % F8_PER - F8_PER // 2


@dataclass
class Fine8:
    """v8 state (dongle RAM 0x23028000.., checked by a magic word). Counters wrap at 16 bits."""
    sp: int = 0
    rate: int = FINE_RATE
    shift: int = 0
    state: int = F8_ACQ                               # ACQ: no estimate yet; LOCK: phi holds; JUMP: a computed stretch in flight
    phi: int = 0                                      # Q8, 0..F8_PER
    shadow: int = 0                                   # Q8: running estimate of the samples outside the gate
    run: int = 0                                      # how many of them agree, in a row
    acc: int = 0                                      # Q8 sigma-delta sum
    jump: int = 0                                     # the byte of the computed stretch in flight
    last_d: int = 0
    last_e: int = 0                                   # last innovation, Q8, clamped to a signed 16-bit
    n_rej: int = 0                                    # samples outside the gate
    n_sof: int = 0                                    # SOF pair unusable (gap, pending SOF) or d over 124: no evidence either way
    n_corr: int = 0
    n_jump: int = 0
    n_move: int = 0                                   # times the estimate was moved to the shadow (the grid moved, or acquisition)
    n_bypass: int = 0                                 # evaluations where stock's servo would have run and did not


def fine8_active(f):
    return bool(f.sp) and f.sp <= FINE_SP_MAX and not f.shift and f.rate in FINE_RATES


def fine8_eval(f, g, now, cc1=None, cc2=None, usb_pending=False, usb_sof=True):
    """The whole evaluation while v8 is set: stock's branches never run. Returns the outcome name."""
    s = g.sof
    f.n_bypass = (f.n_bypass + 1) & 0xFFFF
    g.arrival = now & 0xFF
    if cc1 is not None:
        s.cur, s.prev = cc1 & 0xFF, cc2 & 0xFF
    gap = (s.cur - s.prev) + (250 if s.cur < s.prev else 0)
    d = phase_diff(g.arrival, s.cur)
    if f.state == F8_JUMP:                            # a computed stretch is in flight until the mouse takes it (stock's ack path clears the flag)
        if g.flag:
            return "f8-wait"
        f.phi = (f.phi + f.jump * F8_Q) % F8_PER
        f.state, f.run, f.acc = F8_LOCK, 0, 0
    if not GAP_LO <= gap <= GAP_LO + GAP_SPAN or (usb_pending and usb_sof) or d > D_MAX:
        f.n_sof = (f.n_sof + 1) & 0xFFFF
        return "f8-nosof"
    f.last_d = d
    e = f8_wrap(d * F8_Q - f.phi)
    f.last_e = max(-32768, min(32767, e))
    if f.state == F8_ACQ or abs(e) > F8_GATE:        # outside the estimate (or none yet): only the shadow learns from it
        f.n_rej = (f.n_rej + (f.state == F8_LOCK)) & 0xFFFF
        e2 = f8_wrap(d * F8_Q - f.shadow)
        if f.run and abs(e2) <= F8_GATE:
            f.shadow = (f.shadow + (e2 >> 2)) % F8_PER
            f.run += 1
        else:
            f.shadow, f.run = d * F8_Q, 1
        if f.run < F8_AGREE:
            return "f8-acq" if f.state == F8_ACQ else "f8-rej"
        f.phi, f.run, f.acc, f.state = f.shadow, 0, 0, F8_LOCK
        f.n_move = (f.n_move + 1) & 0xFFFF
        if abs(f8_wrap(f.phi - f.sp * F8_Q)) > F8_JUMP_AT * F8_Q:
            return f8_jump(f, g)
        return "f8-move"
    f.run = 0
    f.phi = (f.phi + (e >> F8_ALPHA)) % F8_PER
    err = f8_wrap(f.sp * F8_Q - f.phi)               # > 0: the phase is early, a stretch is due
    if abs(err) > F8_JUMP_AT * F8_Q:
        return f8_jump(f, g)
    if err < -FINE_WINDOW * F8_Q:
        f.acc = 0
        return "f8-above"
    f.acc = min(max(f.acc + min(F8_E_HI, max(F8_E_LO, err)), -F8_T), 2 * F8_T)       # bounded both ways: a correction can wait for the mouse's ack while the sum keeps growing
    if f.acc >= F8_T and not g.flag:
        f.acc -= F8_T
        g.byte, g.flag = FINE_BYTE, 1
        f.n_corr = (f.n_corr + 1) & 0xFFFF
        return "f8-corr"
    return "f8-hold"


def f8_jump(f, g):
    """One stretch that lands on the set point: (sp - phi) mod 125, rounded, 1..124. Needs the flag free; otherwise again at the next sample."""
    if g.flag:
        return "f8-busy"
    b = ((f.sp * F8_Q - f.phi) % F8_PER + F8_Q // 2) // F8_Q % 125
    if not b:
        return "f8-hold"
    f.jump, f.state = b, F8_JUMP
    g.byte, g.flag = b, 1
    f.n_jump = (f.n_jump + 1) & 0xFFFF
    return "f8-jump"


# ---- v9: the set point from measured stage durations (out/analysis/sof_sync_research.md principle 4). Integer for integer as out/rx_fine_patch.py does it.
F9_Q16 = 1 << 16
F9_UP, F9_DOWN = 1 << 14, 16                          # P(99.9 %) tracker: up 0.25 us when a sample is above, down 1/1024 of that when not -> P(sample > q) = 16 / (16384 + 16), about 0.1 %
F9_MED = 1 << 8                                       # poll-position median tracker: 1/256 us either way (1/16 wandered +-2.5 us at 4000 reports/s on hardware)
F9_DEAD = 2                                           # the set point steps only when the target is at least this far: no chasing of 1 us noise
F9_P0, F9_C0 = 60 << 16, 4 << 16                      # starting values: the measured tail (rxlog, about 60 us) and poll position (about 4 us after the SOF hook)
F9_MARGIN = 8                                         # us between the slowest report (p99.9) and the poll
F9_EVERY = 256                                        # reports between two set point steps of 1 us
F9_CEIL = {0x40: 50, 0x80: 40}                        # hard ceilings per rate (the 8 kHz backlog in the model at d 50)
F9_BINS = (30, 40, 50, 60, 80)                        # processing-time histogram edges, us: 6 bins
F9_EP = 0x81                                          # the mouse's IN endpoint (every HID endpoint descriptor in the image); the driver's endpoint config holds its address at +0x18
F9_ADDR_OFF = 0x18


@dataclass
class Stats9:
    pq: int = F9_P0                                   # Q16 us, processing time p99.9 (radio evaluation -> endpoint armed)
    cq: int = F9_C0                                   # Q16 us, poll position after the SOF capture (median)
    adaptive: int = 0
    measure: int = 0                                  # the hooks run only with adaptive or measure set (otherwise v9 adds nothing to the driver thread or the USB interrupt)
    target: int = 0                                   # the last computed set point
    n_arm: int = 0
    n_coll: int = 0
    n_big: int = 0                                    # processing samples of 125 us or more, left out (a report that waited behind another)
    upd: int = 0
    hist: tuple = (0, 0, 0, 0, 0, 0)


def f9_target(s, rate):
    t = 125 + (s.cq >> 16) - (s.pq >> 16) - F9_MARGIN     # cq is signed (arithmetic shift)
    return max(FINE_SP_MIN, min(F9_CEIL.get(rate, FINE_SP_MIN), t))


def f9_arm(s, addr, t_arm, arrival, sp, rate):
    """The dwc2 thread arms an IN endpoint: one processing sample when it is the mouse's. Returns the set point to write (adaptive, v8 on, a step due) or None."""
    if addr != F9_EP or not (s.adaptive or s.measure):
        return None
    p = ((t_arm & 0xFF) - arrival) % 250              # the low byte, as v8 reads every TIMER131 value: on hardware the upper bits are not the 0..249 count (M, v9 first run: the poll read about 6650)
    if p >= 125:
        s.n_big = (s.n_big + 1) & 0xFFFF
        return None
    s.n_arm = (s.n_arm + 1) & 0xFFFF
    b = sum(p >= e for e in F9_BINS)
    h = list(s.hist)
    h[b] = (h[b] + 1) & 0xFFFF
    s.hist = tuple(h)
    s.pq = min(s.pq + F9_UP, 125 << 16) if (p << 16) > s.pq else max(s.pq - F9_DOWN, 0)
    s.upd += 1
    if s.upd < F9_EVERY:
        return None
    s.upd = 0
    s.target = f9_target(s, rate)
    if not s.adaptive or not sp or rate not in F9_CEIL:
        return None
    return sp + (s.target - sp >= F9_DEAD) - (s.target - sp <= -F9_DEAD)


def f9_collect(s, xfercompl, t_c, cc1):
    """The USB interrupt's IN branch: the host took the mouse's report. The poll position against the latest SOF capture."""
    if not xfercompl or not (s.adaptive or s.measure):
        return
    c = ((t_c & 0xFF) - (cc1 & 0xFF)) % 250 % 125
    if c > 62:                                        # signed around the SOF capture: the host polls about 1 us before the next SOF capture (M, v9 4 kHz: 124 folded), which is -1, not +124
        c -= 125
    s.n_coll = (s.n_coll + 1) & 0xFFFF
    s.cq = s.cq + F9_MED if (c << 16) > s.cq else s.cq - F9_MED if (c << 16) < s.cq else s.cq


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
    fine8: object = None                              # a Fine8: v8, which replaces both the fine servo and stock's decision while set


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


def servo(g, now=0, cc1=None, cc2=None, usb_pending=False, usb_sof=True):
    """0x2300215A..0x230021EA: one evaluation; changes flag, byte, hits, cur. Returns the outcome name. now: the timer at this frame, for the fine servo's capture; cc1, cc2: the USB interrupt's SOF captures (v4)."""
    s = g.sof
    if g.fine8 is not None and fine8_active(g.fine8):
        r = fine8_eval(g.fine8, g, now, cc1, cc2, usb_pending, usb_sof)
        s.cur = SOF_INVALID                           # the firmware leaves through stock's do-nothing exit (0x230021B8), which clears cur
        return r
    if g.fine is not None:
        fine_eval(g.fine, g, now & 0xFF, cc1, cc2, usb_pending, usb_sof)
        if s.cur == SOF_INVALID and g.fine.fresh and not g.fine.isr and fine_active(g.fine):       # v3: no SOF handled, stock would send a blind +50, which threw the hold about 9 times a second on the hardware. v4 reloads cur from the interrupt's capture instead
            g.fine.rej = (g.fine.rej + 1) & 0xFF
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
        guarded = g.fine is not None and g.fine.isr and g.fine.guard and g.fine.hold and fine_active(g.fine)
        if g.hits > (FINE_HITS - 1 if guarded else 1):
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
    cc1: int = None                                   # SOF-sync timer CC1, CC2: the USB interrupt's latest and previous SOF captures (RXABSSOF). None: what the thread last stored in cur, prev
    cc2: int = None
    usb_pending: bool = False                         # the USB interrupt (IRQ 134) is pending or active at this frame
    usb_sof: bool = True                              # dwc2 GINTSTS.SOF set at this frame: with usb_pending, the newest SOF is not in CC1 yet (CC1 holds the one before)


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
                outcome = servo(g, f.timer, f.cc1, f.cc2, f.usb_pending, f.usb_sof)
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
    fine_isr: bool = False                            # True: v4, cur and prev reloaded from the USB interrupt's captures at each evaluation (False keeps the v3 runs of phase_alignment_sim reproducible)
    fine_ki: float = 0.0                              # model only: Fine.ki
    fine_guard: bool = True                           # v5 (with fine_isr); False: v4
    fine8_sp: int = 0                                 # v8: the estimator's set point (d units); 0 = absent. Implies the interrupt SOF and the burst model
    grid_jump_per_s: float = 0.0                      # the mouse's grid stepping by itself by -60..60 us (M 2026-11-07: about one per 5..10 s, cause U)
    probe: list = None                                # a list: each band sample's d - set point, as the firmware sees it, is appended (converge)
    isr_burst_per_s: float = 0.0                      # bursts in which the USB interrupt runs late by 0..isr_burst_max us, drawn per SOF (M: 1..2 per 10 s, each 50..100 ms, most pairs rejected; cause U)
    isr_burst_ms: float = 80.0
    isr_burst_max: float = 80.0
    isr_late_p: float = 0.0                           # share of SOFs whose interrupt capture runs 8..14 us late (M: about 3 % of the frames at RX 60..69 saw a SOF hook about 12 us late, cause U)
    ontime: float = 1.0                               # share of frames with t <= 51, the only ones that refresh arrival; the rest are second-slot frames (4 kHz: U, the first fine run measured age 212)
    stretch_extra: float = 0.0                        # us a taken correction moves the grid beyond its byte; 4.5 fits the measured 8 kHz teeth (U: not explained, 4 kHz unmeasured)
    seed: int = 1


def run_loop(c, seconds=2.0):
    """Returns per-frame records (t_us, true phase after SOF, outcome, byte or 0)."""
    rng = random.Random(c.seed)
    code = HZ[c.hz]
    slot, per_report = RATES[code]
    g = Dongle(sof=Sof(state=3 if c.sof_started else 0), fine=Fine(sp=c.fine_sp, rate=code, fresh=c.fine_fresh, isr=c.fine_isr, ki=c.fine_ki, guard=c.fine_guard) if c.fine_sp else None)
    if c.fine8_sp:
        g.fine8 = Fine8(sp=c.fine8_sp, rate=code)
    jrng = random.Random(c.seed * 13 + 5)
    irng = random.Random(c.seed * 31 + 7)             # its own stream: runs without fine_isr draw exactly what they drew before
    brng = random.Random(c.seed * 17 + 3)
    bursts, tb = [], 0.0
    while c.isr_burst_per_s and tb < seconds * 1e6:
        tb += brng.expovariate(c.isr_burst_per_s) * 1e6
        bursts.append(tb)
    in_burst = lambda t: any(b <= t < b + c.isr_burst_ms * 1e3 for b in bursts)
    isr_lat_at = lambda t: min(c.latency, 1.0) + (irng.uniform(0, c.isr_burst_max) if in_burst(t) else irng.uniform(8, 14) if irng.random() < c.isr_late_p else 0.0)
    isr_lat = lambda: isr_lat_at(0.0)
    isr_n, isr_next, isr_cc1, isr_cc2 = 0, isr_lat(), None, None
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
        if c.grid_jump_per_s and jrng.random() < c.grid_jump_per_s * period / 1e6:
            t += jrng.uniform(-60, 60)
            ta = t + rng.gauss(0, c.arrival_jitter)
        while (c.fine_isr or c.fine8_sp) and isr_n * sof_us + isr_next <= ta:     # the USB interrupt's captures by this frame: CC2 = the old CC1, CC1 = now
            isr_cc2, isr_cc1 = isr_cc1, timer(isr_n * sof_us + isr_next)
            isr_n, isr_next = isr_n + 1, isr_lat_at(isr_n * sof_us)
        if carries and not lost:
            late_frame = c.ontime < 1.0 and rng.random() >= c.ontime
            f = Frame(cc4=19, cc5=25 + slot if late_frame else 25, crc=1, hdr=(m.seq << 1) | (len(out) & 1), timer=timer(ta - c.measure_shift), period=slot,
                      **({"cc1": isr_cc1, "cc2": isr_cc2, "usb_pending": isr_n * sof_us <= ta} if (c.fine_isr or c.fine8_sp) and isr_cc2 is not None else {}))
            _, oc, _ = on_end(g, f)
            if c.probe is not None and oc == "band" and g.fine is not None and g.fine8 is None:
                c.probe.append(g.fine.last - g.fine.sp)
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

    def end(self, g, f, link_up=False, entry=None):
        """One EVENTS_END: the real ISR from its entry (or from `entry`, e.g. vector 44's shim, so a wrapper on its literal runs too)."""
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
        if f.cc1 is not None:                         # RXABSSOF's interrupt captures; only the fine servo v4 reads them in this ISR
            self.w(SOFT + 0x544, f.cc1)
            self.w(SOFT + 0x548, f.cc2)
        self.h(V["period"], f.period)
        self.h(V["period2"], f.period * 2)
        word = 0x02000300 if f.special else 0x00000700
        self.w(V["rxbuf"], word)
        self.b(V["rxbuf"] + 2, f.hdr)
        self.b(0x23006E20, 0)                         # rf_cb_table+0x44: no down-link change pending
        self.b(0x23006E1C, 0 if link_up else 1)       # rf_cb_table+0x40: 1 = the link-up block at 0x23001F24 already ran
        self.call(RADIO_ISR if entry is None else entry, count=20000)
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

    def restore(self, m, mode=1):
        self.wr(self.TIM + 0x54C, m.cc3)
        self.wr(self.PERIOD, m.period, 2)
        self.wr(self.MODE, mode, 1)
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
