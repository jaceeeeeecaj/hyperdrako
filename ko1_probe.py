#!/usr/bin/env python3
"""ko1_probe.py -- the chain-sync ground truth (plan/16 section 8), run through the mouse's `probe` module (`ko1 cfg chainprobe`).

Each step asks one "may this core touch that register" question with reads, writes and captures, and prints what it saw and what that means.
The steps that can be refused by the system controller's configuration come last: a refused access may fault and reset the mouse, which shows
here as a lost reply (that is then the answer to that step; nothing is written to flash, and the mouse comes back by itself).

`run(probe, sleep, out)`: probe(op, address, value) -> int is `Mouse.probe`; ProbeLost is raised by it when no reply comes.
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


# ---- tier A: the MOTION edge (P0.09) to a radio-domain timer in hardware (plan/17 WP6 step 5, Q11; `ko1 cfg edgeprobe`) ---------------------------------
# GPIOTE130 IN[ch] -> PUBLISH_IN[ch] -> DPPIC130 channel C -> IPCT130 SUBSCRIBE_SEND[n] ...(the system controller's map: global channel n -> radio
# channel m)... radio IPCT PUBLISH_RECEIVE[m] -> DPPIC020 channel K -> TIMER021 SUBSCRIBE_CAPTURE[5]. GPIOTE130's interrupt does not reach this core
# (IRQ 308 is not connected: M 2026-11-15), but its event does latch, so the route is the only way to timestamp the edge or to wake a read on it.
# IPCT (nrfx, D): TASKS_SEND[n] 0x000, SUBSCRIBE_SEND[n] 0x080, EVENTS_RECEIVE[n] 0x100, PUBLISH_RECEIVE[n] 0x180. GPIOTE: EVENTS_IN[n] 0x100,
# PUBLISH_IN[n] 0x180, CONFIG[n] 0x510 (pin << 4 in bits 4..12, polarity 16..17, mode 1 = event: the stock driver's layout, eager_wake.md 13).
G_EVT, G_PUB, G_CFG, IP_SEND, IP_SUB, IP_EVT, IP_PUB = 0x100, 0x180, 0x510, 0x000, 0x080, 0x100, 0x180
MOTION_CFG = 0x00020091                                   # P0.09, falling edge, event mode
# DPPIC (nRF53 / nRF54 layout, D for the 53, H here): TASKS_CHG[g].EN 0x000 + 8g, .DIS 0x004 + 8g; SUBSCRIBE_CHG[g].EN 0x080 + 8g, .DIS 0x084 + 8g; CHG[g] 0x800 + 4g
CHG_SUB_DIS, CHG = 0x084, 0x800
EDGE_CANARY = 4                                           # a DPPIC130 channel inside the publish mask, off in stock: the canary the edge switches off
EDGE_C, EDGE_K, EDGE_CC = 5, CH, 3                        # (DPPIC020 channel 10 and CAPTURE[3]: the pair the local-dppi step proved on the mouse, 2026-11-12)                        # DPPIC130 channel (inside the mouse's publish mask 0x3F; stock enables 0 and 2), DPPIC020 channel, TIMER021 CC


def edge_steps(st):
    """The tier-A steps, sharing `st` (the channel, the link found, what was written: the clean-up puts every word back)."""

    def channel(p, sleep):
        """A free GPIOTE130 channel (CONFIG 0) set to P0.09, falling edge: does its event latch while the mouse moves?"""
        cfgs = [p(R32, GPIOTE130 + G_CFG + 4 * k, 0) for k in range(8)]
        free = [k for k in range(8) if cfgs[k] == 0]
        if not free:
            return False, {"config": cfgs}, "no free GPIOTE130 channel (every CONFIG is in use): not touched"
        ch = st["ch"] = free[0]
        got = p(W32, GPIOTE130 + G_CFG + 4 * ch, MOTION_CFG)
        st["wrote"].append((GPIOTE130 + G_CFG + 4 * ch, 0))
        seen = 0
        for _ in range(20):
            p(W32, GPIOTE130 + G_EVT + 4 * ch, 0)
            sleep(0.05)
            seen += p(R32, GPIOTE130 + G_EVT + 4 * ch, 0) & 1
        ok = got == MOTION_CFG and seen >= 5
        left = [k for k in range(8) if cfgs[k] == MOTION_CFG]
        note = (f" NOTE: channel(s) {left} already held P0.09 before this run: an earlier run's clean-up did not finish (the global domain kept "
                "it through the radio core's reset): power-cycle the mouse") if left else ""
        st["leftover"] = left
        return ok, {"config_before": cfgs, "channel": ch, "readback": got, "latched_in_20": seen, "leftover": left}, note.join((
            f"channel {ch} holds P0.09 and its event latched in {seen} of 20 windows of 50 ms (move the mouse during this step)" if ok else
            f"channel {ch} did not hold the configuration ({got:#x})" if got != MOTION_CFG else
            f"channel {ch} is set, but its event latched in only {seen} of 20 windows: was the mouse moving?", ""))

    def publish(p, sleep):
        """The edge onto the global DPPI: GPIOTE130 PUBLISH_IN[ch] and DPPIC130 channel C. Read back only."""
        ch, c = st["ch"], EDGE_C
        chen0 = p(R32, DPPI130 + CHEN, 0)
        if chen0 >> c & 1:
            return False, {"chen": chen0}, f"DPPIC130 channel {c} is already enabled by someone: not touched"
        got = p(W32, GPIOTE130 + G_PUB + 4 * ch, 0x80000000 | c)
        st["wrote"].append((GPIOTE130 + G_PUB + 4 * ch, 0))
        p(W32, DPPI130 + CHENSET, 1 << c)
        st["wrote"].append((DPPI130 + CHENCLR, 1 << c))
        chen = p(R32, DPPI130 + CHEN, 0)
        ok = got == 0x80000000 | c and bool(chen >> c & 1)
        return ok, {"publish_readback": got, "chen_before": chen0, "chen_after": chen}, (
            f"GPIOTE130 publishes the edge on DPPIC130 channel {c}, and the channel is enabled from this core" if ok else
            "PUBLISH_IN did not hold (GPIOTE130's publish is not this core's to set)" if got != 0x80000000 | c else
            f"DPPIC130 ignores this core's CHENSET for channel {c} (as DPPIC133 did): no global DPPI channel for this core")

    def canary(p, sleep):
        """(Opt-in since 2026-11-15: on the user's mouse an access to DPPIC130's channel-group registers reset it; they are not this core's.) Does the edge really travel on DPPIC130 channel C? A spare channel (the canary) in an unused channel group is switched on; the group's
        DIS task subscribes to channel C; if an edge passes, the canary goes off. Nothing outside DPPIC130 is touched."""
        c, q = EDGE_C, EDGE_CANARY
        chgs = [p(R32, DPPI130 + CHG + 4 * g, 0) for g in range(2)]
        free = [g for g in range(2) if chgs[g] == 0]
        if not free or p(R32, DPPI130 + CHEN, 0) >> q & 1:
            return False, {"chg": chgs}, "no free channel group or canary channel in DPPIC130: not touched"
        g = free[0]
        held = p(W32, DPPI130 + CHG + 4 * g, 1 << q)
        st["wrote"].append((DPPI130 + CHG + 4 * g, 0))
        sub = p(W32, DPPI130 + CHG_SUB_DIS + 8 * g, 0x80000000 | c)
        st["wrote"].append((DPPI130 + CHG_SUB_DIS + 8 * g, 0))
        off = 0
        for _ in range(10):
            p(W32, DPPI130 + CHENSET, 1 << q)
            st["wrote"].append((DPPI130 + CHENCLR, 1 << q))
            sleep(0.05)
            off += 1 - (p(R32, DPPI130 + CHEN, 0) >> q & 1)
        ok = held == 1 << q and sub == 0x80000000 | c and off >= 3
        return ok, {"group": g, "chg_readback": held, "sub_readback": sub, "canary_off_in_10": off}, (
            f"the edge travels on DPPIC130 channel {c}: it switched the canary off in {off} of 10 windows" if ok else
            "the channel group or its subscribe word did not hold" if held != 1 << q or sub != 0x80000000 | c else
            f"the edge never reached DPPIC130 channel {c} (canary off in {off} of 10): GPIOTE130's publish is accepted but does not carry from this core")

    def ipct_map(p, sleep):
        """Which global IPCT130 channel reaches which radio IPCT channel: trigger SEND[n] (one at a time) and look at the radio side's RECEIVE events.
        Stock subscribes nothing on either side (chainprobe, 2026-11-12); a channel linked to another domain could reach it too (warned by the host)."""
        links, raw = {}, {}
        for n in range(8):
            for m in range(8):
                p(W32, IPCT020 + IP_EVT + 4 * m, 0)
            p(W32, IPCT130 + IP_SEND + 4 * n, 1)
            sleep(0.01)
            got = [p(R32, IPCT020 + IP_EVT + 4 * m, 0) & 1 for m in range(8)]
            raw[n] = got
            hit = [m for m in range(8) if got[m]]
            if hit:
                links[n] = hit
        for m in range(8):
            p(W32, IPCT020 + IP_EVT + 4 * m, 0)
        st["links"] = links
        ok = bool(links)
        return ok, {"links": {str(k): v for k, v in links.items()}, "receive_after_send": {str(k): v for k, v in raw.items()}}, (
            "global to radio IPCT links: " + ", ".join(f"IPCT130 {n} -> radio {v}" for n, v in links.items()) if ok else
            "no IPCT130 channel reaches the radio core's IPCT: the system controller's map links none (or SEND is not this core's): tier A is closed")

    def route(p, sleep):
        """The whole route on the first link, then TIMER021 (free-running, 1 us) captures the edge into CC5: does CC5 move while the mouse moves?"""
        if not st.get("links") or st.get("ch") is None:
            return False, {}, "needs a channel and a link (the steps before)"
        tried = {}
        for n, ms in st["links"].items():
            ok, data, text = route_one(p, sleep, n, ms[0])
            tried[f"{n}->{ms[0]}"] = data
            if ok:
                return ok, dict(data, tried=list(tried)), text
        return False, {"tried": tried}, text + f" (tried every link: {', '.join(tried)})"

    def route_one(p, sleep, n, m):
        c, k, ch = EDGE_C, EDGE_K, st["ch"]
        words = [(IPCT130 + IP_SUB + 4 * n, 0x80000000 | c), (IPCT020 + IP_PUB + 4 * m, 0x80000000 | k), (T021 + SUB_CAPTURE + 4 * EDGE_CC, 0x80000000 | k)]
        got = []
        for a, v in words:
            got.append(p(W32, a, v))
            st["wrote"].append((a, 0))
        p(W32, DPPI020 + CHENSET, 1 << k)
        st["wrote"].append((DPPI020 + CHENCLR, 1 << k))
        p(W32, T021 + STOP, 1), p(W32, T021 + SHORTS, 0), p(W32, T021 + BITMODE, 3), p(W32, T021 + PRESCALER, 5), p(W32, T021 + CLEAR, 1), p(W32, T021 + START, 1)
        st["wrote"].append((T021 + STOP, 1))
        p(W32, T021 + CC + 4 * EDGE_CC, 0)
        caps, recv, evts = [], 0, 0
        for _ in range(40):
            p(W32, IPCT020 + IP_EVT + 4 * m, 0)
            p(W32, GPIOTE130 + G_EVT + 4 * ch, 0)
            sleep(0.05)
            caps.append(p(R32, T021 + CC + 4 * EDGE_CC, 0))
            recv += p(R32, IPCT020 + IP_EVT + 4 * m, 0) & 1
            evts += p(R32, GPIOTE130 + G_EVT + 4 * ch, 0) & 1
        for a, v in words:                                 # (this link's words off again before the next one is tried)
            p(W32, a, 0)
        p(W32, DPPI020 + CHENCLR, 1 << k)
        p(W32, T021 + STOP, 1)
        moving = len(set(caps)) > 5
        ok = got == [v for _, v in words] and moving
        return ok, {"link": [n, m], "readback": got, "captures": caps, "radio_receive_windows": recv, "gpiote_event_windows": evts}, (
            f"the MOTION edge reaches TIMER021 in hardware (IPCT130 {n} -> radio {m}): CC{EDGE_CC} took {len(set(caps))} values in 40 windows; tier A works" if ok else
            "a subscribe / publish word did not hold" if got != [v for _, v in words] else
            f"the words hold, but the capture did not move: edges latched in {evts} windows, the radio side received in {recv} (0 there = the link does not carry "
            "this channel's events; was the mouse moving?)")

    def radio_half(p, sleep):
        """The radio half alone: radio IPCT PUBLISH_RECEIVE[m] -> DPPIC020 K -> TIMER021 CAPTURE[5], fed by triggering IPCT130 SEND[n] by hand
        (which ipct-map showed reaches the radio side). Each trigger should leave a new count in CC5."""
        if not st.get("links"):
            return False, {}, "needs a link (ipct-map)"
        n, ms = next(iter(st["links"].items()))
        m, k = ms[0], EDGE_K
        w = [(IPCT020 + IP_PUB + 4 * m, 0x80000000 | k), (T021 + SUB_CAPTURE + 4 * EDGE_CC, 0x80000000 | k)]
        got = [p(W32, a, v) for a, v in w]
        p(W32, DPPI020 + CHENSET, 1 << k)
        p(W32, T021 + STOP, 1), p(W32, T021 + BITMODE, 3), p(W32, T021 + PRESCALER, 5), p(W32, T021 + CLEAR, 1), p(W32, T021 + START, 1)
        caps = []
        for _ in range(8):
            p(W32, IPCT130 + IP_SEND + 4 * n, 1)
            sleep(0.02)
            caps.append(p(R32, T021 + CC + 4 * EDGE_CC, 0))
        for a, v in w:
            p(W32, a, 0)
        p(W32, DPPI020 + CHENCLR, 1 << k)
        p(W32, T021 + STOP, 1)
        ok = got == [v for _, v in w] and len(set(caps)) >= 6
        st["radio_ok"] = ok
        control = None
        if not ok:                                         # the control: the same DPPIC020 channel and capture, fed by TIMER020's frame-build compare
            p(W32, T021 + CLEAR, 1), p(W32, T021 + START, 1)          # (on a running timer: the loop above stopped it)
            cok, cdata, ctext = step_local_dppi(p, sleep, n=10)
            p(W32, T021 + STOP, 1)
            cok = len(set(cdata.get("captures", []))) > 1        # (captures arriving is the control; the phase check assumes a wrapping timer, not this free-running one)
            control = {"ok": cok, "text": ctext, "captures": cdata.get("captures")}
        ok_txt = "" if control is None else (" CONTROL: the local route (TIMER020 -> DPPIC020 channel %d -> TIMER021) %s, so the radio IPCT's publish is what "
                                             "does not carry" % (k, "works now") if control["ok"] else
                                             " CONTROL: the local route did not capture either (%s), so this run says nothing about the IPCT" % control["text"])
        return ok, {"link": [n, m], "readback": got, "captures": caps, "control": control}, (
            f"the radio half works: each hand-made send on IPCT130 {n} was captured on TIMER021 ({len(set(caps))} distinct counts in 8)" if ok else
            "the radio half does not carry: radio IPCT -> DPPIC020 -> TIMER021 lost the hand-made sends (a word did not hold)" if got != [v for _, v in w] else
            f"the radio half does not carry: the sends reach the radio IPCT's event, but its publish does not reach TIMER021 ({len(set(caps))} distinct counts)") + ok_txt

    def route_fixed(p, sleep):
        """Opt-in (`--only edge-route-fixed`): the links found are IPCT130 n -> radio n for the DPPIC130 channels stock enables (0, 2). If the system
        wires DPPIC130 channel n to the bridge itself, the edge has to be published on channel n: GPIOTE130 PUBLISH_IN = n, no IPCT130 subscription
        written, radio PUBLISH_RECEIVE[n] -> DPPIC020 K -> CC5. Channel n is stock's too: whatever subscribes to it sees the edges while this runs."""
        if not st.get("links") or st.get("ch") is None:
            return False, {}, "needs a channel and a link (the steps before)"
        ch, k = st["ch"], EDGE_K
        chen = p(R32, DPPI130 + CHEN, 0)
        tried = {}
        for n, ms in st["links"].items():
            if not chen >> n & 1:
                continue
            m = ms[0]
            w = [(GPIOTE130 + G_PUB + 4 * ch, 0x80000000 | n), (IPCT020 + IP_PUB + 4 * m, 0x80000000 | k), (T021 + SUB_CAPTURE + 4 * EDGE_CC, 0x80000000 | k)]
            for a, v in w:
                p(W32, a, v)
                st["wrote"].append((a, 0))
            p(W32, DPPI020 + CHENSET, 1 << k)
            st["wrote"].append((DPPI020 + CHENCLR, 1 << k))
            p(W32, T021 + STOP, 1), p(W32, T021 + BITMODE, 3), p(W32, T021 + PRESCALER, 5), p(W32, T021 + CLEAR, 1), p(W32, T021 + START, 1)
            st["wrote"].append((T021 + STOP, 1))
            caps, recv = [], 0
            for _ in range(20):
                p(W32, IPCT020 + IP_EVT + 4 * m, 0)
                sleep(0.05)
                caps.append(p(R32, T021 + CC + 4 * EDGE_CC, 0))
                recv += p(R32, IPCT020 + IP_EVT + 4 * m, 0) & 1
            for a, v in w:
                p(W32, a, 0)
            p(W32, DPPI020 + CHENCLR, 1 << k)
            p(W32, T021 + STOP, 1)
            tried[f"{n}->{m}"] = {"captures": caps, "radio_receive_windows": recv}
            if len(set(caps)) > 5:
                return True, {"tried": tried}, (f"the edge reaches TIMER021 when published on DPPIC130 channel {n} itself (the system wires channel {n} to "
                                                 f"IPCT130 {n} -> radio {m}): tier A works on a fixed channel")
        return False, {"tried": tried}, ("no fixed wiring: publishing on " + ", ".join(f"{t} (radio side received in {d['radio_receive_windows']} of 20)" for t, d in tried.items())
                                         + " did not reach TIMER021" if tried else
                                         "none of the linked channels is enabled in DPPIC130: nothing tried")

    steps = (("edge-channel", channel), ("edge-publish", publish), ("ipct-map", ipct_map), ("radio-half", radio_half), ("edge-route", route))
    return steps + ((("edge-route-fixed", route_fixed),) if st.get("fixed") else ()) + ((("dppi-canary", canary),) if st.get("canary") else ())


def run_edge(probe, sleep=time.sleep, out=print, only=None):
    """`ko1 cfg edgeprobe`: the tier-A steps, then everything written is put back (in reverse order) and TIMER021 stopped."""
    st = {"ch": None, "wrote": [], "fixed": bool(only and "edge-route-fixed" in only), "canary": bool(only and "dppi-canary" in only)}
    if only and "edge-channel" not in only:                # (a later step alone still needs a channel, and the route its links: run those again)
        only = ["edge-channel"] + list(only)
    if only and "edge-route-fixed" in only and "ipct-map" not in only:
        only = list(only) + ["ipct-map"]
    try:
        res = run(probe, sleep, out, only, steps=edge_steps(st), who="mouse")
    finally:                                               # (also when a step raises: the global domain keeps what is left through a radio-core reset)
        ok = True
        for a, v in reversed(st["wrote"]):
            try:
                probe(W32, a, v)
            except (ProbeLost, Refused):
                ok = False
                break
        if not ok:
            out("the edge probe's own clean-up did not complete: power-cycle the mouse")
    return res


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


# ---- the spaceprobe build (out/modbuild.py SpaceProbe): may code run behind the stock image's last page? ------------------------------------------------
SPC_MARKS = (0x0E08C000, 0x0E08D000, 0x0E090000, 0x0E09F000)
CALL = 6


def spc_value(a):
    return 0x5A000000 | (a >> 8) & 0xFFFFFF


def run_space(probe):
    """-> [(address, 'ok' | 'wrong' | 'refused' | 'lost', value)], in address order. A lost reply ends the run (the mouse reset on that call)."""
    out = []
    for a in SPC_MARKS:
        try:
            v = probe(CALL, a, 0)
        except Refused:
            out.append((a, "refused", None))
            continue
        except ProbeLost:
            out.append((a, "lost", None))
            break
        out.append((a, "ok" if v == spc_value(a) else "wrong", v))
    return out


def space_text(res):
    L = []
    for a, st, v in res:
        if st == "ok":
            t = f"runs (returned {v:#010x})"
        elif st == "wrong":
            t = f"returned {v:#010x}, not {spc_value(a):#010x}: the bytes there are not the marker"
        elif st == "refused":
            t = "refused by the probe (not a spaceprobe build?)"
        else:
            t = "no reply: the mouse most likely faulted calling it (not executable, or not written); it resets by itself"
        L.append(f"  {a:#010x}: {t}")
    ok = [a for a, st, _ in res if st == "ok"]
    L.append(f"usable for code up to at least {max(ok) + 32:#010x}" if ok else "no marker ran")
    return L
