#!/usr/bin/env python3
"""ko1_probe.py -- the chain-sync ground truth (plan/16 section 8), run through the dongle's `rxprobe` (`ko1 cfg rxchainprobe`; the mouse's
`probe` module went with the patch pipeline, plan/41).

Each step asks one "may this core touch that register" question with reads, writes and captures, and prints what it saw and what that means.
The steps that can be refused by the system controller's configuration come last: a refused access may fault and reset the mouse, which shows
here as a lost reply (that is then the answer to that step; nothing is written to flash, and the mouse comes back by itself).

`run(probe, sleep, out)`: probe(op, address, value) -> int is `Mouse.rxprobe`; ProbeLost is raised by it when no reply comes.
Everything the script changes it puts back (TIMER021 stopped, its interrupt off, the DPPI channel and the publish / subscribe words cleared).
"""
import time

R32, W32, W8, PAIR, IRQS, CAP2 = 0, 1, 2, 3, 4, 5

T020, T021, DPPI020, IPCT020 = 0x53028000, 0x53029000, 0x53022000, 0x53024000
DPPI130, DPPI133, IPCT130, GPIOTE130, T130 = 0x5F922000, 0x5F9A1000, 0x5F921000, 0x5F934000, 0x5F9A2000
NVIC_ISER1, NVIC_ICER1, NVIC_IPR = 0xE000E104, 0xE000E184, 0xE000E400
IRQ = 41
# nRF54 TIMER: tasks START 0x000 STOP 0x004 CLEAR 0x00C CAPTURE[n] 0x040; SUBSCRIBE_CAPTURE[n] 0x0C0; EVENTS_COMPARE[n] 0x140; PUBLISH_COMPARE[n] 0x1C0;
# SHORTS 0x200 (COMPAREn_CLEAR = bit n); INTENSET 0x304 / INTENCLR 0x308 (COMPAREn = bit 16 + n); BITMODE 0x508; PRESCALER 0x510; CC[n] 0x540
START, STOP, CLEAR, CAPTURE, SUB_CAPTURE, PUB_COMPARE, SHORTS, INTENSET, INTENCLR, BITMODE, PRESCALER, CC = 0x000, 0x004, 0x00C, 0x040, 0x0C0, 0x1C0, 0x200, 0x304, 0x308, 0x508, 0x510, 0x540
CHEN, CHENSET, CHENCLR = 0x500, 0x504, 0x508
WRAP = 64000                                              # TIMER021's period in the test: a multiple of every slot and report period (125..1000 us), under 2^16
CH = 10                                                   # the DPPIC020 channel of the local routing test (stock uses 0..4; nrfx's allocator mask is 0x3F)


class ProbeLost(RuntimeError):
    """No reply to a probe: the mouse most likely reset (an access the system controller refuses faults)."""


class Refused(RuntimeError):
    """The firmware's own address guard refused the request (a bug in this script)."""


def _spread(vals, mod):
    """Smallest arc (in ticks) that holds every value on a circle of `mod` ticks."""
    v = sorted({x % mod for x in vals})
    if len(v) < 2:
        return 0
    gaps = [(v[(k + 1) % len(v)] - v[k]) % mod for k in range(len(v))]
    return mod - max(gaps)


def step_timer021_registers(p, sleep):
    """TIMER021 takes configuration: BITMODE, PRESCALER and a CC value read back as written."""
    p(W32, T021 + STOP, 1)
    p(W32, T021 + SHORTS, 0)
    got = [p(W32, T021 + BITMODE, 3), p(W32, T021 + PRESCALER, 5), p(W32, T021 + CC + 4, WRAP)]
    ok = got == [3, 5, WRAP]
    return ok, {"readback": got, "want": [3, 5, WRAP]}, ("TIMER021's registers hold what is written" if ok else "TIMER021 does not hold its configuration: not usable from this core")


