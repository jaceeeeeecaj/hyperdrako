#!/usr/bin/env python3
"""pin_poll_patch.py -- sensor-paced reads started from an interrupt: while the mouse moves, a TIMER021 compare polls the sensor's MOTION pin every
pin-poll.period us and starts a read on every frame with motion (modbuild module `pin-poll`; plan/18 section 3, the replacement for eager-busy). Needs
path and live-delta.

Why (out/analysis/sensor_paced.md option 3): the timed read sits a fixed lead before the frame build and the sensor's frames slide past it; here the
read follows the sensor and the frame build takes whatever has been summed (live-delta). Model (work/read_age_model.py, 46 us read path): newest motion
at the 4 kHz frame build 114 -> 85 us mean. eager-busy did the same from the idle thread and froze the report stream on the mouse; pin-poll starts every
read from an interrupt at the read chain's level, as every stock read is started, and leaves the idle loop alone.

Pieces (V = read in the stock code):
  * WPPS, called by the direct path (WPTH) after the motion callback, wireless only: a read with motion refills the budget (STATS + 139) to 255 polls
    and, if the poll is not running, sets TIMER021 up (stopped, cleared, PRESCALER 5 = 1 us, 32 bit, CC0 = period, SHORTS COMPARE0_CLEAR, INTENSET
    COMPARE0; IRQ 41 gets IRQ 418's NVIC priority byte, as rlock's WRHO does, and is enabled) and starts it, running + armed. An empty read does nothing.
  * WPPI, vector 41 (a direct interrupt with the stock read interrupt's prologue; every exit through the stock read interrupt's exit 0x0E06C10C, so
    ISR_DIRECT_PM (0x0E073844: _kernel.idle -> pm_system_resume) and the reschedule test (0x0E073384) run as after any stock read, V). Clears
    COMPARE[0], then:
      transport (0x2300AE83) != 1, or the budget used up -> stop (TASKS_STOP, flags 0); else budget - 1;
      MOTION (P0 IN bit 9) high -> armed;
      low and not armed -> nothing (one attempt per low period: a frame is never read twice);
      low, armed, spi_burst's in-flight flag (0x2300AAC7) set -> nothing, still armed: the read in flight was started before this frame (its burst
        clears the pin within its first bytes), so the frame is read once that read is done;
      the driver outside its read state (0x2300BD23 == 1 or (0x2300BD22 & 0xF7) != 0xB7: the tick op would take its status path, which posts a message
        to the sensor worker every 4th call), or no driver ops ([0x23009D28] == 0) -> stop;
      else disarm and call the tick op 0x0E07CC84 (the driver's ops + 0x40, V) as the read tick does. Decode and callback run in the SPI-end interrupt.
  * WPPG, the tick op's table word (ops + 0x40 at 0x0E086494, read by the stock read tick 0x0E0709B4, V): while the poll runs and a read is in flight,
    the timed read is skipped once instead of being refused. Why (V, out/analysis/mouse_flow.md): the tick op sets 0x2300A8F8 (burst in flight) and calls
    spi_burst, which refuses a start while a transfer runs; a refused start leaves A8F8 set and counts 0x2300BD1F, and a second refusal in a row calls
    spi_abort ([0x2300A864]). eager-busy's own reads checked the flag, but the timed read did not, and with reads in flight about 60 % of the time while
    moving it collided often: a candidate for its freezes (not confirmed on hardware). The skip is one-shot (a second busy tick in a row goes to the
    tick op as stock), so a stuck transfer still reaches stock's recovery, two ticks later than stock; while the poll is stopped WPPG is the stock call.
RAM: STATS + 138 flags (bit 0 running, bit 1 armed, bit 2 the timed read was skipped), + 139 budget. 0 after power-up: stopped.
Costs (measured: check_wpps, the ledger, emulation): WPPS 7 instructions on a read without motion, 12 with motion while the poll runs, 41 on the
first read with motion after a rest (the start; that is the ledger's motion read: direct path +40, 12 peripheral accesses); read tick +6 (WPPG's flag
test); while moving one poll interrupt per period: 46..50 instructions with the stock prologue and exit, 66 when it starts a read (about 5 % of the
core at 16 us and 128 MHz); slot end, radio, button edges +0.
Risk (plan/18): eager-busy's freeze was never explained. If it came from reading at the sensor's frame rate itself (the sensor worker 0x0E07CEAC
sets A8F4 and waits while A8F8 is set, then calls spi_abort after two waits), pin-poll can freeze too.
"""
import os
import random
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "work")]
import stats_patch as sp  # noqa: E402

