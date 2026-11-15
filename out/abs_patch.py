#!/usr/bin/env python3
"""abs_patch.py -- absolute positions on the mouse as a modbuild module (`abs`): same-size edits in place, no call out, no new RAM, no setting.

    abs_patch.py show                                            # the edits
    abs_patch.py check  STOCK.hex PATCHED.hex [--mutations]       # the checks below on an image that carries the module (alone or with others)
    abs_patch.py dongle STOCK_DONGLE.hex [DONGLE.hex ...]         # review of the receiver side (RXABS family): link test + the reboot case

What the receiver needs is unchanged: RXABS (and every build on top of it: RXABSSOF, RXSERVO) turns a frame with header bit 3 into delta = total - baseline.
The mouse side is new. The legacy one (out/stats_patch.py WTOT/WSND/WHDR/WRTX) kept its own totals, tested a setting in four places and called out to MRAM from the
RAM slot-end code (+32 on the motion path, +16 at the slot end); ABSLITE (out/abs_lite_patch.py) was smaller but sent per-sample totals, so a backlog in the
radio queue aged every frame behind it, a refused last send waited for the next movement, button frames carried 0, 0 (the dongle needed a rule for it, which cost
the dongle's SOF fix and servo), and the cable switch jumped. Here (V = read in the stock code):

  1. The stock sums 0x2300A94E (x) / 0x2300A94C (y) ARE the totals: never cleared on the radio path.
       0x0E0706BC  `beq 0x0E070704` (to the clear after a send that went through) -> nop.                               motion send -4 instructions
       0x0E070630  state 7 (link searching): the two clears -> nops, so motion during a short outage is caught up.        +0
  2. Queue 2 (the radio's motion queue, 8 deep) holds at most one entry, a token: "a motion frame is due".
       0x0E070674  the send test `sums != 0` -> `sample moved && queue 2 empty` (ldrb [sample]; ldrb.w [r7 + 0xDF2]; muls: nonzero for any nonzero
                   motion byte; the decode writes 0 / 1).                                                                -1 instruction
       (0x2300B73E = queue 2's `empty` flag: 1 from the queue init, cleared by a put, set by the pop that empties it.)
     So the queue cannot build a backlog (stock and ABSLITE: once a resend has put one entry behind, every later frame is a slot old until a slot with no sample).
  3. Every frame the builder makes carries the LIVE totals, read once (one word, x and y together) at the moment the frame is built.
       0x0E088ACA..0x0E088B15 (frame builder 0x0E088A20, RAM code): the queue entry's dx / dy are no longer used; `ldr r6, [A94C]; ror #16; str [frame + 4]`,
       header 2 | 8. The three reloads of the wheel byte 0x2300B20C (only the builder, in the priority-0 slot interrupt, and code that cannot preempt it write it)
       are dropped to make room: same instruction count as stock for a motion frame, -3 for a wheel frame. 0x0E088B3A: the wheel-0 branch follows its target.
     A button or wheel frame (no motion queued) also carries the live totals, so the receiver needs no 0, 0 rule and every RXABS build works as it is.
     0x2300B1FA stays 2: the ACK handler compares it with 2 (`> 2` is a fragment).
  4. The cable: plugging it in switches the transport to wired (0x0E06E2C4); the wired branch reports the sums as deltas, so its first report would carry the
     radio totals. Unplugging it resets the mouse (0x0E06E376, SYSRESETREQ), so only plugging in needs handling.
       0x0E070728  the wired branch zeroes its 8-byte report with 8 strb -> 2 str (wired path -6), and the 10 bytes freed hold PLUG: sums = 0, then b.w 0x0E06E288.
       0x0E06E33A  `bl 0x0E06E288` (timer start, r0 = 10 ms, run on both switches to wired, under basepri) -> `bl PLUG`.            +3 instructions, once per plug-in

Costs on the wireless path: motion send -5, frame build +0, slot end (idle / resend) +0, read and SPI +0. No setting: the pair must be flashed together
(a stock or RXSOF-only receiver reads totals as movement).

Not handled (receiver side, see `dongle`): the receiver keeps its baseline across a mouse reset. The mouse's totals restart at 0 after any reset (power switch,
cable unplugged), so the first totals frame gives delta = new - old baseline: a jump unless a step of 16384 or more on an axis makes it resync. Same for the
legacy click build and ABSLITE. A fix belongs in the receiver (invalidate the baseline when the link drops); not built here.
"""
import argparse
import os
import random
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, ROOT, os.path.join(ROOT, "work")]
import stats_patch as sp  # noqa: E402

