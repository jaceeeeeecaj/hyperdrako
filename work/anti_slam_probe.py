#!/usr/bin/env python3
"""anti_slam_probe.py -- the emulation behind out/analysis/anti_slam.md (stage 1 of AGENT_TASK_anti_slam.md). Read-only: it patches nothing.

    python work/anti_slam_probe.py            (needs unicorn: ko1's venv)

Three probes on the STOCK image, running its own code:

  1. lift      the motion callback 0x0E0705F8 on a sample whose Lift_Stat byte (sample[1], 0x2300A967) is 1 or 0: does the lifted flag 0x230083C0 follow it,
               which functions run (F_lift 0x0E068B64, F_land 0x0E068B9C, the semaphore give), and what happens with profile +0x19 = 0.
  2. landing   the stock button engine (debounce_patch.ButtonSim: the firmware's edge handler 0x23000E10 and timer handler 0x23000F3C) with what the lift-off
               thread does at a landing (0x0E068A52..0x0E068A68: button state [0xA] := 1 and a 28 ms timer): which raw edge traces are reported, and when.
               Compared with the same traces without the landing lockout.
  3. speed     (printed as 4 and 5) Speed Click (profile +0x12 / +0x13, on in every click-core build) moves the lockout of left / right onto the alternate timer starters (0x0E068684 /
               0x0E0686BC) and their own work handlers (0x0E068BC4 / 0x0E068CA8) in place of the stock handler (0x0E068D8C). Both handlers on every timer-handler
               result, pin level and edge-handler result: which timer / edge handler calls each makes, and what Speed Click's does to the GPIOTE channel. Then the real
               timer handler at the end of a landing lockout: which result it returns, so which arming Speed Click leaves.
"""
import os
import struct
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "out")]
import debounce_patch as dp  # noqa: E402
import plock_patch as pp  # noqa: E402
import stats_patch as sp  # noqa: E402