FLAGS, BUDGET = 138, 139                                  # STATS offsets (free: eager-wake 136..137, probe 140..143, live-delta 144..147, rlock 148..183)
RUN, ARMED, SKIPPED = 1, 2, 4
BUDGET_FULL = 255
PERIOD_DEFAULT, PERIOD_MIN, PERIOD_MAX = 16, 8, 64        # us (the sensor's frame is 75 us at 13.3k fps)
T021 = 0x53029000                                         # TIMER021 (rlock_patch T021): free unless rlock / probe / motion-edge is selected
NVIC_ISER1, NVIC_IPR = 0xE000E104, 0xE000E400
IRQ, IRQ_RT = 41, 418
VECTOR, VECTOR_OLD = sp.IMAGE_BASE + 4 * (16 + IRQ), 0x0E073961   # vector 41: the common wrapper in stock (rlock_patch VECTOR)
ISR_EXIT = 0x0E06C10C                                     # the stock read interrupt's exit: bl ISR_DIRECT_PM; bl the reschedule test; pop {r0, r3, r4, lr}; mov sp, r0; bx lr
TICK_OP, TICK_WORD = 0x0E07CC84, 0x0E086494               # the sensor driver's tick op and its table word (ops + 0x40; ops = 0x0E086454)
TRANSPORT = 0x2300AE83                                    # 1 radio, 0 wired, 4 other
P0IN = 0x5F938000 + 0xC                                   # P0 IN (MOTION = bit 9, active low)
SPI_BUSY, API = 0x2300AAC7, 0x23009D28                    # spi_burst's in-flight flag; [API] = the sensor driver's ops
DRV_BAD, DRV_HEALTH = 0x2300BD23, 0x2300BD22              # the tick op's own state test (eager_busy_patch)
STEADY_MAX, STILL_MAX = 12, 7                            # instructions WPPS may run per read: motion with the poll running (the refill), no motion
BROKEN = ("notransport", "nobudget", "noarm", "nobusy", "nostate", "nostop", "noclear", "norefill", "nostart", "noprio", "noguard", "noskip1", "guardall")
COST = ("direct path +12 per read while moving (+40 on the first read after a rest: the timer start), +7 still; read tick +6; while moving one poll "
        "interrupt per pin-poll.period (46..50 instructions, 66 when it starts a read: ~5 % of the core at 16 us); slot end, radio, buttons +0")


def _a(r, a):
    return [f"movw {r}, #{a & 0xFFFF:#x}", f"movt {r}, #{a >> 16:#x}"]


def wpps(period, broken=None):
    """WPPS (r0..r3 free; called with bl from WPTH after the callback, wireless only). A read with motion: budget full; not running -> set up and start."""
    assert PERIOD_MIN <= period <= PERIOD_MAX and 0 < sp.STATS - (sp.LAT_SAMPLE + 2) < 4096
    refill = [] if broken == "norefill" else [f"movs r3, #{BUDGET_FULL}", f"strb r3, [r2, #{BUDGET}]"]
    start = [] if broken == "nostart" else ["movs r3, #1", "str r3, [r1]"]
    prio = [] if broken == "noprio" else [f"ldrb.w r3, [r0, #{IRQ_RT}]", f"strb.w r3, [r0, #{IRQ}]"]
    return (_a("r2", sp.STATS) + [f"subw r1, r2, #{sp.STATS - (sp.LAT_SAMPLE + 2):#x}", "ldr r1, [r1]", "cmp r1, #0", "beq.w psr"] + refill
            + [f"ldrb r3, [r2, #{FLAGS}]", f"tst r3, #{RUN}", "bne.w psr"] + _a("r1", T021)
            + ["movs r3, #1", "str r3, [r1, #4]", "str r3, [r1, #0xc]", "movs r3, #5", "str.w r3, [r1, #0x510]", "movs r3, #3", "str.w r3, [r1, #0x508]",
               f"movs r3, #{period}", "str.w r3, [r1, #0x540]", "movs r3, #1", "str.w r3, [r1, #0x200]", "movs r3, #0", "str.w r3, [r1, #0x140]",
               "mov.w r3, #0x10000", "str.w r3, [r1, #0x304]"] + _a("r0", NVIC_IPR) + prio + _a("r0", NVIC_ISER1)
            + [f"mov.w r3, #{1 << (IRQ - 32):#x}", "str r3, [r0]", f"movs r3, #{RUN | ARMED}", f"strb r3, [r2, #{FLAGS}]"] + start + ["psr:", "bx lr"])


