#!/usr/bin/env python3
"""eager_busy_patch.py -- sensor-paced reads: while the mouse moves, the idle loop watches the sensor's MOTION pin and starts a read on every frame with
motion (modbuild module `eager-busy`; out/analysis/sensor_paced.md option 3, "eager-wake-busy"). Needs path and live-delta.

Why: a timed read sits a fixed lead before the frame build and the sensor's frames slide past it, so the newest motion in a frame is 0..1 frame + the lead
old, and without a read lock the phase is random per power-up. Here the read follows the sensor: the frame build takes whatever has been summed
(live-delta), and nothing is aimed at a moment. Model (work/read_age_model.py, 46 us read path): 114 -> 85 us mean at 4 kHz.

Pieces (V = read in the stock code):
  * WEBI, called by the direct path (WPTH) after the motion callback, wireless only: a read with motion sets MOVE (STATS + 138) to eager-busy.window
    (default 16), an empty read counts it down to 0. MOVE = 0 (the .bss value after power-up): still.
  * WEBY, at the idle loop's `bl arch_cpu_idle` (0x0E07AFE6; the Zephyr idle loop 0x0E07AFC8 calls it with BASEPRI 0x60 after its timeout bookkeeping):
      still, or the transport not radio (0x2300AE83 != 1): b.w arch_cpu_idle (stock: WFI).
      moving: BASEPRI 0 (interrupts in, as arch_cpu_idle would), then spin: while MOVE != 0, read P0 IN; MOTION (P0.09) low = a frame with motion is
      waiting. One attempt per low period (re-armed only by a high sample), so a frame is never read twice: with BASEPRI 0x60 (the kernel's irq_lock
      level: masks the read chain at its level 3..7, never the slot timer (0) or the radio (1)), spi_burst's in-flight flag clear (else the frame is the
      timed read's) and the driver in its read state (0x2300BD23 != 1 and (0x2300BD22 & 0xF7) == 0xB7, the tick op's own test), call the sensor driver's
      tick op ([0x23009D28] + 0x40) as the read tick does; BASEPRI 0 again. A driver outside its read state sets MOVE = 0 (the tick op would take its
      status path, which posts a message to the sensor thread every 4th call: never driven from here). Once MOVE is 0, return to the idle loop (BASEPRI 0),
      whose next pass goes to WFI.
    Fixed 2026-11-15 after the user saw occasional crashes with the first version, which retried on every low sample (a second read of the same frame
    possible, and a pin stuck low with the driver in its status path drove that path in a tight loop with MOVE never counted down).
    The tick op (0x0E07CC84, V) makes no scheduler call: its gates, an atomic store, spi_burst (EasyDMA, own BASEPRI 0x60 section), counters. The decode
    and the callback run in the SPI-end interrupt as for every read. The spin stays in WEBY rather than returning per pass because each idle-loop pass
    reprograms the system timer (0x0E0830E4); a thread made ready by an interrupt still preempts the idle thread at once (PendSV, BASEPRI 0).
  * The timed read (rlock or the stock timer) is untouched and keeps reading at the report rate; it is what notices the first motion after a rest.
Costs: direct path +10 (moving) / +12 (still) per read, as eager-wake; slot end, radio, button edges +0. While moving the core does not sleep (current U).
"""
import os
import random
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.dirname(HERE), os.path.join(os.path.dirname(HERE), "work")]
import stats_patch as sp  # noqa: E402

EB_MOVE = 138                                             # STATS offset (138..139 free: eager-wake 136..137, probe 140..143)
IDLE_SITE, IDLE_FN = 0x0E07AFE6, 0x0E07E770              # the idle loop's `bl arch_cpu_idle`; arch_cpu_idle (cpsid i; basepri 0; dsb; wfi; cpsie i)
IDLE_OLD = bytes.fromhex("03f0c3fb")
TRANSPORT = 0x2300AE83                                    # 1 radio, 0 wired, 4 other (abs_patch AE83)
P0IN = 0x5F938000 + 0xC                                   # P0 IN (MOTION = bit 9, active low)
SPI_BUSY, API = 0x2300AAC7, 0x23009D28                    # spi_burst's in-flight flag; [API] = the sensor driver's ops, +0x40 = the tick op
LOCK = 0x60
MSR_BASEPRI_R3 = ".byte 0x83, 0xf3, 0x11, 0x88"        # msr basepri, r3 (Keystone has no msr basepri; the bytes of arch_cpu_idle's own instruction at 0x0E07E774)
WINDOW_DEFAULT = 16
DRV_BAD, DRV_HEALTH = 0x2300BD23, 0x2300BD22            # the decode op's status: BD23 = 1 (no valid frame) or (BD22 & 0xF7) != 0xB7 sends the tick op to its status path
BROKEN = ("nomask", "nobusy", "nogate", "notransport", "noset", "nodown", "noedge", "nostate")
COST = "direct path +10 (moving) / +12 (still) per read; every other hot path +0; while moving the core spins instead of sleeping"