def step_timer021_runs(p, sleep, clock=None):
    """TIMER021 counts, at 1 us per tick with TIMER020's prescaler (32 bits wide, free-running, over about a second of the host's clock)."""
    clock = clock or time.monotonic
    p(W32, T021 + CLEAR, 1)
    p(W32, T021 + START, 1)
    p(W32, T021 + CAPTURE, 1)
    t0, c0 = clock(), p(R32, T021 + CC, 0)
    sleep(1.0)
    p(W32, T021 + CAPTURE, 1)
    dt, c1 = clock() - t0, p(R32, T021 + CC, 0)
    total = (c1 - c0) & 0xFFFFFFFF
    rate = total / dt / 1e6 if dt else 0
    ok = 0.9 < rate < 1.1                                     # (the host's two timestamps bracket a radio round trip each: a few percent)
    p(W32, T021 + SHORTS, 2)                                  # from here on it wraps at WRAP (COMPARE1_CLEAR), for the 16-bit capture pairs
    p(W32, T021 + CLEAR, 1)
    return ok, {"ticks": total, "seconds": round(dt, 3), "mhz": round(rate, 4)}, (
        f"TIMER021 runs, about {rate:.3f} MHz against the host clock (1.000 expected)" if ok else
        "TIMER021 does not count: no clock, or the start task is refused" if not total else
        f"TIMER021 counts at {rate:.3f} MHz, not 1: its prescaler or clock differs from TIMER020's")


def step_same_clock(p, sleep, n=60):
    """TIMER020 (the slot grid) and TIMER021 captured back to back, interrupts off: the offset modulo the slot period must not move."""
    per = p(R32, T020 + CC + 12, 0) & 0xFFFF                   # CC3 = the slot period
    if not per or WRAP % per:
        return False, {"slot_period": per}, f"TIMER020's CC3 reads {per}: not a slot period (link down or a stretch in flight); run again while the mouse is connected"
    offs, late = [], 0
    for _ in range(n):
        v = p(CAP2, T020 + CAPTURE + 4 * 7, T021 + CAPTURE)   # stock's own scratch capture register CC7, and CC0
        late += (p(R32, T021 + CC, 0) & 0xFFFF) != v >> 16     # a capture that had not landed when the pair read it (a slow-domain timer would show this)
        offs.append(((v >> 16) - (v & 0xFFFF)) % per)
        sleep(0.03)
    sp = _spread(offs, per)
    ok = sp <= 3 and not late
    return ok, {"slot_period": per, "offsets": offs, "spread": sp, "captures_not_immediate": late}, (
        f"{late} of {n} captures were not in the CC register when read straight after the task: this timer needs the wait-for-capture rule" if late else
        f"the two timers hold their offset within {sp} us over {n} captures: one clock, no loop needed" if ok else
        f"the offset moved by {sp} us: either the grid was stretched meanwhile (turn the dongle's servo / fine off and repeat) or the timers do not share a clock")