def wppg(broken=None):
    """WPPG, the tick op's table word: running and a transfer in flight -> skip this tick once (SKIPPED); else clear SKIPPED and go to the tick op.
    Uses r3 and ip only (the tick op's arguments in r0..r2 pass through)."""
    if broken == "noguard":
        return [f"b.w #{TICK_OP:#x}"]
    skip1 = [] if broken == "noskip1" else [f"tst ip, #{SKIPPED}", "bne.w pgc"]
    run = [] if broken == "guardall" else [f"tst ip, #{RUN}", "beq.w pgt"]
    return (_a("r3", sp.STATS) + [f"ldrb.w ip, [r3, #{FLAGS}]"] + run + [f"subw r3, r3, #{sp.STATS - SPI_BUSY:#x}", "ldrb r3, [r3]", "cmp r3, #0", "beq.w pgc"]
            + skip1 + [f"orr ip, ip, #{SKIPPED}", "b.w pgs",
               "pgc:", f"bic ip, ip, #{SKIPPED}", "pgs:"] + _a("r3", sp.STATS) + [f"strb.w ip, [r3, #{FLAGS}]", f"tst ip, #{SKIPPED}", "bne.w pgr",
               "pgt:", f"b.w #{TICK_OP:#x}", "pgr:", "bx lr"])


def wppi(broken=None):
    """WPPI, vector 41. r2 = STATS, r3 = TIMER021, r1 = flags, r0 scratch."""
    b = broken
    clear = [] if b == "noclear" else ["movs r0, #0", "str.w r0, [r3, #0x140]"]
    tr = [] if b == "notransport" else [f"subw r0, r2, #{sp.STATS - TRANSPORT:#x}", "ldrb r0, [r0]", "cmp r0, #1", "bne.w ppst"]
    bud = [f"ldrb r0, [r2, #{BUDGET}]", "cmp r0, #0", "beq.w ppst"] + ([] if b == "nobudget" else ["subs r0, #1", f"strb r0, [r2, #{BUDGET}]"])
    busy = [] if b == "nobusy" else [f"subw r0, r2, #{sp.STATS - SPI_BUSY:#x}", "ldrb r0, [r0]", "cmp r0, #0", "bne.w ppx"]
    state = [] if b == "nostate" else [f"ldrb.w r0, [r2, #{DRV_BAD - sp.STATS:#x}]", "cmp r0, #1", "beq.w ppst",
                                       f"ldrb.w r0, [r2, #{DRV_HEALTH - sp.STATS:#x}]", "and r0, r0, #0xf7", "cmp r0, #0xb7", "bne.w ppst"]
    disarm = [] if b == "noarm" else [f"bic r1, r1, #{ARMED}", f"strb r1, [r2, #{FLAGS}]"]
    stop = ([] if b == "nostop" else ["movs r0, #1", "str r0, [r3, #4]"]) + ["movs r0, #0", f"strb r0, [r2, #{FLAGS}]"]
    return (["mov r0, sp", "bic r1, r0, #7", "mov sp, r1", "push {r0, r3, r4, lr}"] + _a("r3", T021) + clear + _a("r2", sp.STATS) + tr + bud
            + [f"ldrb r1, [r2, #{FLAGS}]"] + _a("r0", P0IN) + ["ldr r0, [r0]", "tst r0, #0x200", "beq.w pplo", f"orr r1, r1, #{ARMED}", f"strb r1, [r2, #{FLAGS}]", "b.w ppx",
               "pplo:", f"tst r1, #{ARMED}", "beq.w ppx"] + busy + state
            + [f"sub.w r0, r2, #{sp.STATS - API:#x}", "ldr r0, [r0]", "cmp r0, #0", "beq.w ppst"] + disarm + [f"bl #{TICK_OP:#x}", "b.w ppx",
               "ppst:"] + stop + ["ppx:", f"b.w #{ISR_EXIT:#x}"])