def _a(r, a):
    return [f"movw {r}, #{a & 0xFFFF:#x}", f"movt {r}, #{a >> 16:#x}"]


def webi(window, broken=None):
    """WEBI (r0, r1, r2, r3 free; called with bl from WPTH after the callback): MOVE = window after a read with motion, MOVE - 1 (to 0) after an empty one."""
    assert 0 < sp.STATS - (sp.LAT_SAMPLE + 2) < 4096 and 1 <= window <= 255
    moving = [] if broken == "noset" else [f"movs r3, #{window}", f"strb r3, [r2, #{EB_MOVE}]"]
    down = [] if broken == "nodown" else ["subs r3, #1", f"strb r3, [r2, #{EB_MOVE}]"]
    return (_a("r2", sp.STATS) + [f"subw r1, r2, #{sp.STATS - (sp.LAT_SAMPLE + 2):#x}", "ldr r1, [r1]", "cbz r1, ebe"] + moving + ["bx lr",
            "ebe:", f"ldrb r3, [r2, #{EB_MOVE}]", "cbz r3, ebr"] + down + ["ebr:", "bx lr"])


def weby(broken=None):
    """WEBY, in place of the idle loop's call of arch_cpu_idle (lr = the idle loop). r4 = P0 IN, r5 = STATS, r6 = armed (a read may start at the next low
    sample): set by a high sample, cleared by every low sample that tries, so one attempt per low period and never a second read of one frame. A busy SPI
    leaves it cleared (that frame is the timed read's). A driver outside its read state (the tick op would take its status path, which posts a message every
    4th call) sets MOVE = 0: the spin ends and the idle loop goes to WFI; the timed read handles the driver as in stock."""
    gate = [] if broken == "nogate" else [f"ldrb r3, [r2, #{EB_MOVE}]", "cmp r3, #0", "beq.w eby"]
    tr = [] if broken == "notransport" else [f"subw r3, r2, #{sp.STATS - TRANSPORT:#x}", "ldrb r3, [r3]", "cmp r3, #1", "bne.w eby"]
    mask = [] if broken == "nomask" else [f"movs r3, #{LOCK:#x}", MSR_BASEPRI_R3, "isb sy"]
    busy = [] if broken == "nobusy" else [f"subw r3, r5, #{sp.STATS - SPI_BUSY:#x}", "ldrb r3, [r3]", "cmp r3, #0", "bne.w ebu"]
    state = [] if broken == "nostate" else [f"ldrb.w r3, [r5, #{DRV_BAD - sp.STATS:#x}]", "cmp r3, #1", "beq.w ebs",
                                            f"ldrb.w r3, [r5, #{DRV_HEALTH - sp.STATS:#x}]", "and r3, r3, #0xf7", "cmp r3, #0xb7", "bne.w ebs"]
    loopgate = [f"ldrb r3, [r5, #{EB_MOVE}]", "cmp r3, #0", "beq.w ebx"] if broken != "nogate" else []
    disarm = [] if broken == "noedge" else ["movs r6, #0"]
    return (_a("r2", sp.STATS) + gate + tr + ["push {r4, r5, r6, lr}", "mov r5, r2", "movs r6, #1"] + _a("r4", P0IN) + ["movs r3, #0", MSR_BASEPRI_R3, "isb sy",
            "ebl:"] + loopgate + ["ldr r3, [r4]", "lsls r3, r3, #22", "bpl.w ebp", "movs r6, #1", "b.w ebl",
            "ebp:", "cmp r6, #0", "beq.w ebl"] + disarm + mask + busy + state + [
            f"sub.w r3, r5, #{sp.STATS - API:#x}", "ldr r3, [r3]", "cmp r3, #0", "beq.w ebu", "ldr r3, [r3, #0x40]", "cmp r3, #0", "beq.w ebu", "blx r3",
            "ebu:", "movs r3, #0", MSR_BASEPRI_R3, "isb sy", "b.w ebl",
            "ebs:", "movs r3, #0", f"strb r3, [r5, #{EB_MOVE}]", "b.w ebu",
            "ebx:", "pop {r4, r5, r6, pc}",
            "eby:"] + _a("r3", IDLE_FN | 1) + ["bx r3"])                          # (not b.w: Keystone can misplace an absolute b.w after .byte lines)