def step_irq(p, sleep):
    """IRQ 41 reaches the handler in the software ISR table: a compare interrupt per wrap, at the read chain's level."""
    c0 = p(IRQS, 0, 0)
    p(W32, T021 + CC + 8, WRAP // 2)
    p(W8, NVIC_IPR + IRQ, 0x60)                                # hardware level 3: masked by irq_lock like the read chain (plan/13)
    p(W32, T021 + INTENSET, 1 << 18)
    p(W32, NVIC_ISER1, 1 << (IRQ - 32))
    sleep(1.0)
    p(W32, T021 + INTENCLR, 0xFFFFFFFF)
    p(W32, NVIC_ICER1, 1 << (IRQ - 32))
    c1 = p(IRQS, 0, 0)
    n = (c1 - c0) & 0xFFFFFFFF
    ok = 8 <= n <= 40                                          # 15.6 a second; the window is the host's
    return ok, {"interrupts": n}, (f"IRQ 41 delivered {n} interrupts in about a second (15.6 a second expected)" if ok else
                                   "no TIMER021 interrupt arrived: the line is not routed to this core, or the vector entry is not used" if not n else
                                   f"{n} interrupts in about a second, expected about 16")


def step_local_dppi(p, sleep, n=30):
    """A hardware capture of the grid: TIMER020 COMPARE[6] (the frame-build compare, unpublished in stock) -> DPPIC020 -> TIMER021 CAPTURE[3]."""
    per = p(R32, T020 + CC + 12, 0) & 0xFFFF
    was = p(R32, T020 + PUB_COMPARE + 4 * 6, 0)
    if was:
        return False, {"publish_compare6": was}, f"TIMER020 PUBLISH_COMPARE[6] is already in use ({was:#x}): not touched"
    word = 0x80000000 | CH
    got = [p(W32, T021 + SUB_CAPTURE + 4 * 3, word), p(W32, T020 + PUB_COMPARE + 4 * 6, word)]
    p(W32, DPPI020 + CHENSET, 1 << CH)
    chen = p(R32, DPPI020 + CHEN, 0)
    caps = []
    for _ in range(n):
        caps.append(p(R32, T021 + CC + 12, 0) & 0xFFFF)
        sleep(0.03)
    p(W32, DPPI020 + CHENCLR, 1 << CH)
    p(W32, T020 + PUB_COMPARE + 4 * 6, 0)
    p(W32, T021 + SUB_CAPTURE + 4 * 3, 0)
    moving = len(set(caps)) > 1
    sp = _spread(caps, per) if per and not WRAP % per else None
    ok = got == [word, word] and bool(chen >> CH & 1) and moving and sp is not None and sp <= 3
    return ok, {"readback": got, "chen": chen, "captures": caps, "slot_period": per, "spread": sp}, (
        f"the grid's frame-build compare is captured on TIMER021 in hardware, phase steady within {sp} us" if ok else
        "the publish / subscribe words or the channel enable did not hold" if got != [word, word] or not chen >> CH & 1 else
        "the channel is set but no capture arrived (the link idle, or the event does not reach the channel)" if not moving else
        f"captures arrive but their phase spreads over {sp} us")


def step_dump_bridges(p, sleep):
    """Read-only: what the stock firmware and the system controller left in the cross-domain blocks (the MOTION-edge route, tier A)."""
    d = {"dppic020_chen": p(R32, DPPI020 + CHEN, 0)}
    d["ipct020_subscribe_send"] = [p(R32, IPCT020 + 0x080 + 4 * k, 0) for k in range(8)]
    d["ipct020_publish_receive"] = [p(R32, IPCT020 + 0x180 + 4 * k, 0) for k in range(8)]
    d["dppic130_chen"] = p(R32, DPPI130 + CHEN, 0)
    d["ipct130_subscribe_send"] = [p(R32, IPCT130 + 0x080 + 4 * k, 0) for k in range(8)]
    d["ipct130_publish_receive"] = [p(R32, IPCT130 + 0x180 + 4 * k, 0) for k in range(8)]
    d["gpiote130_config"] = [p(R32, GPIOTE130 + 0x510 + 4 * k, 0) for k in range(8)]
    d["gpiote130_publish_in"] = [p(R32, GPIOTE130 + 0x180 + 4 * k, 0) for k in range(8)]
    return True, d, "read (raw values in the saved file: they decide how the MOTION edge can reach a radio-domain timer)"


def step_dppic133(p, sleep):
    """DPPIC133 is TIMER130's and SPI130's controller and is absent from the image's DPPI table: is a channel there grantable to this core?"""
    before = p(R32, DPPI133 + CHEN, 0)
    p(W32, DPPI133 + CHENSET, 1 << 7)
    chen = p(R32, DPPI133 + CHEN, 0)
    p(W32, DPPI133 + CHENCLR, 1 << 7)
    sub = p(W32, T130 + SUB_CAPTURE + 4 * 5, 0x80000007)
    p(W32, T130 + SUB_CAPTURE + 4 * 5, 0)
    ok = bool(chen >> 7 & 1)
    return ok, {"chen_before": before, "chen_after_set": chen, "timer130_subscribe_readback": sub}, (
        "DPPIC133 channel 7 can be enabled from this core: a hardware capture on the read timer is possible after all" if ok else
        "DPPIC133 ignores this core (as the image's DPPI table suggested): no DPPI task on TIMER130 / SPI130; build on the radio-domain timers")


STEPS = (("timer021-registers", step_timer021_registers), ("timer021-runs", step_timer021_runs), ("same-clock", step_same_clock), ("irq41", step_irq),
         ("local-dppi", step_local_dppi), ("bridges", step_dump_bridges), ("dppic133", step_dppic133))


def cleanup(p, dongle=False):
    """Put back what the steps may have left. On the dongle the DPPI channel is cleared by its own step only (it may be stock's), and NVIC is never touched."""
    todo = ((T021 + INTENCLR, 0xFFFFFFFF), (T021 + STOP, 1), (T021 + SHORTS, 0), (T021 + PUB_COMPARE + 8, 0), (T021 + SUB_CAPTURE + 12, 0)) if dongle else \
        ((T021 + INTENCLR, 0xFFFFFFFF), (NVIC_ICER1, 1 << (IRQ - 32)), (DPPI020 + CHENCLR, 1 << CH), (T021 + STOP, 1), (T021 + SHORTS, 0))
    for a, v in todo:
        try:
            p(W32, a, v)
        except (ProbeLost, Refused):
            return False
    return True


# DPPIC (nRF53 / nRF54 layout, D for the 53, H here): TASKS_CHG[g].EN 0x000 + 8g, .DIS 0x004 + 8g; SUBSCRIBE_CHG[g].EN 0x080 + 8g, .DIS 0x084 + 8g; CHG[g] 0x800 + 4g
CHG_SUB_DIS, CHG = 0x084, 0x800
# ---- the dongle's radio core (out/rx_probe_patch.py, `ko1 cfg rxchainprobe`; plan/17 WP2) ------------------------------------------------------------
# Its DPPI masks differ from the mouse's (nrfx table 0x0E0C3F24: DPPIC020 publish 0x0F, subscribe 0xF0), so nothing found on the mouse is assumed here.
# Stock touches TIMER020 CC0..CC6 and never CC7 / CAPTURE[7], and has no literal of TIMER021 (V, fwir.py touch TIMER020 on dongle_rad_stock, a literal scan).
# Same clock as TIMER020 is D (both local, hfxo) and is not tested: the dongle clears TIMER020 at every ADDRESS, so a fixed offset does not exist.
RADIO, DWT_CTRL, DWT_CYCCNT, DEMCR = 0x5302C000, 0xE0001000, 0xE0001004, 0xE000EDFC


def step_dongle_map(p, sleep):
    """Read-only: what stock uses on the dongle's radio core (TIMER020's compare / publish / subscribe set, DPPIC020's channels, RADIO's publish words)."""
    d = {"timer020_shorts": p(R32, T020 + SHORTS, 0), "timer020_inten": p(R32, T020 + 0x300, 0),
         "timer020_cc": [p(R32, T020 + CC + 4 * k, 0) for k in range(8)],
         "timer020_publish_compare": [p(R32, T020 + PUB_COMPARE + 4 * k, 0) for k in range(8)],
         "timer020_subscribe": {f"{0x080 + 4 * k:#05x}": v for k in range(32) if (v := p(R32, T020 + 0x080 + 4 * k, 0))},
         "dppic020_chen": p(R32, DPPI020 + CHEN, 0),
         "radio_0x180_0x1fc": {f"{0x180 + 4 * k:#05x}": v for k in range(32) if (v := p(R32, RADIO + 0x180 + 4 * k, 0))}}
    cc7 = [p(R32, T020 + CC + 28, 0) for _ in range(5)]
    d["timer020_cc7_samples"] = cc7
    used = [k for k in range(32) if d["dppic020_chen"] >> k & 1]
    return True, d, (f"read: DPPIC020 channels on {used}, TIMER020 publish words {[hex(x) for x in d['timer020_publish_compare']]}, CC7 "
                     f"{'untouched' if len(set(cc7)) == 1 else 'moving'}; RADIO 0x180..0x1FC nonzero at {sorted(d['radio_0x180_0x1fc'])} "
                     "(which RADIO events those are: check against the nRF54H20 register map before routing one)")


def step_dongle_dppi(p, sleep, ch=CH):
    """A free DPPIC020 channel routes on the dongle: TIMER021 COMPARE[2] -> channel -> TIMER021 CAPTURE[3] (itself, so no stock register is touched)."""
    chen = p(R32, DPPI020 + CHEN, 0)
    pubs = [p(R32, T020 + PUB_COMPARE + 4 * k, 0) for k in range(8)]
    if chen >> ch & 1 or any(x == 0x80000000 | ch for x in pubs):
        return False, {"chen": chen, "timer020_publish": pubs}, f"channel {ch} is in use by stock: pick another one (not touched)"
    word, at = 0x80000000 | ch, WRAP // 3
    p(W32, T021 + CC + 8, at)
    p(W32, T021 + CC + 12, 0)
    got = [p(W32, T021 + PUB_COMPARE + 4 * 2, word), p(W32, T021 + SUB_CAPTURE + 4 * 3, word)]
    p(W32, DPPI020 + CHENSET, 1 << ch)
    sleep(0.2)
    cap = p(R32, T021 + CC + 12, 0)
    p(W32, DPPI020 + CHENCLR, 1 << ch)
    p(W32, T021 + PUB_COMPARE + 4 * 2, 0)
    p(W32, T021 + SUB_CAPTURE + 4 * 3, 0)
    ok = got == [word, word] and cap == at
    return ok, {"readback": got, "capture": cap, "compare": at, "chen_before": chen}, (
        f"DPPIC020 channel {ch} routes on the dongle: TIMER021's compare captured exactly at {cap}" if ok else
        "the publish / subscribe words did not hold" if got != [word, word] else
        f"the channel is set but the capture reads {cap}, not {at}: the channel does not route from this core")


def step_dongle_dwt(p, sleep):
    """Is the DWT cycle counter there, on, and running (read-only; a refused access may reset the dongle, so this comes last)."""
    demcr, ctrl = p(R32, DEMCR, 0), p(R32, DWT_CTRL, 0)
    c0 = p(R32, DWT_CYCCNT, 0)
    sleep(0.05)
    c1 = p(R32, DWT_CYCCNT, 0)
    impl, on, runs = not ctrl >> 25 & 1, bool(demcr >> 24 & 1 and ctrl & 1), c0 != c1
    return impl, {"demcr": demcr, "dwt_ctrl": ctrl, "cyccnt": [c0, c1]}, (
        "the DWT has no cycle counter (NOCYCCNT)" if not impl else
        f"the cycle counter exists and {'runs' if runs else 'is stopped'} ({'enabled' if on else 'TRCENA / CYCCNTENA off: enabling it is one write each, not done here'})")


DONGLE_STEPS = (("dongle-map", step_dongle_map), ("timer021-registers", step_timer021_registers), ("timer021-runs", step_timer021_runs),
                ("dongle-dppi", step_dongle_dppi), ("dongle-dwt", step_dongle_dwt))


def run_dongle(probe, sleep=time.sleep, out=print, only=None):
    """The dongle's questions through `Mouse.rxprobe`; the same result shape and loss handling as `run`."""
    return run(probe, sleep, out, only, steps=DONGLE_STEPS, who="dongle")


def run(probe, sleep=time.sleep, out=print, only=None, steps=STEPS, who="mouse"):
    """-> {step: {"ok", "data", "text"} | {"lost": True}}. Stops the timer-dependent steps when TIMER021 is not usable; a lost reply ends the run."""
    res, usable = {}, True
    for name, fn in steps:
        if only and name not in only:
            continue
        if not usable and name in ("timer021-runs", "same-clock", "irq41", "local-dppi", "dongle-dppi"):
            out(f"[skip] {name}: needs TIMER021")
            continue
        try:
            ok, data, text = fn(probe, sleep)
        except ProbeLost:
            res[name] = {"lost": True}
            out(f"[LOST] {name}: no reply. The {who} most likely reset on a refused access: for this step that is the answer (not allowed). "
                "Wait for it to reconnect; run the remaining steps with --only.")
            return res
        res[name] = {"ok": ok, "data": data, "text": text}
        out(f"[{'ok' if ok else 'NO'}] {name}: {text}")
        if name in ("timer021-registers", "timer021-runs") and not ok:
            usable = False
    if not cleanup(probe, dongle=who == "dongle"):
        out(f"clean-up did not complete: power-cycle the {who} before judging anything else")
    return res


CALL = 6