def hooks(old, addrs):
    """[(address, old, new, fn, reason, data)]: vector 41 -> WPPI, the tick op's table word -> WPPG (both data words)."""
    if old(VECTOR, 4) != struct.pack("<I", VECTOR_OLD) or old(TICK_WORD, 4) != struct.pack("<I", TICK_OP | 1):
        sys.exit("pin-poll: vector 41 or the tick op's table word is not stock")
    return [(VECTOR, old(VECTOR, 4), struct.pack("<I", addrs["WPPI"] | 1), "PINPOLL:vector41", "vector 41 (TIMER021) -> WPPI: the MOTION poll", True),
            (TICK_WORD, old(TICK_WORD, 4), struct.pack("<I", addrs["WPPG"] | 1), "PINPOLL:tickword", "driver ops + 0x40 -> WPPG: a timed read never collides with a poll's read", True)]


# ------------------------------------------------------------------------------------------------ models and checks on the real code
def start_writes(period, prio):
    """WPPS's peripheral writes when it starts the poll, in order: (address, value)."""
    return [(T021 + 4, 1), (T021 + 0xC, 1), (T021 + 0x510, 5), (T021 + 0x508, 3), (T021 + 0x540, period), (T021 + 0x200, 1), (T021 + 0x140, 0),
            (T021 + 0x304, 0x10000), (NVIC_IPR + IRQ, prio), (NVIC_ISER1, 1 << (IRQ - 32)), (T021, 1)]


def model_wpps(word, flags, budget):
    """-> (flags, budget, starts)."""
    if not word:
        return flags, budget, False
    if flags & RUN:
        return flags, BUDGET_FULL, False
    return RUN | ARMED, BUDGET_FULL, True


def model_wppg(flags, busy):
    """-> (calls the tick op, flags)."""
    if not flags & RUN:
        return True, flags
    if busy and not flags & SKIPPED:
        return False, flags | SKIPPED
    return True, flags & ~SKIPPED


def model_wppi(flags, budget, tr, low, busy, okst, api):
    """One poll -> (flags, budget, action): 'stop', 'tick' or 'none'."""
    if tr != 1 or budget == 0:
        return 0, budget, "stop"
    budget -= 1
    if not low:
        return flags | ARMED, budget, "none"
    if not flags & ARMED or busy:
        return flags, budget, "none"
    if not okst or not api:
        return 0, budget, "stop"
    return flags & ~ARMED, budget, "tick"


def _ram(e, flags=None, budget=None):
    if flags is not None:
        e.uc.mem_write(sp.STATS + FLAGS, bytes([flags, budget]))
    return tuple(e.uc.mem_read(sp.STATS + FLAGS, 2))