IMAGE_BASE = sp.IMAGE_BASE
BLOCK_FLASH, BLOCK_RAM, BLOCK_LEN = 0x0E086AB4, 0x23000C58, 0x2BCC          # the RAM-resident code block: RAM = flash + 0x14F7A1A4
RUN = BLOCK_RAM - BLOCK_FLASH
SUM_Y, SUM_X = 0x2300A94C, 0x2300A94E                                        # the stock sums, here the totals
Q_BASE, Q_STRIDE = 0x2300B4E9, 0x12A                                         # the radio's small queues: +0 full, +1 empty, +2 write, +3 read, +4 capacity, entries from +0xA (12 bytes)
Q2_EMPTY = Q_BASE + 2 * Q_STRIDE + 1                                         # 0x2300B73E
FRAME = 0x2300B174
MOTION_CB, SEND, MOTION_END, MOTION_END2 = 0x0E0705F8, 0x0E084EA0, 0x0E068B64, 0x0E068B9C
TRANSPORT, LINK_STATE, EV_GET, EV_CLR, ACTIVITY, WIRED_SEND = 0x0E06E448, 0x0E084E98, 0x0E07D932, 0x0E07D938, 0x0E06B964, 0x0E06C2F8
BUILDER = 0x0E088A20
QUEUE_INIT = 0x0E0725C0
TRANSPORT_FN, MSGQ_GET, WIRED_SWITCH, TIMER_START, AFTER_TIMER = 0x0E06E2C4, 0x0E07B0B4, 0x0E072150, 0x0E06E288, 0x0E06B85C
AE84, AE83 = 0x2300AE84, 0x2300AE83                                          # cable present (from the message), transport (1 radio, 0 wired, 4 other)

SEND_TEST, SEND_TEST_OLD = 0x0E070674, bytes.fromhex("34883b881c4324b2")    # ldrh r4, [r6]; ldrh r3, [r7]; orrs r4, r3; sxth r4, r4
SEND_OK, SEND_OK_OLD = 0x0E0706BC, bytes.fromhex("22d0")                     # beq 0x0E070704 (the clear)
STATE7, STATE7_OLD = 0x0E070630, bytes.fromhex("3b803380")                   # strh r3, [r7]; strh r3, [r6]
BUILD, BUILD_END = 0x0E088ACA, 0x0E088B16
BUILD_OLD = bytes.fromhex("01f0ff03" "99b3" "2978" "2b78" "c943" "13f0800f" "2b78" "c1f3c011" "18bf" "5b42" "03f00303" "02f01f02" "42ea4112" "42ea8313"
                          "e370" "0723" "0220" "0122" "2370" "104b" "bdf90650" "1870" "bdf90460" "0f4b" "a070" "a680" "e580" "1a70" "9fe7")
BUILD_HDR_RUN = 0x0E088B04                                                   # an instruction start on the motion-frame tail, stock and here (the ledger's must-reach address)
WHEEL0, WHEEL0_OLD = 0x0E088B3A, bytes.fromhex("d5e7")                       # b 0x0E088AE8 (the wheel-0 path joins the flags code)
WIRED, WIRED_OLD = 0x0E070728, bytes.fromhex("187058709870d870187158719871d871")   # strb r0, [r3, #0..7]
PLUG = 0x0E07072E
PLUG_SITE, PLUG_OLD = 0x0E06E33A, bytes.fromhex("fff7a5ff")                  # bl 0x0E06E288
SUM_LIT = 0x0E0707D0                                                         # the callback's literal 0x2300A94C
BROKEN = ("clear", "token", "state7", "header", "order", "wheel", "plug")
COST = "motion send -5, frame build +0 (wheel frame -3), wired sample -6; no setting, no RAM, no call out. Needs an RXABS-family receiver"


def build_lines(broken=None):
    hdr = [] if broken == "header" else ["adds r0, #8"]
    rot = [] if broken == "order" else ["ror.w r6, r6, #16"]
    L = ["and r3, r1, #0xff", "cbz r1, #0xe088b38", "mvns r1, r1", "tst.w r3, #0x80", "ubfx r1, r1, #7, #1", "it ne", "rsbne r3, r3, #0", "and r3, r3, #3",
         "and r2, r2, #0x1f", "orr.w r2, r2, r1, lsl #5", "orr.w r3, r2, r3, lsl #6", "strb r3, [r4, #3]",
         "movs r3, #7", "movs r0, #2", "movs r2, #1", "strb r3, [r4]",
         "ldr r3, [pc, #0x44]",                                    # =0x2300B1FA (the stock literal at 0x0E088B40)
         f"subw r5, r3, #{0x2300B1FA - SUM_Y:#x}",                  # r5 = 0x2300A94C (the wheel pointer is dead here)
         "strb r0, [r3]", "ldr r6, [r5]"] + hdr + rot + ["strb r0, [r4, #2]", "str r6, [r4, #4]", "strb r2, [r3, #-1]", "b #0xe088a56"]
    return L


def _asm(lines, addr):
    return sp.assemble(lines, addr)


