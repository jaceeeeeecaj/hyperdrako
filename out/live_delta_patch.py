#!/usr/bin/env python3
"""live_delta_patch.py -- every radio frame carries all the motion not yet sent, as of the moment the frame is built (modbuild module `live-delta`).

    live_delta_patch.py show                                     # the edits
    live_delta_patch.py check STOCK.hex PATCHED.hex [--mutations]

Why (out/analysis/sensor_paced.md, check 1): stock puts one entry into radio queue 2 (8 deep) per sensor read with motion, and the frame builder pops one entry
per frame, so more than one read per report builds a backlog and each frame carries motion several reads old. Sensor-paced reads (several per report) need the
frame to take whatever has been summed since the last frame instead. Same idea as `abs` (out/abs_patch.py), but the frames carry deltas, so the receiver is
stock (header 2) and nothing changes for a dropout or a resend: a frame, once built, is resent as built, exactly as in stock.

How (V = read in the stock code; same-size edits in place, no call out):
  1. The stock sums 0x2300A94E (x) / 0x2300A94C (y) only grow on the radio path (abs's edits 1 and 4, reused): the clear after a send that went through is a nop,
     and plugging the cable in zeroes them (the wired branch reports the sums as deltas; unplugging resets the mouse).
  2. Queue 2 holds at most one entry, a token "a motion frame is due" (abs's send test, reused): sent when the sample moved and queue 2 is empty.
  3. BASE (STATS + 144, u32: y low, x high, a copy of the sums word) = what the frames have carried so far. The frame builder 0x0E088A20 (RAM code, in the
     priority-0 slot interrupt) reads the sums word once, puts (sums - BASE) per half into the frame (x at +4, y at +6, header 2 as stock) and sets BASE = sums.
     The callback writes the sums, the builder writes BASE: one writer each, so no interleaving can count motion twice or lose it. A builder that runs between
     the callback's x and y updates sends the new x now and that y in the next frame. A button or wheel frame (no token) carries the pending motion too.
     The flags code before it is rewritten into fewer instructions (same flags byte, checked against stock; wheel 0 goes straight to the store) to make
     room: frame build -1 instruction on both the wheel-0 and the wheel path.
  4. Link searching (state 7): stock drops the motion by zeroing the sums; here BASE = sums (the same drop, without breaking the difference).
       0x0E07062C  movs r3, #0 / ldr r0 / strh r3, [r7] / strh r3, [r6]  ->  ldr r3, [r7] / ldr r0 (unchanged) / str.w r3, [r7, #BASE - sums]

BASE: STATS + 144..147 (radio queue 2's unused entries; no module uses 144..147: eager-wake 136..137, probe 140..143, rlock 148..183, plock 176..190; .bss, 0 at
power-up like the sums). Excludes `abs` (the same sites). Costs on the wireless path: motion send -5, frame build -1, slot end +0.
"""
import argparse
import os
import random
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, ROOT, os.path.join(ROOT, "work")]
import abs_patch as ab  # noqa: E402
import stats_patch as sp  # noqa: E402

IMAGE_BASE, RUN = ab.IMAGE_BASE, ab.RUN
SUM_Y, SUM_X = ab.SUM_Y, ab.SUM_X
BASE_OFF = 144
BASE = sp.STATS + BASE_OFF                                                     # 0x2300B838
B1F9 = 0x2300B1F9
LIT_B1F9 = 0x0E088B48                                                         # the builder's literal pool word holding 0x2300B1F9
STATE7, STATE7_OLD = 0x0E07062C, bytes.fromhex("0023" "6948" "3b80" "3380")  # movs r3, #0; ldr r0, [pc, #0x1a4]; strh r3, [r7]; strh r3, [r6]
JOIN = None                                                                    # set by build_lines: the wheel-0 path's target
BROKEN = ("clear", "token", "state7", "base", "half", "header", "wheel", "plug")
COST = "motion send -5, frame build -1, slot end +0; 4 bytes of RAM (STATS + 144); stock receiver (header 2)"