def check_wpps(img, addrs, F, period, rng, emu):
    """WPTH with a registered callback on the wireless path, then WPPS: flags, budget and the timer / NVIC writes against the model; the steady cost
    (a read with the poll running, a read without motion) bounded in instructions."""
    from unicorn import UC_HOOK_CODE
    n = 0
    for _ in range(200):
        word = rng.choice((0, 0, 1, 0x10000, rng.getrandbits(32)))
        flags = rng.choice((0, 0, RUN | ARMED, RUN, RUN | SKIPPED, ARMED))
        budget = rng.randrange(256)
        prio = rng.choice((0xE0, 0x80, 0x60, 0xC0))
        e = emu(img)
        e.allowed.append((sp.STATS + FLAGS, sp.STATS + BUDGET + 1))
        CB = 0x23021001
        e.uc.mem_write(CB - 1, b"\x70\x47")
        e.uc.mem_write(sp.LAT_CBPTR, struct.pack("<I", CB))
        e.uc.mem_write(sp.LAT_TRANSPORT, b"\x01\x20\x70\x47")
        e.uc.mem_write(sp.LAT_SAMPLE + 2, struct.pack("<I", word))
        e.uc.mem_write(NVIC_IPR + IRQ_RT, bytes([prio]))
        _ram(e, flags, budget)
        e.periph = []
        cnt = [0]
        lo = addrs["WPPS"]
        e.uc.hook_add(UC_HOOK_CODE, lambda uc, a, s, _: cnt.__setitem__(0, cnt[0] + 1), begin=lo, end=lo + len(sp.assemble(wpps(period), lo)) - 1)
        e.run(addrs["WPTH"], {"r0": 0x23005C34})
        f2, b2, starts = model_wpps(word, flags, budget)
        if not starts and cnt[0] > (STEADY_MAX if word else STILL_MAX):
            F(f"pin-poll WPPS: {cnt[0]} instructions per read ({'moving, running' if word else 'no motion'}; at most {STEADY_MAX if word else STILL_MAX})")
        want = start_writes(period, prio) if starts else []
        got = _ram(e)
        if got != (f2, b2) or e.periph != want or e.stray or e.faults:
            F(f"pin-poll WPPS: word {word:#x} flags {flags} budget {budget} -> {got}, want {(f2, b2)}; writes {e.periph[:12]} want {want}; "
              f"stray {e.stray[:2]} faults {e.faults[:1]}")
        n += 1
    return n


def check_wppg(img, addrs, F, rng, emu):
    """WPPG on the real code: the tick op reached (with r0..r2 as they came) or skipped, and the flags, against the model; no other write."""
    import unicorn.arm_const as C
    from unicorn import UC_HOOK_CODE
    n = 0
    for flags in range(8):
        for busy in (0, 1):
            e = emu(img)
            e.allowed.append((sp.STATS + FLAGS, sp.STATS + FLAGS + 1))
            e.uc.mem_write(TICK_OP, b"\x70\x47")
            e.uc.mem_write(SPI_BUSY, bytes([busy]))
            budget = rng.randrange(256)
            _ram(e, flags, budget)
            hit = []
            e.uc.hook_add(UC_HOOK_CODE, lambda uc, a, s, _: hit.append(tuple(uc.reg_read(getattr(C, f"UC_ARM_REG_R{j}")) for j in range(3))), begin=TICK_OP, end=TICK_OP)
            e.periph = []
            e.run(addrs["WPPG"], {"r0": 0x111, "r1": 0x222, "r2": 0x333})
            call, f2 = model_wppg(flags, busy)
            want = [(0x111, 0x222, 0x333)] if call else []
            if hit != want or _ram(e) != (f2, budget) or e.periph or e.stray or e.faults:
                F(f"pin-poll WPPG: flags {flags} busy {busy}: tick op {hit} want {want}, flags {_ram(e)} want {(f2, budget)}; {e.periph[:2]} {e.stray[:2]} {e.faults[:1]}")
            n += 1
    return n