def edits(stock, broken=None):
    """[(address, old, new, fn, reason, data)] in modbuild's form."""
    old = lambda a, n: bytes(stock[a - IMAGE_BASE:a - IMAGE_BASE + n])
    for a, o in ((SEND_TEST, SEND_TEST_OLD), (SEND_OK, SEND_OK_OLD), (STATE7, STATE7_OLD), (BUILD, BUILD_OLD), (WHEEL0, WHEEL0_OLD), (WIRED, WIRED_OLD), (PLUG_SITE, PLUG_OLD)):
        if old(a, len(o)) != o:
            sys.exit(f"abs: site {a:#x} is not stock")
    if old(SUM_LIT, 4) != struct.pack("<I", SUM_Y) or old(0x0E088B40, 4) != struct.pack("<I", 0x2300B1FA):
        sys.exit("abs: literal pool is not stock")
    E = []
    test = ["ldrb r4, [r5]", f"ldrb.w r3, [r7, #{Q2_EMPTY - SUM_Y:#x}]", "muls r4, r3"] if broken != "token" else ["ldrb r4, [r5]", "nop", "nop", "nop"]
    t = _asm(test, SEND_TEST)
    assert len(t) == len(SEND_TEST_OLD), t.hex()
    E.append((SEND_TEST, SEND_TEST_OLD, t, "ABS:send_test", "send a token when the sample moved and queue 2 is empty (instead of sums != 0)", False))
    if broken != "clear":
        E.append((SEND_OK, SEND_OK_OLD, _asm(["nop"], SEND_OK), "ABS:no_clear", "after a send: the sums are not cleared (they are the totals)", False))
    if broken != "state7":
        E.append((STATE7, STATE7_OLD, _asm(["nop", "nop"], STATE7), "ABS:state7", "link searching: the totals are kept", False))
    b = _asm(build_lines(broken), BUILD)
    b += _asm(["nop"] * ((BUILD_END - BUILD - len(b)) // 2), BUILD + len(b))
    assert len(b) == BUILD_END - BUILD, len(b)
    E.append((BUILD, BUILD_OLD, b, "ABS:frame", "frame builder: live totals (one word), header 0x0A; wheel byte reloads dropped", False))
    if broken != "wheel":
        E.append((WHEEL0, WHEEL0_OLD, _asm(["b #0xe088ae2"], WHEEL0), "ABS:wheel0", "frame builder: the wheel-0 path joins the moved flags code", False))
    w = _asm(["str r0, [r3]", "str r0, [r3, #4]", f"b #{WIRED + 16:#x}", f"ldr r1, [pc, #{SUM_LIT - ((PLUG + 4) & ~3):#x}]", "movs r2, #0", "str r2, [r1]", f"b.w #{TIMER_START:#x}"], WIRED)
    assert len(w) == 16 and WIRED + 6 == PLUG, w.hex()
    E.append((WIRED, WIRED_OLD, w, "ABS:wired", "wired report zeroed with two words; PLUG (sums = 0, then the timer start) in the bytes freed", False))
    if broken != "plug":
        E.append((PLUG_SITE, PLUG_OLD, _asm([f"bl #{PLUG:#x}"], PLUG_SITE), "ABS:plug", "switch to wired: through PLUG (the radio totals must not reach the first wired report)", False))
    return E


def apply(stock, broken=None):
    img = bytearray(stock)
    for a, o, n, *_ in edits(stock, broken):
        img[a - IMAGE_BASE:a - IMAGE_BASE + len(n)] = n
    return bytes(img)


# ------------------------------------------------------------------------------------------------ emulation
class Mouse:
    """The image in Unicorn with the RAM block at its run address (the slot-end code, the radio queues and the send thunk run from there, as on the chip).
    Calls to `stubs` are logged and return their value; reaching an `end` stops. Writes outside `allowed` while not in a stub are logged as stray."""

    def __init__(self, img):
        from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE
        self.uc = uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        uc.mem_map(IMAGE_BASE, (len(img) + 0xFFFF) & ~0xFFFF)
        uc.mem_write(IMAGE_BASE, bytes(img))
        uc.mem_map(0x23000000, 0x40000)
        uc.mem_map(0x50000000, 0x10000000)
        uc.mem_map(0xE0000000, 0x100000)
        uc.mem_write(BLOCK_RAM, bytes(img[BLOCK_FLASH - IMAGE_BASE:BLOCK_FLASH - IMAGE_BASE + BLOCK_LEN]))
        self.stubs, self.effect, self.ends, self.calls = {}, {}, set(), []
        uc.hook_add(UC_HOOK_CODE, self._code)

    def _code(self, uc, a, size, _):
        import unicorn.arm_const as C
        if a in self.ends:
            self.calls.append((a, uc.reg_read(C.UC_ARM_REG_R0)))
            uc.emu_stop()
        elif a in self.stubs:
            self.calls.append((a, uc.reg_read(C.UC_ARM_REG_R0)))
            r = self.effect[a](uc) if a in self.effect else None
            uc.reg_write(C.UC_ARM_REG_R0, self.stubs[a] if r is None else r)
            uc.reg_write(C.UC_ARM_REG_PC, uc.reg_read(C.UC_ARM_REG_LR))

    def run(self, entry, regs=None, count=50000):
        import unicorn.arm_const as C
        for r, v in (regs or {}).items():
            self.uc.reg_write(getattr(C, "UC_ARM_REG_" + r.upper()), v & 0xFFFFFFFF)
        self.uc.reg_write(C.UC_ARM_REG_SP, 0x23030000)
        self.uc.reg_write(C.UC_ARM_REG_LR, 0x23038001)
        self.uc.mem_write(0x23038000, b"\x00\xbf\x00\xbf")
        self.fault = None
        try:
            self.uc.emu_start(entry | 1, 0x23038000, count=count)
        except Exception as x:  # noqa: BLE001
            self.fault = repr(x)
        return self.uc.reg_read(C.UC_ARM_REG_R0)

    def w(self, a, b):
        self.uc.mem_write(a, bytes(b))

    def r(self, a, n):
        return bytes(self.uc.mem_read(a, n))

    def data(self):
        """RAM 0x23000000..0x2302F000 without the code block (the two images being compared carry different code there)."""
        b = bytearray(self.r(0x23000000, 0x2F000))
        b[BLOCK_RAM - 0x23000000:BLOCK_RAM - 0x23000000 + BLOCK_LEN] = bytes(BLOCK_LEN)
        return b

    def sums(self):
        return struct.unpack("<HH", self.r(SUM_Y, 4))[::-1]          # (x, y)


def _callback_env(img, transport, state, send_ret=1, events=0):
    m = Mouse(img)
    for a, v in ((TRANSPORT, transport), (LINK_STATE, state), (EV_CLR, 0), (ACTIVITY, 0), (WIRED_SEND, 1)):
        m.stubs[a] = v
    m.stubs[EV_GET] = 0
    m.effect[EV_GET] = lambda uc: events if uc.reg_read(__import__("unicorn.arm_const", fromlist=["x"]).UC_ARM_REG_R0) == 0x23009C74 else 0
    m.stubs[SEND] = send_ret
    m.ends |= {MOTION_END, MOTION_END2}
    return m


def check_callback(stock, img, F, rng, n=500):
    """The motion callback, patched against stock and against the model. Radio: the sums are totals (sample added when it moved, never cleared, in state 7 too);
    a token is sent exactly when the sample moved and queue 2 is empty; the calls equal stock's in a stock run that makes the same send decision (stock sends when
    sums != 0, so its sums are set to give that). Wired: everything equal to stock (the report zeroed by two words instead of eight bytes)."""
    k = 0
    for _ in range(n):
        transport = rng.choice((1, 1, 1, 0))
        state = rng.choice((8, 8, 6, 7))
        flag = rng.choice((0, 1, 1, 1, 0x80))
        dx, dy = rng.choice((0, 1, -1, rng.randrange(-32768, 32768))), rng.randrange(-3000, 3000)
        sx, sy = rng.getrandbits(16), rng.getrandbits(16)
        qempty = rng.choice((0, 1, 1))
        send_ret = rng.choice((1, 1, 0, 6))
        ev = rng.choice((0, 0, 0, 0x20))
        inj = (rng.getrandbits(16), rng.getrandbits(16))
        sample = bytes([flag, 0]) + struct.pack("<hh", dx, dy)
        nx, ny = (sx + (dx if flag else 0)) & 0xFFFF, (sy + (dy if flag else 0)) & 0xFFFF
        token = transport == 1 and state != 7 and flag and qempty
        ssx, ssy = sx, sy                                           # the stock run: the same send decision (stock sends when its new sums != 0)
        if transport == 1 and state != 7:
            if token and (nx, ny) == (0, 0):
                ssx = (sx + 1) & 0xFFFF
            elif not token:
                ssx, ssy = (-dx if flag else 0) & 0xFFFF, (-dy if flag else 0) & 0xFFFF
        runs = []
        for im, (ax, ay) in ((stock, (ssx, ssy)), (img, (sx, sy))):
            m = _callback_env(im, transport, state, send_ret, ev)
            m.w(0x23020000, sample)
            m.w(SUM_Y, struct.pack("<HH", ay, ax))
            m.w(0x2300A944, struct.pack("<HH", inj[1], inj[0]))
            m.w(Q2_EMPTY, [qempty])
            m.run(MOTION_CB, {"r0": 0x23020000})
            runs.append(m)
        s, p = runs
        k += 1
        tag = f"transport {transport} state {state} flag {flag} d {dx},{dy} sums {sx:04x},{sy:04x} q2 empty {qempty} send {send_ret} ev {ev:#x}"
        if p.fault or s.fault:
            F(f"abs callback {tag}: fault {p.fault or s.fault}")
            continue
        if [c[0] for c in s.calls] != [c[0] for c in p.calls]:
            F(f"abs callback {tag}: calls {[hex(c[0]) for c in p.calls]}, stock {[hex(c[0]) for c in s.calls]}")
            continue
        if transport != 1:
            if s.data() != p.data():
                F(f"abs callback {tag}: wired RAM differs from stock")
            continue
        sent = SEND in [c[0] for c in p.calls]
        key = "token sent" if sent else "no token (queue busy)" if flag and qempty == 0 and state != 7 else "no token"
        COVER[key] = COVER.get(key, 0) + 1
        if sent != bool(token):
            F(f"abs callback {tag}: token sent {sent}, want {bool(token)}")
        wx, wy = nx, ny
        if token and ev & 0x20:
            wx, wy = (wx + inj[0]) & 0xFFFF, (wy + inj[1]) & 0xFFFF
        if p.sums() != (wx, wy):
            F(f"abs callback {tag}: totals {p.sums()}, want {(wx, wy)}")
        # every other byte of RAM as the stock run left it (the sums and the stack excepted)
        a_, b_ = s.data(), p.data()
        for buf in (a_, b_):
            buf[SUM_Y - 0x23000000:SUM_Y - 0x23000000 + 4] = bytes(4)
        if a_ != b_:
            d = next(i for i in range(len(a_)) if a_[i] != b_[i])
            F(f"abs callback {tag}: RAM differs from stock at {0x23000000 + d:#x}")
    return k


def _queue_setup(m):
    for q in (0, 1, 2):
        m.run(QUEUE_INIT + RUN if BLOCK_FLASH <= QUEUE_INIT < BLOCK_FLASH + BLOCK_LEN else QUEUE_INIT, {"r0": q})


def _put(m, q, data):
    put = 0x0E0892B4 + RUN
    m.w(0x23021000, data)
    return m.run(put, {"r0": q, "r1": 0x23021000, "r2": len(data)})


def check_builder(stock, img, F, rng, n=600, cover=None):
    """The real frame builder 0x0E088A20 (from its RAM copy, with the real queue code), patched against stock, for random queue contents and state:
    the same return value and the same RAM, except that a motion frame (length 7, header 2 in stock) carries header 0x0A and the live totals (x, y) as of the build."""
    k = 0
    for _ in range(n):
        st = {0x2300B1F8: rng.choice((0, 0, 0, 1)), 0x2300B1FA: rng.choice((0, 0, 0, 2)), 0x2300B1F7: rng.choice((0, 0, 1)), 0x2300B1FB: rng.choice((0, 1)),
              0x2300B20B: rng.choice((0, 0, 1)), 0x2300B20D: rng.getrandbits(5), 0x2300B20C: rng.choice((0, 0, 1, 0x81, 0xFF, rng.getrandbits(8)))}
        qs = [rng.random() < 0.4, rng.random() < 0.4, rng.random() < 0.7]
        ent = [bytes([rng.getrandbits(8)]), bytes([rng.choice((0, 1, 0x7F, 0x80, 0xFE, rng.getrandbits(8)))]), bytes(rng.getrandbits(8) for _ in range(4))]
        tx, ty = rng.getrandbits(16), rng.getrandbits(16)
        frame0 = bytes(rng.getrandbits(8) for _ in range(16))
        out = []
        for im in (stock, img):
            m = Mouse(im)
            m.stubs[0x0E08937C + RUN] = 0                          # the fragment pop (status messages): not under test
            _queue_setup(m)
            for q in range(3):
                if qs[q]:
                    _put(m, q, ent[q])
            for a, v in st.items():
                m.w(a, [v])
            m.w(SUM_Y, struct.pack("<HH", ty, tx))
            m.w(FRAME, frame0)
            r0 = m.run(BUILDER + RUN, {"r0": FRAME})
            out.append((r0, m, bytes(m.data())))
        (r_s, ms, ram_s), (r_p, mp, ram_p) = out
        k += 1
        tag = f"queues {qs} state {[hex(v) for v in st.values()]}"
        if ms.fault or mp.fault:
            F(f"abs builder {tag}: fault {ms.fault or mp.fault}")
            continue
        want = bytearray(ram_s)
        fs = FRAME - 0x23000000
        motion = r_s == 1 and ram_s[fs] == 7 and ram_s[fs + 2] == 2
        kind = ("motion, wheel 0" if not st[0x2300B20C] or not qs[1] else "motion, wheel") if motion else "keep-alive" if r_s == 1 and ram_s[fs + 2] == 0xA9 else "fragment" if r_s == 1 else "none"
        COVER[kind] = COVER.get(kind, 0) + 1
        if motion:
            want[fs + 2] = 0x0A
            want[fs + 4:fs + 8] = struct.pack("<HH", tx, ty)
        if r_p != r_s or bytes(want) != ram_p:
            d = next((i for i in range(len(want)) if want[i] != ram_p[i]), None)
            F(f"abs builder {tag}: return {r_p} (stock {r_s}), RAM differs at {(0x23000000 + d) if d is not None else 0:#x}, "
              f"frame {ram_p[fs:fs + 8].hex()} stock {ram_s[fs:fs + 8].hex()}")
    return k


def check_plug(stock, img, F):
    """The transport thread 0x0E06E2C4 on its real code: a 'cable present' message while on radio (and while on transport 4) must zero the sums before the
    first wired report and start the timer with r0 = 10 as stock; with the cable absent and transport radio nothing changes. Then the wired branch of the
    callback reports the sample alone."""
    import unicorn.arm_const as C
    k = 0
    for tr, present in ((1, 1), (4, 1), (1, 0), (0, 1)):
        for im in (stock, img):
            m = Mouse(im)
            cnt = [0]

            def get(uc, present=present, cnt=cnt):
                cnt[0] += 1
                if cnt[0] > 1:
                    uc.emu_stop()
                    return 0
                r1 = uc.reg_read(C.UC_ARM_REG_R1)
                uc.mem_write(r1, struct.pack("<III", 2, present, 0))
                return 0
            m.stubs[MSGQ_GET] = 0
            m.effect[MSGQ_GET] = get
            for a in (WIRED_SWITCH, TIMER_START, AFTER_TIMER, 0x0E072150):
                m.stubs[a] = 0
            m.w(AE83, [tr])
            m.w(SUM_Y, struct.pack("<HH", 0x1234, 0x8765))
            m.run(TRANSPORT_FN, count=5000)
            got = (m.r(AE83, 1)[0], m.sums(), [c[0] for c in m.calls], [c[1] for c in m.calls if c[0] == TIMER_START])
            if im is stock:
                ref = got
                continue
            k += 1
            to_wired = present and tr in (1, 4)
            if to_wired and TIMER_START in got[2]:
                COVER["plug-in switch"] = COVER.get("plug-in switch", 0) + 1
            if m.fault:
                F(f"abs plug transport {tr} cable {present}: fault {m.fault}")
            if got[0] != ref[0] or got[2] != ref[2] or got[3] != ref[3]:
                F(f"abs plug transport {tr} cable {present}: transport {got[0]} calls {[hex(c) for c in got[2]]} timer r0 {got[3]}, stock {ref[0]} {[hex(c) for c in ref[2]]} {ref[3]}")
            if got[1] != ((0, 0) if to_wired else (0x8765, 0x1234)):
                F(f"abs plug transport {tr} cable {present}: sums {got[1]} after the switch")
    # wired after the switch: the first report carries this sample only
    for im in (img,):
        m = _callback_env(im, 0, 8)
        sent = []
        m.effect[WIRED_SEND] = lambda uc: sent.append(bytes(uc.mem_read(0x2300AE68, 8))) or 1
        m.w(SUM_Y, bytes(4))
        m.w(0x23020000, bytes([1, 0]) + struct.pack("<hh", 7, -3))
        m.run(MOTION_CB, {"r0": 0x23020000})
        k += 1
        if not sent or struct.unpack_from("<hh", sent[0], 2) != (7, -3) or m.sums() != (0, 0):
            F(f"abs wired: first report {sent[0].hex() if sent else None}, sums after {m.sums()}")
    return k


def check_static(stock, img, F):
    """No branch in the callback or the builder lands inside the rewritten runs (other than the moved wheel-0 target), and the pieces are where the ledger expects."""
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
    cs = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
    n = 0
    for lo, hi, body, allowed in ((BUILDER, 0x0E088B3C, (BUILD + 2, BUILD_END), {0x0E088AE2}), (MOTION_CB, 0x0E0707CA, (WIRED + 2, WIRED + 16), {WIRED + 16})):
        for im in (stock, img):
            for i in cs.disasm(bytes(im[lo - IMAGE_BASE:hi - IMAGE_BASE]), lo):
                if i.mnemonic.startswith(("b", "cb")) and i.op_str.startswith("#"):
                    t = int(i.op_str.split("#")[-1], 16)
                    n += 1
                    if body[0] <= t < body[1] and not (lo <= i.address < hi and body[0] <= i.address < body[1]) and t not in allowed and im is img:
                        F(f"abs: {i.address:#x} {i.mnemonic} lands inside the rewritten run at {t:#x}")
    pc = {i.address for i in cs.disasm(bytes(img[BUILD - IMAGE_BASE:BUILD_END - IMAGE_BASE]), BUILD)}
    if BUILD_HDR_RUN not in pc or 0x0E088AE2 not in pc:
        F("abs: the builder rewrite moved the instruction starts the ledger and the wheel-0 branch rely on")
    return n


# ------------------------------------------------------------------------------------------------ the link, end to end
def _dongle_images():
    out = []
    for name in ("patched_RXABS_RAD.hex", "patched_RXABSSOF_RAD.hex", "patched_RXSERVO_RAD.hex"):
        p = os.path.join(ROOT, name)
        if os.path.exists(p):
            out.append(p)
    return out


def _dongle(don_stock, don_pat):
    import rx_abs_patch as ra
    from dongle_emu import Dongle
    base, dimg = ra.load(don_pat)
    if dimg[ra.HOOK - base:ra.HOOK - base + 16] == ra.HOOK_OLD:
        return None                                                # no abs hook (RXSOF only)
    return Dongle(don_stock, patched={ra.HOOK: dimg[ra.HOOK - base:ra.HOOK - base + 16], ra.CAVE: dimg[ra.CAVE - base:]})


def e2e(img, F, don_stock, don_pats, rng, scenarios=40, out=print):
    """The real patched callback (real send, real queue put) and the real patched frame builder (real queue pop) on a slot timeline at 4 kHz, frames lost on the
    air or resent without a new build (no ACK), button frames from queue 0; each frame through the real receiver dispatcher of every RXABS-family build.
    Checks: every built frame carries the live totals and header 0x0A; queue 2 never holds more than one entry (no backlog); the receiver's deltas add up to the
    change of the totals between the first and the last frame it got; after the movement stops, the last frame built carries the final totals (nothing waits for
    the next movement)."""
    import unicorn.arm_const as C
    k = 0
    for dp in don_pats:
        d0 = _dongle(don_stock, dp)
        if d0 is None:
            out(f"  {os.path.basename(dp)}: no abs hook, skipped")
            continue
        frames = 0
        for sc in range(scenarios):
            d = _dongle(don_stock, dp)
            loss, noack, btn = rng.choice((0.0, 0.05, 0.3, 0.7)), rng.choice((0.0, 0.03, 0.3)), rng.choice((0.0, 0.05))
            m = _callback_env(img, 1, 8)
            del m.stubs[SEND]
            m.stubs[0x0E08937C + RUN] = 0
            m.w(0x2300B20E, [1, 1])                                # connected, link up: the enqueue accepts
            _queue_setup(m)
            tx = ty = 0
            first = last = None
            got = [0, 0]
            prev = last_built = None
            maxq = 0
            steps = rng.randrange(50, 300)
            for step in range(steps + 20):                         # the last 20 slots: no movement
                moving = step < steps and rng.random() < 0.85
                dx, dy = (rng.randrange(-300, 300), rng.randrange(-300, 300)) if moving else (0, 0)
                m.w(0x23020000, bytes([1 if moving else 0, 0]) + struct.pack("<hh", dx, dy))
                m.calls.clear()
                m.run(MOTION_CB, {"r0": 0x23020000})
                if m.fault:
                    F(f"abs e2e {os.path.basename(dp)} scenario {sc}: callback fault {m.fault}")
                    break
                if moving:
                    tx, ty = (tx + dx) & 0xFFFF, (ty + dy) & 0xFFFF
                if btn and rng.random() < btn:
                    _put(m, 0, bytes([rng.getrandbits(5)]))
                q2 = m.r(Q_BASE + 2 * Q_STRIDE, 4)
                n2 = 0 if q2[1] else ((q2[2] - q2[3]) % 8 or 8)
                maxq = max(maxq, n2)
                if prev is not None and rng.random() < noack:
                    frame = prev                                   # no ACK: the same frame again, nothing built
                else:
                    m.w(FRAME, bytes(16))
                    if m.run(BUILDER + RUN, {"r0": FRAME}) != 1:
                        prev = None
                        continue
                    frame = m.r(FRAME, 8)
                    if frame[0] != 7 or frame[2] != 0x0A or struct.unpack_from("<HH", frame, 4) != (tx, ty):
                        F(f"abs e2e scenario {sc} step {step}: frame {frame.hex()}, totals {tx:04x} {ty:04x}")
                    prev = frame
                    last_built = struct.unpack_from("<HH", frame, 4)
                if rng.random() < loss:
                    continue
                assert d.put_frame(bytes([7]) + frame[2:8])
                r, pushed = d.dispatch()
                frames += 1
                if len(pushed) != 1:
                    F(f"abs e2e scenario {sc} step {step}: the receiver pushed {len(pushed)} messages")
                    continue
                ddx, ddy = struct.unpack_from("<HH", pushed[0][1], 2)
                fx, fy = struct.unpack_from("<HH", frame, 4)
                if first is None:
                    first = (fx, fy)
                else:
                    got = [(got[0] + ddx) & 0xFFFF, (got[1] + ddy) & 0xFFFF]
                last = (fx, fy)
            k += 1
            if maxq > 1:
                F(f"abs e2e scenario {sc}: queue 2 held {maxq} entries (a backlog)")
            if first is not None and tuple(got) != ((last[0] - first[0]) & 0xFFFF, (last[1] - first[1]) & 0xFFFF):
                F(f"abs e2e {os.path.basename(dp)} scenario {sc} (loss {loss}, no ACK {noack}): deltas {got}, totals moved {last[0] - first[0]}, {last[1] - first[1]}")
            if steps and last_built != (tx, ty):
                F(f"abs e2e scenario {sc}: after the movement stopped the last frame carries {last_built}, the totals are {(tx, ty)}")
        out(f"  {os.path.basename(dp)}: {scenarios} scenarios, {frames} frames through the receiver dispatcher")
    return k


def dongle_reboot(don_stock, dp):
    """The receiver after a mouse reset: totals frames up to T, then the mouse restarts at 0 (the cable is unplugged, or the power switch). Returns
    [(old baseline, first new total, delta the receiver hands on)]."""
    out = []
    rng = random.Random(7)
    for _ in range(12):
        d = _dongle(don_stock, dp)
        bx, by = rng.getrandbits(16), rng.getrandbits(16)
        res = []
        for f in (struct.pack("<HH", bx, by), struct.pack("<HH", 12, 5)):
            d.put_frame(bytes([7, 0x0A, 0]) + f)
            res.append(struct.unpack_from("<hh", d.dispatch()[1][0][1], 2))
        out.append(((bx, by), (12, 5), res[1]))
    return out


# ------------------------------------------------------------------------------------------------ entry points
COVER = {}
NEED = {"motion, wheel 0": 50, "motion, wheel": 30, "keep-alive": 5, "fragment": 5, "none": 20, "token sent": 50, "no token (queue busy)": 30, "plug-in switch": 2}


def check(stock, img, F, verbose=True, e2e_scenarios=40):
    rng = random.Random(11)
    COVER.clear()
    n = {"static": check_static(stock, img, F), "callback": check_callback(stock, img, F, rng), "builder": check_builder(stock, img, F, rng),
         "plug": check_plug(stock, img, F)}
    dst = os.path.join(ROOT, "official-firmware", "54H_dongle_Cpurad_App_v01.09.02.05.hex")
    pats = _dongle_images()
    if pats:
        n["e2e"] = e2e(img, F, dst, pats[:1] if e2e_scenarios < 40 else pats, rng, e2e_scenarios, out=print if verbose else (lambda *_: None))
    for k, v in NEED.items():                                       # every check must have run the path it is about
        if COVER.get(k, 0) < v:
            F(f"abs: the checks reached '{k}' {COVER.get(k, 0)} times (need {v})")
    if verbose:
        print("abs checks: " + ", ".join(f"{a} {b}" for a, b in n.items()))
        print("   paths: " + ", ".join(f"{a} {b}" for a, b in sorted(COVER.items())))
    return sum(n.values())


def main(argv=None):
    import ko1_flash
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("show", "check", "dongle"))
    ap.add_argument("files", nargs="*")
    ap.add_argument("--mutations", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "show":
        stock = sp.load_image(a.files[0] if a.files else os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex"))
        from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS
        cs = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS)
        for addr, old, new, fn, why, _ in edits(stock):
            print(f"{fn:14s} {addr:#x} ({len(new)} bytes): {why}")
            for i in cs.disasm(new, addr):
                print(f"    {i.address:08x}  {i.mnemonic} {i.op_str}")
        print("cost:", COST)
        return 0
    if a.cmd == "dongle":
        dst = a.files[0]
        pats = a.files[1:] or _dongle_images()
        F = []
        print("link test, this module's frames through each receiver build:")
        stock = sp.load_image(os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex"))
        e2e(apply(stock), F.append, dst, pats, random.Random(5), 20)
        for f in F[:10]:
            print("FAIL:", f)
        for dp in pats:
            if _dongle(dst, dp) is None:
                continue
            rows = dongle_reboot(dst, dp)
            jumps = [r for r in rows if r[2] != (0, 0)]
            print(f"{os.path.basename(dp)}, mouse reset (totals restart at 0, baseline kept): {len(jumps)} of {len(rows)} resets hand on a jump, e.g. "
                  + ", ".join(f"baseline {r[0]} -> new {r[1]}: delta {r[2]}" for r in jumps[:3]))
        return 1 if F else 0
    stock, img = sp.load_image(a.files[0]), bytes(ko1_flash.load_hex(a.files[1])[1])
    fails = []
    check(stock, img, fails.append)
    for f in fails[:25]:
        print("FAIL:", f)
    print("RESULT:", "PASS" if not fails else f"FAIL ({len(fails)})")
    if a.mutations and not fails:
        bad = 0
        for mut in BROKEN:
            f = []
            check(stock, merge(img, apply(stock, mut), stock), f.append, verbose=False, e2e_scenarios=6)
            print(f"mutation {mut:7s}: {len(f):4d} failures" + ("" if f else "   <- NOT CAUGHT") + (f"  ({f[0][:90]})" if f else ""))
            bad += not f
        return 1 if bad else 0
    return 1 if fails else 0


def merge(img, mut, stock):
    """The image with this module's runs replaced by the mutated module's (other modules in `img` stay)."""
    out = bytearray(img)
    for a, o, n, *_ in edits(stock):
        out[a - IMAGE_BASE:a - IMAGE_BASE + len(n)] = mut[a - IMAGE_BASE:a - IMAGE_BASE + len(n)]
    return bytes(out)


if __name__ == "__main__":
    sys.exit(main())