IMG = bytes(sp.load_image(os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex")))
FLAG, SAMPLE = 0x230083C0, sp.LAT_SAMPLE


def lift_trial(lift, start_flag=0, conn=1, mode=0, defer19=20):
    from unicorn import UC_HOOK_CODE
    e = pp.Emu(IMG)
    e.uc.mem_write(0x0E07B370, b"\x70\x47")                              # k_sem_give: bx lr (its calls are recorded)
    hits = []
    for name, a in (("F_lift", 0x0E068B64), ("lift_body", 0x0E068B74), ("F_land", 0x0E068B9C), ("land_body", 0x0E068BA8), ("sem_give", 0x0E07B370)):
        e.uc.hook_add(UC_HOOK_CODE, lambda uc, addr, s, _, n=name: hits.append(n), begin=a, end=a)
    e.b(0x2300AE83, conn)                                                 # 0x0E06E448's byte (the callback proceeds when it is 1)
    e.b(0x2300B20E, 1)
    e.b(0x2300B20F, mode)                                                 # 0x0E084E98 returns 7 + mode
    e.b(0x230064F4, 0)                                                    # the active profile is 0 ...
    e.b(0x230064F0 + 0x19, defer19)                                       # ... and its +0x19 (the vendor's lifted press delay)
    e.b(FLAG, start_flag, 4)
    e.b(SAMPLE, 1)
    e.b(SAMPLE + 1, lift)
    e.uc.mem_write(SAMPLE + 2, struct.pack("<hh", 0, 0))
    e.run(0x0E0705F8, {"r0": SAMPLE}, limit=20000)
    return e.b(FLAG, None, 4), hits, e.faults


def engine(edges, aa96, landing_at=0.0, lock_ms=28.0, end=200.0):
    """The stock engine on raw edges [(t_ms, level)] (0 = pressed), with the landing handler's effect at `landing_at` (None: no landing): the button's
    lockout flag := 1 (0x0E068A64) and its timer started for lock_ms (0x23000C60(button, 0x1c)). Same event loop as ButtonSim.run, plus that one event."""
    b = dp.ButtonSim(IMG, aa96=aa96, panel=aa96[1])
    edges, level, i, armed = sorted(edges), 1, 0, landing_at is None
    while True:
        ne = edges[i][0] if i < len(edges) else None
        nt = b.timer
        if not armed and (ne is None or landing_at <= ne) and (nt is None or landing_at <= nt):
            b.now, armed = landing_at, True
            b.e.uc.mem_write(dp.A977 + 0xA, b"\x01")
            b.timer = landing_at + lock_ms
            continue
        if nt is not None and (ne is None or nt <= ne) and nt <= end:
            b.now, b.timer = nt, None
            r = b.call(dp.TIMER_FN, level)
            if r == 3 and level == 1:
                b.call(dp.EDGE_FN, 1)
            elif r == 4 and level == 0:
                b.call(dp.EDGE_FN, 0)
            continue
        if ne is None:
            break
        t, lv = edges[i]
        i += 1
        if lv == level:
            continue
        level, b.now = lv, t
        b.call(dp.EDGE_FN, lv)
    return b.out


SC_HANDLER, ST_HANDLER, TIMER_FN, EDGE_FN, PIN_RD = 0x0E068BC4, 0x0E068D8C, 0x23000F3C, 0x23000E10, 0x0E068664
SC_REC, SC_BASE, ST_REC, ST_LEVEL = 0x230083BC, 0x230083B4, 0x230083AC, 0x2300452C        # the work handlers' literals: record pointers, -> GPIOTE base, the cached level
GPIOTE, CH = 0x5F930000, 3


def work_handler(handler, r, level, er):
    """One work-item expiry: the timer handler returns r, the pin reads `level`, the edge handler returns er -> (handler calls, GPIOTE writes)."""
    from unicorn import UC_HOOK_MEM_WRITE
    e = sp.Emu(IMG, 0)
    for a in (TIMER_FN, EDGE_FN, PIN_RD):
        e.stub(a)
    e.ret[TIMER_FN], e.ret[EDGE_FN], e.ret[PIN_RD] = r, er, level
    rec = 0x23020000
    e.uc.mem_write(rec, bytes([1, 0, 8, 8, 0, CH, 2]))                     # record: type, port, pin, global pin, channel, button 2
    e.uc.mem_write(rec + 0x100, struct.pack("<I", GPIOTE))
    for a, v in ((SC_REC, rec), (SC_BASE, rec + 0x100), (ST_REC, rec)):
        e.uc.mem_write(a, struct.pack("<I", v))
    e.uc.mem_write(ST_LEVEL, bytes([level]))
    e.uc.mem_write(GPIOTE + 0x510 + 4 * CH, struct.pack("<I", 0x30801))
    names = {0x100 + 4 * CH: "event clear", 0x510 + 4 * CH: "CONFIG", 0x354: "INTENSET", 0x358: "INTENCLR"}
    io = []
    e.uc.hook_add(UC_HOOK_MEM_WRITE, lambda uc, acc, a, sz, v, _: io.append(f"{names.get(a - GPIOTE, hex(a - GPIOTE))}={v:#x}"), begin=GPIOTE, end=GPIOTE + 0xFFF)
    e.run(handler)
    return [("timer" if c[0] == TIMER_FN else "edge", c[1], c[2]) for c in e.calls if c[0] != PIN_RD], io


def speed_arming(r, level, er):
    """What Speed Click's handler leaves on the channel (read from 0x0E068BC4's branch table, confirmed by work_handler's GPIOTE writes)."""
    if r == 3:
        return "armed for a release edge" if level == 0 else {2: "interrupt off", 4: "armed for a release edge"}.get(er, "edge detection off")
    if r == 4:
        return "armed for a press edge" if level == 1 else {1: "interrupt off", 5: "armed for a press edge"}.get(er, "edge detection off")
    return {1: "interrupt off", 2: "interrupt off", 5: "armed for a release edge", 6: "armed for a press edge"}.get(r, "edge detection off")


def main():
    print("== 1. the lifted flag follows sample[1] (Lift_Stat), every callback")
    for desc, kw in (("lifted sample, flag 0", dict(lift=1)), ("landed sample, flag 1", dict(lift=0, start_flag=1)), ("landed sample, flag 0", dict(lift=0)),
                     ("lifted, state byte 8", dict(lift=1, mode=1)), ("lifted, conn byte 0", dict(lift=1, conn=0)), ("lifted, profile +0x19 = 0", dict(lift=1, defer19=0))):
        f, h, fa = lift_trial(**kw)
        print(f"  {desc:28s} flag after = {f}   calls {h}   {'FAULT ' + str(fa[0]) if fa else ''}")
    print("\n== 2. the stock engine with the landing lockout (28 ms from t = 0) against without")
    stock, eager = (0, 5, 2, 20, 20, 0, 0), (0, 0, 5, 20, 20, 0, 0)         # AA96[1..4]: pre, post, press lockout, release lockout (the factory; pre 0)
    cases = {"slam pulse 3 ms (press 1.0, release 4.0)": [(1.0, 0), (4.0, 1)],
             "bounce burst in the first 10 ms": [(1.0, 0), (1.4, 1), (2.0, 0), (2.5, 1), (6.0, 0), (6.3, 1)],
             "held press 10..60 ms (spans the lockout end)": [(10.0, 0), (60.0, 1)],
             "real click 40..90 ms (after the lockout)": [(40.0, 0), (90.0, 1)],
             "press 5..27 ms, released inside the lockout": [(5.0, 0), (27.0, 1)]}
    for name, aa in (("factory times (pre 5, post 2, locks 20 / 20)", stock), ("pre 0 (press at the first edge)", eager)):
        print(" ", name)
        for c, ed in cases.items():
            print(f"    {c:48s} landing lockout: {engine(ed, aa)}   without: {engine(ed, aa, landing_at=None)}")
    print("\n== 3. a button already held down when the mouse lands at t = 0 (pressed at -30 ms), released at 10 ms, inside the lockout")
    for name, aa in (("factory", stock), ("pre 0", eager)):
        ed = [(-30.0, 0), (10.0, 1)]
        print(f"    {name:8s} landing lockout: {engine(ed, aa)}   without: {engine(ed, aa, landing_at=None)}")
    print("    a click released inside the window is reported only when the window ends: stock behaviour, not something a module may add to")
    print("\n== 4. Speed Click's work handler against the stock one (every timer result 0..7, pin level, edge result 0..6)")
    diff = 0
    for r in range(8):
        for level in (0, 1):
            for er in range(7):
                sc, io = work_handler(SC_HANDLER, r, level, er)
                st, _ = work_handler(ST_HANDLER, r, level, er)
                diff += sc != st
    print(f"    112 cases, {diff} with different timer / edge handler calls (0: Speed Click makes the stock engine's decisions; it adds only the GPIOTE arming)")
    print("\n== 5. the end of a landing lockout (28 ms) with Speed Click: the real timer handler's result and what Speed Click then leaves on the channel")
    for name, aa in (("factory", stock), ("pre 0", eager)):
        for desc, edges, level in (("at rest through the window", [], 1), ("slam pulse inside, at rest at the end", [(1.0, 0), (4.0, 1)], 1), ("pressed at 10, held at the end", [(10.0, 0)], 0)):
            b = dp.ButtonSim(IMG, aa96=aa, panel=aa[1])
            b.e.uc.mem_write(dp.A977 + 0xA, b"\x01")
            for t, lv in edges:
                b.now = t
                b.call(dp.EDGE_FN, lv)
            b.timer, b.now = None, 28.0
            r = b.call(dp.TIMER_FN, level)
            er = b.call(dp.EDGE_FN, level) if (r, level) in ((3, 1), (4, 0)) else None
            print(f"    {name:8s} {desc:40s} timer -> {r}, edge -> {er}: {speed_arming(r, level, er)}; reports {b.out}")

if __name__ == "__main__":
    main()