def build_lines(broken=None):
    """The rewritten run BUILD..BUILD_END (r1 = the wheel byte, r2 = the flag bits, r4 = the frame). Returns (lines, index of the line the wheel-0 test jumps
    to: the flags store). Stock's flags byte: (r2 & 0x1f) | (w >= 0) << 5 | (|w| & 3) << 6 for a wheel byte w != 0, and r2 & 0x1f for w = 0 (V, 0x0E088ACA..AF4)."""
    flags = ["and r2, r2, #0x1f", "cbz r1, J", "mov r3, r1", "lsls r0, r1, #24", "ite mi; rsbmi r3, r3, #0; orrpl r2, r2, #0x20", "lsls r3, r3, #30",
             "orr.w r2, r2, r3, lsr #24"]
    tail = ["strb r2, [r4, #3]", "movs r3, #7", "strb r3, [r4]", "LIT", f"subw r5, r3, #{B1F9 - SUM_Y:#x}", "ldr r6, [r5]", f"ldr.w r1, [r5, #{BASE - SUM_Y:#x}]"]
    tail += [] if broken == "base" else [f"str.w r6, [r5, #{BASE - SUM_Y:#x}]"]
    tail += ["subs r7, r6, r1"] + (["lsrs r0, r7, #16"] if broken == "half" else ["lsrs r0, r6, #16", "sub.w r0, r0, r1, lsr #16"])
    tail += ["strh r0, [r4, #4]", "strh r7, [r4, #6]", "movs r0, #2", "movs r2, #1", "strb r2, [r3]", "strb r0, [r3, #1]"]
    tail += ["movs r0, #0xa", "strb r0, [r4, #2]", "movs r0, #2"] if broken == "header" else ["strb r0, [r4, #2]"]
    tail += ["b #0xe088a56"]
    return flags + tail, len(flags) + (1 if broken == "wheel" else 0)