def hook(stock, addr):
    if bytes(stock[IDLE_SITE - sp.IMAGE_BASE:IDLE_SITE - sp.IMAGE_BASE + 4]) != IDLE_OLD:
        sys.exit("eager-busy: the idle loop's call of arch_cpu_idle is not stock")
    return (IDLE_SITE, IDLE_OLD, sp.assemble([f"bl #{addr:#x}"], IDLE_SITE), "EBUSY:idle", "idle loop: WEBY (spin on MOTION while moving) instead of arch_cpu_idle", False)


# ------------------------------------------------------------------------------------------------ models and checks on the real code
def model_webi(word, move, window):
    return window if word else max(move - 1, 0)


def check_webi(img, addrs, F, window, rng, emu):
    """WPTH with a registered callback on the wireless path, then WEBI: MOVE against the model for random samples and starting values."""
    n = 0
    for _ in range(300):
        word = rng.choice((0, 0, 1, 0x10000, rng.getrandbits(32)))
        move = rng.choice((0, 1, window, 255, rng.randrange(256)))
        e = emu(img)
        e.allowed.append((sp.STATS + EB_MOVE, sp.STATS + EB_MOVE + 1))
        e.allowed.append((0x2302F000, 0x23030000))
        CB = 0x23021001
        e.uc.mem_write(CB - 1, b"\x70\x47")
        e.uc.mem_write(sp.LAT_CBPTR, struct.pack("<I", CB))
        e.uc.mem_write(sp.LAT_TRANSPORT, b"\x01\x20\x70\x47")
        e.uc.mem_write(sp.LAT_SAMPLE + 2, struct.pack("<I", word))
        e.uc.mem_write(sp.STATS + EB_MOVE, bytes([move]))
        e.periph = []
        e.run(addrs["WPTH"], {"r0": 0x23005C34})
        got = e.uc.mem_read(sp.STATS + EB_MOVE, 1)[0]
        want = model_webi(word, move, window)
        if got != want or e.stray or e.faults or e.periph:
            F(f"eager-busy WEBI: word {word:#x} MOVE {move} -> {got}, want {want}; stray {e.stray[:2]} faults {e.faults[:1]} periph {e.periph[:2]}")
        n += 1
    return n