def check_wppi(img, addrs, F, rng, emu, trials=300):
    """WPPI on the real code, poll after poll in one machine (state carried in RAM), with a scripted MOTION pin, transport, SPI flag, driver state and
    ops, against model_wppi: the flags and budget, COMPARE[0] cleared at every poll, TASKS_STOP exactly on a stop, the tick op exactly on 'tick',
    every exit through the stock read interrupt's exit, r4..r11 and sp kept, no other write. Also, model-free: two reads always have a high sample
    between them (no frame read twice), and none starts with the SPI flag set."""
    import unicorn.arm_const as C
    from unicorn import UC_HOOK_CODE
    n = 0
    for _ in range(trials):
        e = emu(img)
        e.allowed.append((sp.STATS + FLAGS, sp.STATS + BUDGET + 1))
        e.uc.mem_write(TICK_OP, b"\x70\x47")
        flags, budget = RUN | ARMED, rng.choice((BUDGET_FULL, 3, 1, 0, rng.randrange(256)))
        _ram(e, flags, budget)
        hit = []
        e.uc.hook_add(UC_HOOK_CODE, lambda uc, a, s, _: hit.append("tick"), begin=TICK_OP, end=TICK_OP)
        e.uc.hook_add(UC_HOOK_CODE, lambda uc, a, s, _: hit.append("exit"), begin=ISR_EXIT, end=ISR_EXIT)
        stuck = rng.random() < 0.2
        lows, ticks = [], []
        for k in range(rng.randrange(1, 40)):
            tr = 1 if rng.random() < 0.95 else rng.choice((0, 4))
            low = stuck or rng.random() < 0.5
            busy = rng.random() < 0.25
            okst = rng.random() < 0.95
            api = rng.random() < 0.97
            e.uc.mem_write(TRANSPORT, bytes([tr]))
            e.uc.mem_write(P0IN, struct.pack("<I", 0xFFFFFFFF & ~((1 << 9) if low else 0)))
            e.uc.mem_write(SPI_BUSY, bytes([busy]))
            e.uc.mem_write(DRV_BAD, bytes([0 if okst else rng.choice((1, 0))]))
            e.uc.mem_write(DRV_HEALTH, bytes([rng.choice((0xB7, 0xBF)) if okst or e.uc.mem_read(DRV_BAD, 1)[0] == 1 else rng.choice((0xA7, 0x37, 0x00))]))
            e.uc.mem_write(API, struct.pack("<I", 0x0E086454 if api else 0))
            hit.clear()
            e.periph = []
            regs = {f"r{j}": 0x1000 * j + k for j in range(4, 12)}
            e.run(addrs["WPPI"], regs)
            f2, b2, act = model_wppi(flags, budget, tr, low, busy, okst, api)
            want_p = [(T021 + 0x140, 0)] + ([(T021 + 4, 1)] if act == "stop" else [])
            want_h = (["tick"] if act == "tick" else []) + ["exit"]
            r_out = {f"r{j}": e.uc.reg_read(getattr(C, f"UC_ARM_REG_R{j}")) for j in range(4, 12)}
            bad = []
            if _ram(e) != (f2, b2):
                bad.append(f"flags/budget {_ram(e)}, want {(f2, b2)}")
            if e.periph != want_p:
                bad.append(f"writes {e.periph[:4]}, want {want_p}")
            if hit != want_h:
                bad.append(f"path {hit}, want {want_h}")
            if r_out != regs or e.uc.reg_read(C.UC_ARM_REG_SP) != 0x23030000:
                bad.append("r4..r11 / sp not kept")
            if e.stray or e.faults:
                bad.append(f"stray {e.stray[:2]} faults {e.faults[:1]}")
            if "tick" in hit:
                if busy:
                    bad.append("a read started with the SPI flag set")
                if ticks and all(lows[ticks[-1] + 1:k]):
                    bad.append(f"a second read in one low period (reads at polls {ticks[-1]} and {k})")
                ticks.append(k)
            lows.append(low)
            if bad:
                F(f"pin-poll WPPI poll {k} (flags {flags} budget {budget} transport {tr} low {low} busy {busy} state {okst} ops {api}): " + "; ".join(bad))
                break
            flags, budget = f2, b2
            n += 1
            if act == "stop":
                break
    return n


def check(img, addrs, F, period, emu, seed=31):
    rng = random.Random(seed)
    if bytes(img[VECTOR - sp.IMAGE_BASE:VECTOR - sp.IMAGE_BASE + 4]) != struct.pack("<I", addrs["WPPI"] | 1):
        F("pin-poll: vector 41 is not WPPI")
    if bytes(img[TICK_WORD - sp.IMAGE_BASE:TICK_WORD - sp.IMAGE_BASE + 4]) != struct.pack("<I", addrs["WPPG"] | 1):
        F("pin-poll: the tick op's table word is not WPPG")
    return check_wpps(img, addrs, F, period, rng, emu) + check_wppg(img, addrs, F, rng, emu) + check_wppi(img, addrs, F, rng, emu)