def _assemble_build(broken=None):
    """-> (bytes, the flags store's address). Two passes: the wheel-0 test (cbz, forward) needs the address of the line it jumps to."""
    lines, j = build_lines(broken)
    join_at = ab.BUILD + 0x40
    for _ in range(2):
        out, addr, at = b"", ab.BUILD, None
        for k, ln in enumerate(lines):
            if k == j:
                at = addr
            if ln == "LIT":
                ln = f"ldr r3, [pc, #{LIT_B1F9 - ((addr + 4) & ~3):#x}]"
            ln = ln.replace("cbz r1, J", f"cbz r1, #{join_at:#x}")
            b_ = sp.assemble(ln.split("; "), addr)
            out += b_
            addr += len(b_)
        join_at = at
    pad = ab.BUILD_END - ab.BUILD - len(out)
    if pad < 0 or pad % 2:
        sys.exit(f"live-delta: the builder run does not fit ({len(out)} of {ab.BUILD_END - ab.BUILD} bytes)")
    out += sp.assemble(["nop"] * (pad // 2), addr)
    return out, join_at


def edits(stock, broken=None):
    """[(address, old, new, fn, reason, data)] in modbuild's form."""
    old = lambda a, n: bytes(stock[a - IMAGE_BASE:a - IMAGE_BASE + n])
    for a, o in ((ab.SEND_TEST, ab.SEND_TEST_OLD), (ab.SEND_OK, ab.SEND_OK_OLD), (STATE7, STATE7_OLD), (ab.BUILD, ab.BUILD_OLD), (ab.WHEEL0, ab.WHEEL0_OLD),
                 (ab.WIRED, ab.WIRED_OLD), (ab.PLUG_SITE, ab.PLUG_OLD)):
        if old(a, len(o)) != o:
            sys.exit(f"live-delta: site {a:#x} is not stock")
    if old(LIT_B1F9, 4) != struct.pack("<I", B1F9) or old(ab.SUM_LIT, 4) != struct.pack("<I", SUM_Y):
        sys.exit("live-delta: literal pool is not stock")
    by_fn = {e[3]: e for e in ab.edits(stock, {"token": "token", "clear": "clear", "plug": "plug"}.get(broken))}
    E = [by_fn["ABS:send_test"]]
    if broken != "clear":
        E.append(by_fn["ABS:no_clear"])
    if broken != "state7":
        s7 = sp.assemble(["ldr r3, [r7]"], STATE7) + STATE7_OLD[2:4] + sp.assemble([f"str.w r3, [r7, #{BASE - SUM_Y:#x}]"], STATE7 + 4)
        assert len(s7) == len(STATE7_OLD), s7.hex()
        E.append((STATE7, STATE7_OLD, s7, "LIVE:state7", "link searching: the motion is dropped by BASE = sums (stock zeroed the sums)", False))
    b, join_at = _assemble_build(broken)
    E.append((ab.BUILD, ab.BUILD_OLD, b, "LIVE:frame", "frame builder: the frame carries sums - BASE (per half), BASE = sums; flags code compacted", False))
    w0 = sp.assemble([f"b #{join_at:#x}"], ab.WHEEL0)
    E.append((ab.WHEEL0, ab.WHEEL0_OLD, w0, "LIVE:wheel0", "frame builder: stock's wheel-0 detour (no longer reached: the new test jumps to the store) follows it", False))
    E.append(by_fn["ABS:wired"])
    if broken != "plug":
        E.append(by_fn["ABS:plug"])
    return [(a, o, n, f.replace("ABS:", "LIVE:"), w, d) for a, o, n, f, w, d in E]


def apply(stock, broken=None):
    img = bytearray(stock)
    for a, o, n, *_ in edits(stock, broken):
        img[a - IMAGE_BASE:a - IMAGE_BASE + len(n)] = n
    return bytes(img)


def merge(img, mut, stock):
    out = bytearray(img)
    for a, o, n, *_ in edits(stock):
        out[a - IMAGE_BASE:a - IMAGE_BASE + len(n)] = mut[a - IMAGE_BASE:a - IMAGE_BASE + len(n)]
    return bytes(out)


# ------------------------------------------------------------------------------------------------ checks on the real code
COVER = {}


def _base(m):
    return struct.unpack("<HH", m.r(BASE, 4))[::-1]                         # (x, y)


def check_callback(stock, img, F, rng, n=500):
    """The motion callback, patched against stock. Radio: the sample is added to the sums, which are never cleared; a token is sent exactly when the sample moved
    and queue 2 is empty; state 7: the sums are kept and BASE = the new sums (stock: sums = 0). The calls equal stock's in a stock run that makes the same send
    decision. RAM equal to stock's apart from the sums and BASE. Wired: equal to stock."""
    k = 0
    for _ in range(n):
        transport = rng.choice((1, 1, 1, 0))
        state = rng.choice((8, 8, 6, 7))
        flag = rng.choice((0, 1, 1, 1, 0x80))
        dx, dy = rng.choice((0, 1, -1, rng.randrange(-32768, 32768))), rng.randrange(-3000, 3000)
        sx, sy = rng.getrandbits(16), rng.getrandbits(16)
        bx, by = rng.getrandbits(16), rng.getrandbits(16)
        qempty = rng.choice((0, 1, 1))
        send_ret = rng.choice((1, 1, 0, 6))
        ev = rng.choice((0, 0, 0, 0x20))
        inj = (rng.getrandbits(16), rng.getrandbits(16))
        sample = bytes([flag, 0]) + struct.pack("<hh", dx, dy)
        nx, ny = (sx + (dx if flag else 0)) & 0xFFFF, (sy + (dy if flag else 0)) & 0xFFFF
        token = transport == 1 and state != 7 and flag and qempty
        ssx, ssy = sx, sy
        if transport == 1 and state != 7:
            if token and (nx, ny) == (0, 0):
                ssx = (sx + 1) & 0xFFFF
            elif not token:
                ssx, ssy = (-dx if flag else 0) & 0xFFFF, (-dy if flag else 0) & 0xFFFF
        runs = []
        for im, (ax, ay) in ((stock, (ssx, ssy)), (img, (sx, sy))):
            m = ab._callback_env(im, transport, state, send_ret, ev)
            m.w(0x23020000, sample)
            m.w(SUM_Y, struct.pack("<HH", ay, ax))
            m.w(BASE, struct.pack("<HH", by, bx))
            m.w(0x2300A944, struct.pack("<HH", inj[1], inj[0]))
            m.w(ab.Q2_EMPTY, [qempty])
            m.run(ab.MOTION_CB, {"r0": 0x23020000})
            runs.append(m)
        s, p = runs
        k += 1
        tag = f"transport {transport} state {state} flag {flag} d {dx},{dy} sums {sx:04x},{sy:04x} q2 empty {qempty} send {send_ret} ev {ev:#x}"
        if p.fault or s.fault:
            F(f"live-delta callback {tag}: fault {p.fault or s.fault}")
            continue
        if [c[0] for c in s.calls] != [c[0] for c in p.calls]:
            F(f"live-delta callback {tag}: calls {[hex(c[0]) for c in p.calls]}, stock {[hex(c[0]) for c in s.calls]}")
            continue
        if transport != 1:
            if s.data() != p.data():
                F(f"live-delta callback {tag}: wired RAM differs from stock")
            continue
        sent = ab.SEND in [c[0] for c in p.calls]
        key = "state 7" if state == 7 else "token sent" if sent else "no token (queue busy)" if flag and qempty == 0 else "no token"
        COVER[key] = COVER.get(key, 0) + 1
        if sent != bool(token):
            F(f"live-delta callback {tag}: token sent {sent}, want {bool(token)}")
        wx, wy = nx, ny
        if token and ev & 0x20:
            wx, wy = (wx + inj[0]) & 0xFFFF, (wy + inj[1]) & 0xFFFF
        if p.sums() != (wx, wy):
            F(f"live-delta callback {tag}: sums {p.sums()}, want {(wx, wy)}")
        if _base(p) != ((wx, wy) if state == 7 else (bx, by)):
            F(f"live-delta callback {tag}: BASE {_base(p)}, want {(wx, wy) if state == 7 else (bx, by)}")
        a_, b_ = s.data(), p.data()
        for buf in (a_, b_):
            buf[SUM_Y - 0x23000000:SUM_Y - 0x23000000 + 4] = bytes(4)
            buf[BASE - 0x23000000:BASE - 0x23000000 + 4] = bytes(4)
        if a_ != b_:
            d = next(i for i in range(len(a_)) if a_[i] != b_[i])
            F(f"live-delta callback {tag}: RAM differs from stock at {0x23000000 + d:#x}")
    return k


def check_builder(stock, img, F, rng, n=800):
    """The real frame builder (RAM copy, real queue code), patched against stock: the same return value and the same RAM, except that a frame of length 7
    with header 2 (motion, button or wheel) carries sums - BASE per half, and BASE = the sums afterwards; every other outcome leaves BASE alone."""
    k = 0
    for _ in range(n):
        st = {0x2300B1F8: rng.choice((0, 0, 0, 1)), 0x2300B1FA: rng.choice((0, 0, 0, 2)), 0x2300B1F7: rng.choice((0, 0, 1)), 0x2300B1FB: rng.choice((0, 1)),
              0x2300B20B: rng.choice((0, 0, 1)), 0x2300B20D: rng.getrandbits(5), 0x2300B20C: rng.choice((0, 0, 1, 0x81, 0xFF, 0x7F, 0x80, rng.getrandbits(8)))}
        qs = [rng.random() < 0.4, rng.random() < 0.4, rng.random() < 0.7]
        ent = [bytes([rng.getrandbits(8)]), bytes([rng.choice((0, 1, 0x7F, 0x80, 0xFE, rng.getrandbits(8)))]), bytes(rng.getrandbits(8) for _ in range(4))]
        sx, sy, bx, by = (rng.getrandbits(16) for _ in range(4))
        if rng.random() < 0.2:
            bx, by = sx, sy                                         # nothing pending
        frame0 = bytes(rng.getrandbits(8) for _ in range(16))
        out = []
        for im in (stock, img):
            m = ab.Mouse(im)
            m.stubs[0x0E08937C + RUN] = 0
            ab._queue_setup(m)
            for q in range(3):
                if qs[q]:
                    ab._put(m, q, ent[q])
            for a, v in st.items():
                m.w(a, [v])
            m.w(SUM_Y, struct.pack("<HH", sy, sx))
            m.w(BASE, struct.pack("<HH", by, bx))
            m.w(ab.FRAME, frame0)
            r0 = m.run(ab.BUILDER + RUN, {"r0": ab.FRAME})
            out.append((r0, m, bytes(m.data())))
        (r_s, ms, ram_s), (r_p, mp, ram_p) = out
        k += 1
        tag = f"queues {qs} state {[hex(v) for v in st.values()]}"
        if ms.fault or mp.fault:
            F(f"live-delta builder {tag}: fault {ms.fault or mp.fault}")
            continue
        want = bytearray(ram_s)
        fs = ab.FRAME - 0x23000000
        motion = r_s == 1 and ram_s[fs] == 7 and ram_s[fs + 2] == 2
        kind = ("motion, wheel 0" if not st[0x2300B20C] or not qs[1] else "motion, wheel") if motion else "keep-alive" if r_s == 1 and ram_s[fs + 2] == 0xA9 else "fragment" if r_s == 1 else "none"
        COVER[kind] = COVER.get(kind, 0) + 1
        bo = BASE - 0x23000000
        if motion:
            want[fs + 4:fs + 8] = struct.pack("<HH", (sx - bx) & 0xFFFF, (sy - by) & 0xFFFF)
            want[bo:bo + 4] = struct.pack("<HH", sy, sx)
        if r_p != r_s or bytes(want) != ram_p:
            d = next((i for i in range(len(want)) if want[i] != ram_p[i]), None)
            F(f"live-delta builder {tag}: return {r_p} (stock {r_s}), RAM differs at {(0x23000000 + d) if d is not None else 0:#x}, "
              f"frame {ram_p[fs:fs + 8].hex()} stock {ram_s[fs:fs + 8].hex()}")
    return k


def check_plug(stock, img, F):
    """abs's plug check (the same two edits): the switch to wired zeroes the sums before the first wired report."""
    return ab.check_plug(stock, img, lambda s: F("live-delta: " + s))


def _sim(img, rng, steps, preempt, F, tag):
    """The real patched callback and the real patched builder on one timeline. preempt: the builder also runs at a random instruction INSIDE a callback run
    (the slot interrupt landing in the middle of it). Returns (moved total, carried total, dropped total, the deepest queue 2)."""
    import unicorn.arm_const as C
    m = ab._callback_env(img, 1, 8)
    del m.stubs[ab.SEND]
    m.stubs[0x0E08937C + RUN] = 0
    m.w(0x2300B20E, [1, 1])
    ab._queue_setup(m)
    moved, carried, dropped, maxq = [0, 0], [0, 0], [0, 0], 0
    state = [8]
    m.stubs[ab.LINK_STATE] = 8
    m.effect[ab.LINK_STATE] = lambda uc: state[0]

    def build():
        m.w(ab.FRAME, bytes(16))
        if m.run(ab.BUILDER + RUN, {"r0": ab.FRAME}) == 1:
            fr = m.r(ab.FRAME, 8)
            if fr[0] == 7 and fr[2] == 2:
                fx, fy = struct.unpack_from("<hh", fr, 4)
                carried[0] += fx
                carried[1] += fy
    for step in range(steps):
        if rng.random() < 0.02:
            state[0] = 7 if state[0] == 8 else 8
        moving = rng.random() < 0.8
        dx, dy = (rng.randrange(-400, 400), rng.randrange(-400, 400)) if moving else (0, 0)
        m.w(0x23020000, bytes([1 if moving else 0, 0]) + struct.pack("<hh", dx, dy))
        if moving:
            (dropped if state[0] == 7 else moved)[0] += dx
            (dropped if state[0] == 7 else moved)[1] += dy
        if preempt and state[0] != 7 and rng.random() < 0.5:          # (link searching: check_race covers the builder inside that path)
            stop_at = [rng.randrange(1, 60)]
            seen = [0]

            def tick(uc, a, size, _):
                seen[0] += 1
                if seen[0] == stop_at[0]:
                    uc.emu_stop()
            h = m.uc.hook_add(__import__("unicorn").UC_HOOK_CODE, tick)
            m.run(ab.MOTION_CB, {"r0": 0x23020000})
            m.uc.hook_del(h)
            if m.fault:
                F(f"live-delta {tag} step {step}: callback fault {m.fault}")
                return None
            pc = m.uc.reg_read(C.UC_ARM_REG_PC)
            if pc != 0x23038000 and not (pc & ~1) in m.ends:
                ctx = m.uc.context_save()
                sp_ = m.uc.reg_read(C.UC_ARM_REG_SP)
                m.w(ab.FRAME, bytes(16))
                m.uc.reg_write(C.UC_ARM_REG_R0, ab.FRAME)
                m.uc.reg_write(C.UC_ARM_REG_SP, sp_ - 0x400)
                m.uc.reg_write(C.UC_ARM_REG_LR, 0x23038001)
                m.uc.emu_start((ab.BUILDER + RUN) | 1, 0x23038000, count=50000)
                if m.uc.reg_read(C.UC_ARM_REG_R0) == 1:
                    fr = m.r(ab.FRAME, 8)
                    if fr[0] == 7 and fr[2] == 2:
                        fx, fy = struct.unpack_from("<hh", fr, 4)
                        carried[0] += fx
                        carried[1] += fy
                COVER["builder inside the callback"] = COVER.get("builder inside the callback", 0) + 1
                m.uc.context_restore(ctx)
                try:
                    m.uc.emu_start(pc | 1, 0x23038000, count=50000)
                except Exception as x:  # noqa: BLE001
                    F(f"live-delta {tag} step {step}: resumed callback fault {x!r}")
                    return None
        else:
            m.run(ab.MOTION_CB, {"r0": 0x23020000})
        if m.fault:
            F(f"live-delta {tag} step {step}: callback fault {m.fault}")
            return None
        q2 = m.r(ab.Q_BASE + 2 * ab.Q_STRIDE, 4)
        maxq = max(maxq, 0 if q2[1] else ((q2[2] - q2[3]) % 8 or 8))
        if rng.random() < 0.3:
            ab._put(m, 0, bytes([rng.getrandbits(5)]))              # a button frame
        if state[0] != 7:
            build()
    state[0] = 8
    for _ in range(3):
        build()
    return moved, carried, dropped, maxq


def check_e2e(img, F, rng, scenarios=30):
    """Conservation on the real code: the deltas of all frames built add up to the motion moved outside link searching, with the builder also landing at
    random instructions inside callback runs; queue 2 never holds more than one entry; once the movement stops nothing is left pending."""
    k = 0
    for sc in range(scenarios):
        for preempt in (False, True):
            r = _sim(img, rng, rng.randrange(60, 250), preempt, F, f"scenario {sc} preempt {preempt}")
            if r is None:
                continue
            moved, carried, dropped, maxq = r
            k += 1
            if [c & 0xFFFF for c in carried] != [c & 0xFFFF for c in moved]:
                F(f"live-delta e2e scenario {sc} (preempt {preempt}): frames carried {carried}, moved {moved} (dropped while searching {dropped})")
            if maxq > 1:
                F(f"live-delta e2e scenario {sc}: queue 2 held {maxq} entries")
    return k


def _race_one(img, sums, base, d, qempty, state, stop):
    """One callback run with the builder run once at its `stop`-th instruction (0: no builder). -> (carried, pending after, base after, ran)."""
    import unicorn
    import unicorn.arm_const as C
    m = ab._callback_env(img, 1, state)
    del m.stubs[ab.SEND]
    m.stubs[0x0E08937C + RUN] = 0
    m.w(0x2300B20E, [1, 1])
    ab._queue_setup(m)
    if not qempty:
        ab._put(m, 2, bytes(4))
    m.w(SUM_Y, struct.pack("<HH", sums[1], sums[0]))
    m.w(BASE, struct.pack("<HH", base[1], base[0]))
    m.w(0x23020000, bytes([1, 0]) + struct.pack("<hh", *d))
    seen = [0]

    def tick(uc, a, size, _):
        seen[0] += 1
        if seen[0] == stop:
            uc.emu_stop()
    h = m.uc.hook_add(unicorn.UC_HOOK_CODE, tick) if stop else None
    m.run(ab.MOTION_CB, {"r0": 0x23020000})
    if h is not None:
        m.uc.hook_del(h)
    carried, ran = (0, 0), False
    pc = m.uc.reg_read(C.UC_ARM_REG_PC)
    if stop and not m.fault and pc != 0x23038000 and (pc & ~1) not in m.ends:
        ran = True
        ctx = m.uc.context_save()
        m.w(ab.FRAME, bytes(16))
        m.uc.reg_write(C.UC_ARM_REG_R0, ab.FRAME)
        m.uc.reg_write(C.UC_ARM_REG_SP, m.uc.reg_read(C.UC_ARM_REG_SP) - 0x400)
        m.uc.reg_write(C.UC_ARM_REG_LR, 0x23038001)
        m.uc.emu_start((ab.BUILDER + RUN) | 1, 0x23038000, count=50000)
        if m.uc.reg_read(C.UC_ARM_REG_R0) == 1:
            fr = m.r(ab.FRAME, 8)
            if fr[0] == 7 and fr[2] == 2:
                carried = struct.unpack_from("<HH", fr, 4)
        m.uc.context_restore(ctx)
        m.uc.emu_start(pc | 1, 0x23038000, count=50000)
    s_, b_ = m.sums(), _base(m)
    return carried, ((s_[0] - b_[0]) & 0xFFFF, (s_[1] - b_[1]) & 0xFFFF), ran, m.fault


def check_race(img, F, rng, cases=12):
    """The builder (the priority-0 slot interrupt) landing at EVERY instruction of a callback run, on the real code. Link up: what the frame carried plus what is
    still pending equals what was pending plus the sample, whatever the landing point. Link searching: nothing is left pending, and the frame carried either
    nothing, or per axis the old pending motion (it landed before that axis's add) or that plus the sample (between the add and the drop)."""
    k = 0
    add = lambda a, b: ((a[0] + b[0]) & 0xFFFF, (a[1] + b[1]) & 0xFFFF)
    for _ in range(cases):
        for state in (8, 7):
            for qempty in (1, 0):
                sums, base = (rng.getrandbits(16), rng.getrandbits(16)), (rng.getrandbits(16), rng.getrandbits(16))
                d = (rng.randrange(-400, 400), rng.randrange(-400, 400))
                old = ((sums[0] - base[0]) & 0xFFFF, (sums[1] - base[1]) & 0xFFFF)
                stop = 1
                while True:
                    carried, pending, ran, fault = _race_one(img, sums, base, d, qempty, state, stop)
                    if fault:
                        F(f"live-delta race state {state} instruction {stop}: fault {fault}")
                        break
                    if not ran:
                        break
                    k += 1
                    COVER["builder at every callback instruction"] = COVER.get("builder at every callback instruction", 0) + 1
                    if state == 8 and add(carried, pending) != add(old, d):
                        F(f"live-delta race, link up, builder at instruction {stop}: carried {carried} + pending {pending} != pending before {old} + sample {d}")
                    ok7 = carried == (0, 0) or all(carried[i] in (old[i], add(old, d)[i]) for i in (0, 1))      # (x and y are added one after the other)
                    if state == 7 and (pending != (0, 0) or not ok7):
                        F(f"live-delta race, link searching, builder at instruction {stop}: carried {carried}, pending after {pending}")
                    stop += 1
    return k


def check_static(stock, img, F):
    """No branch in the builder or the callback lands inside a rewritten run (other than the join), and the instruction starts the ledger relies on are kept."""
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    cs = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
    join = _assemble_build()[1]
    n = 0
    for lo, hi, body, allowed in ((ab.BUILDER, 0x0E088B3C, (ab.BUILD + 2, ab.BUILD_END), {join}), (ab.MOTION_CB, 0x0E0707CA, (STATE7 + 2, STATE7 + 8), set())):
        for i in cs.disasm(bytes(img[lo - IMAGE_BASE:hi - IMAGE_BASE]), lo):
            if i.mnemonic.startswith(("b", "cb")) and i.op_str.startswith("#"):
                t = int(i.op_str.split("#")[-1], 16)
                n += 1
                if body[0] <= t < body[1] and not (body[0] - 2 <= i.address < body[1]) and t not in allowed:
                    F(f"live-delta: {i.address:#x} {i.mnemonic} lands inside the rewritten run at {t:#x}")
    pc = {i.address for i in cs.disasm(bytes(img[ab.BUILD - IMAGE_BASE:ab.BUILD_END - IMAGE_BASE]), ab.BUILD)}
    if join not in pc:
        F("live-delta: the wheel-0 join is not an instruction start")
    return n


NEED = {"motion, wheel 0": 50, "motion, wheel": 30, "keep-alive": 5, "fragment": 5, "none": 20, "token sent": 50, "no token (queue busy)": 20, "state 7": 50,
        "plug-in switch": 2, "builder inside the callback": 200, "builder at every callback instruction": 200}


def check(stock, img, F, verbose=True, scenarios=30):
    rng = random.Random(23)
    COVER.clear()
    ab.COVER.clear()
    n = {"static": check_static(stock, img, F), "callback": check_callback(stock, img, F, rng), "builder": check_builder(stock, img, F, rng),
         "plug": check_plug(stock, img, F), "race": check_race(img, F, rng, 12 if scenarios >= 30 else 3), "e2e": check_e2e(img, F, rng, scenarios)}
    COVER.update({k: v for k, v in ab.COVER.items() if k == "plug-in switch"})
    for k, v in NEED.items():
        if COVER.get(k, 0) < v:
            F(f"live-delta: the checks reached '{k}' {COVER.get(k, 0)} times (need {v})")
    if verbose:
        print("live-delta checks: " + ", ".join(f"{a} {b}" for a, b in n.items()))
        print("   paths: " + ", ".join(f"{a} {b}" for a, b in sorted(COVER.items())))
    return sum(n.values())


def main(argv=None):
    import ko1_flash
    ap_ = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap_.add_argument("cmd", choices=("show", "check"))
    ap_.add_argument("files", nargs="*")
    ap_.add_argument("--mutations", action="store_true")
    a = ap_.parse_args(argv)
    stock_path = os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex")
    if a.cmd == "show":
        stock = sp.load_image(a.files[0] if a.files else stock_path)
        from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
        cs = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
        for addr, old, new, fn, why, _ in edits(stock):
            print(f"{fn:16s} {addr:#x} ({len(new)} bytes): {why}")
            for i in cs.disasm(new, addr):
                print(f"    {i.address:08x}  {i.mnemonic} {i.op_str}")
        print("cost:", COST)
        return 0
    stock = sp.load_image(a.files[0])
    img = bytes(ko1_flash.load_hex(a.files[1])[1]) if len(a.files) > 1 else apply(stock)
    fails = []
    check(stock, img, fails.append)
    for f in fails[:25]:
        print("FAIL:", f)
    print("RESULT:", "PASS" if not fails else f"FAIL ({len(fails)})")
    if a.mutations and not fails:
        bad = 0
        for mut in BROKEN:
            f = []
            check(stock, merge(img, apply(stock, mut), stock), f.append, verbose=False, scenarios=6)
            print(f"mutation {mut:7s}: {len(f):4d} failures" + ("" if f else "   <- NOT CAUGHT") + (f"  ({f[0][:100]})" if f else ""))
            bad += not f
        return 1 if bad else 0
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