def check_weby(img, addrs, F, rng, emu):
    """WEBY on the real code with a scripted MOTION pin, MOVE, transport, SPI flag, driver state and driver ops. Still or not radio: straight to
    arch_cpu_idle with lr intact and no other effect. Moving: one attempt per low period (the first low sample after a high one, or the first sample);
    an attempt with the SPI flag clear, the driver in its read state and the ops present calls the tick op, with BASEPRI 0x60; an attempt that finds the
    driver outside its read state sets MOVE = 0 and ends the spin there; BASEPRI 0 while spinning and on the way out; the return to the idle loop once MOVE is 0; r4..r11 kept; no write anywhere."""
    import unicorn.arm_const as C
    from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_READ
    n = 0
    TICK = 0x23021101
    for trial in range(400):
        move = rng.choice((0, 3, 16, 200))
        tr = rng.choice((1, 1, 1, 0, 4))
        pins = [rng.random() < 0.5 for _ in range(rng.randrange(1, 30))]       # True = low (a frame waiting)
        if rng.random() < 0.3:
            pins = [True] * len(pins)                                           # stuck low: at most one attempt
        busy = [rng.random() < 0.2 for _ in pins]
        okst = [rng.random() < 0.95 for _ in pins]                              # the driver in its read state at that sample
        api_ok = rng.random() < 0.9
        e = emu(img)
        e.allowed.append((sp.STATS + EB_MOVE, sp.STATS + EB_MOVE + 1))          # (written only when the driver is out of its read state; checked below)
        e.uc.mem_write(TICK - 1, b"\x70\x47")
        e.uc.mem_write(0x23021200 + 0x40, struct.pack("<I", TICK))
        e.uc.mem_write(API, struct.pack("<I", 0x23021200 if api_ok else 0))
        e.uc.mem_write(IDLE_FN, b"\x70\x47")
        e.uc.mem_write(sp.STATS + EB_MOVE, bytes([move]))
        e.uc.mem_write(TRANSPORT, bytes([tr]))
        e.uc.reg_write(C.UC_ARM_REG_BASEPRI, LOCK)
        k = [0]
        log = []

        def pin(uc, acc, a, size, v, _):
            i = k[0]
            if i >= len(pins):
                uc.mem_write(sp.STATS + EB_MOVE, b"\x00")              # the motion stopped: the next gate test sees MOVE = 0
                uc.mem_write(P0IN, struct.pack("<I", 0xFFFFFFFF))
                return
            uc.mem_write(P0IN, struct.pack("<I", 0xFFFFFFFF & ~((1 << 9) if pins[i] else 0)))
            uc.mem_write(SPI_BUSY, bytes([busy[i]]))
            uc.mem_write(DRV_BAD, bytes([0 if okst[i] else rng.choice((1, 0))]))
            uc.mem_write(DRV_HEALTH, bytes([rng.choice((0xB7, 0xBF)) if okst[i] else 0xA7]) if okst[i] or uc.mem_read(DRV_BAD, 1)[0] != 1 else bytes([0xB7]))
            log.append(("sample", i, uc.reg_read(C.UC_ARM_REG_BASEPRI)))
            k[0] += 1
        e.uc.hook_add(UC_HOOK_MEM_READ, pin, begin=P0IN, end=P0IN + 3)
        e.uc.hook_add(UC_HOOK_CODE, lambda uc, a, s, _: log.append(("tick", k[0] - 1, uc.reg_read(C.UC_ARM_REG_BASEPRI))), begin=TICK - 1, end=TICK - 1)
        e.uc.hook_add(UC_HOOK_CODE, lambda uc, a, s, _: log.append(("idle", uc.reg_read(C.UC_ARM_REG_LR),
                                                                         [uc.reg_read(getattr(C, f"UC_ARM_REG_R{j}")) for j in range(4, 12)])), begin=IDLE_FN, end=IDLE_FN)
        regs = {f"r{j}": 0x1000 * j + 7 for j in range(4, 12)}
        e.periph = []
        e.run(addrs["WEBY"], regs, limit=20000)
        bp_out = e.uc.reg_read(C.UC_ARM_REG_BASEPRI)
        gated = move and tr == 1
        ticks = [x for x in log if x[0] == "tick"]
        want_ticks, stop_at, armed = [], None, True
        for i, low in enumerate(pins):
            if not low:
                armed = True
                continue
            if not armed:
                continue
            armed = False
            if busy[i]:
                continue
            if not okst[i]:
                stop_at = i
                break
            if api_ok:
                want_ticks.append(i)
        if not gated:
            want_ticks = []
        idle = [x for x in log if x[0] == "idle"]
        r_out = [e.uc.reg_read(getattr(C, f"UC_ARM_REG_R{j}")) for j in range(4, 12)]
        tag = (f"MOVE {move} transport {tr} pins {''.join('L' if p else 'h' for p in pins)} busy {''.join('b' if b else '.' for b in busy)} "
               f"state {''.join('.' if o else 'X' for o in okst)} ops {api_ok}")
        bad = []
        if gated:
            if [t[1] for t in ticks] != want_ticks:
                bad.append(f"tick op at samples {[t[1] for t in ticks]}, want {want_ticks}")
            if any(t[2] != LOCK for t in ticks):
                bad.append(f"tick op with BASEPRI {[hex(t[2]) for t in ticks]}")
            if stop_at is not None and (k[0] != stop_at + 1 or e.uc.mem_read(sp.STATS + EB_MOVE, 1)[0] != 0):
                bad.append(f"driver out of its read state at sample {stop_at}: samples read {k[0]}, MOVE {e.uc.mem_read(sp.STATS + EB_MOVE, 1)[0]} (want the spin to end there, MOVE 0)")
            if any(s[2] != 0 for s in log if s[0] == "sample"):
                bad.append("the pin sampled with BASEPRI not 0")
            if idle or bp_out != 0:
                bad.append(f"left through arch_cpu_idle {len(idle)} / BASEPRI {bp_out:#x} on the way out")
        else:
            if ticks or len(idle) != 1 or idle[0][1] != 0x2303F001 or idle[0][2] != [regs[f"r{j}"] for j in range(4, 12)] or log[:-1]:
                bad.append(f"not straight to arch_cpu_idle: {log[:4]}")
        if r_out != [regs[f"r{j}"] for j in range(4, 12)]:
            bad.append("r4..r11 not kept")
        if e.stray or e.faults or e.periph:
            bad.append(f"writes {e.stray[:2]} {e.periph[:2]} faults {e.faults[:1]}")
        if bad:
            F(f"eager-busy WEBY {tag}: " + "; ".join(bad))
        n += 1
    return n


def check(img, addrs, F, window, emu, seed=29):
    rng = random.Random(seed)
    if bytes(img[IDLE_SITE - sp.IMAGE_BASE:IDLE_SITE - sp.IMAGE_BASE + 4]) != sp.assemble([f"bl #{addrs['WEBY']:#x}"], IDLE_SITE):
        F("eager-busy: the idle loop does not call WEBY")
    return check_webi(img, addrs, F, window, rng, emu) + check_weby(img, addrs, F, rng, emu)
