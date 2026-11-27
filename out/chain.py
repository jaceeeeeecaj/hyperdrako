#!/usr/bin/env python3
"""chain.py -- both real images in one closed loop (plan/24 step 1, first version): sensor -> SPI end -> decode -> motion callback -> radio queue ->
frame -> air (loss, channel) -> dongle radio interrupt -> ACK (its 0xAA grid correction) -> EGU -> dispatcher -> message thread -> HID report -> host poll.

Executed: the images' own code (mouse: SPI end, decode, motion callback, slot timer, radio interrupt; dongle: radio interrupt, slot timer, EGU
handler 0x23000E6C, message thread 0x23000998, IN complete, SOF). Modelled: TIMER020 of both (captures, clear, CC3 = wrap, compare events; CC values from
the registers the code writes), TIMER131's capture, the radio's events, the sensor's burst, the host. Kernel calls stubbed (heap, queue, semaphore).
NOT modelled: the CPU's time (every handler takes 0 us, nothing preempts: out/preempt.py), DPPI gating of the receiver, clock drift, pairing / search
(the link starts up), sleep, buttons, wheel. Air times are assumed (H): ADDRESS 14 us after START, 2 us a byte, 20 us to the ACK.

    chain.py [--us 500000] [--loss 0.05] [--ack-loss 0.05] [--period 125] [--read 125] [--mouse stock|c] [--dongle stock|c] [--compare] [--seed 1]
--compare: all four combinations on the same inputs; the trace (every frame and ACK on the air, every host report, with times) and the final RAM must be equal.
"""
import argparse, collections, os, random, struct, sys
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.dirname(HERE)]
import motion_patch as mp, motion_rows as mr, stockdiff as sd  # noqa: E402

TMR, RAD = 0x53028000, 0x5302C000


def AIR(f): return (6 + 8 * f[0] + 8 + 16) / 4            # us from ADDRESS to END at 4 Mbps (radio_link_capabilities.md: 6 bits length, the payload, 16 CRC; H: + 8 bits header)


class Dev(sd.Machine):
    def __init__(self, dev, sim, image=None):
        super().__init__(dev, b"")
        self.sim, self.t0, self.kind = sim, 0.0, dev
        if image is not None:
            n = max(self.n, getattr(image, "ramcode_end", 0) - self.ram)      # (a relinked image's RAM code can be longer than stock's block)
            self.uc.mem_write(image.base, bytes(image.buf)); self.uc.mem_write(self.ram, image.get(self.ram, n))
            self.snap = self.uc.mem_read(0x23000000, 0x40000)
        self.stubs, self.calls, self.msgs, self.heap = {}, collections.Counter(), collections.deque(), 0
        self.done, self.entry = False, 0

    def r8(self, a): return self.uc.mem_read(a, 1)[0]
    def r32(self, a): return struct.unpack("<I", self.uc.mem_read(a, 4))[0]
    def w(self, a, d): self.uc.mem_write(a, d)
    def w32(self, a, v): self.uc.mem_write(a, struct.pack("<I", v & 0xFFFFFFFF))

    def _mem(self, uc, acc, a, size, v, _):
        from unicorn import UC_MEM_WRITE
        if acc != UC_MEM_WRITE: return
        now = self.sim.now
        if TMR <= a < TMR + 0x1000:
            o = a - TMR
            scale = self.sim.drift if self.kind == "mouse" else 1.0
            if o == 0xC and v: self.t0 = now
            elif 0x40 <= o < 0x60 and v: self.w32(TMR + 0x540 + (o - 0x40), int((now - self.t0) / scale))
        elif a == 0x5F9A3040 and v: self.w32(0x5F9A3540, int(now - self.sim.sof0) % max(1, self.r32(0x5F9A354C)))
        elif a == 0x5F9A300C and v: self.sim.sof0 = now
        elif self.kind == "dongle" and a == 0x53025000 and v: self.sim.egu = True
        elif self.kind == "dongle" and a in (RAD, RAD + 8) and v == 1: self.sim.dongle_tx = True

    def _code(self, uc, a, size, _):
        if self.done: return
        if a == sd.RET:
            self.done = True; uc.emu_stop(); return
        if a in self.stubs and a != self.entry:
            self.calls[a] += 1
            v = self.stubs[a](self)
            if v is STOP:
                uc.reg_write(self.C.UC_ARM_REG_PC, sd.RET | 1); return
            lr = self.reg("lr")
            if v is not None: uc.reg_write(self.C.UC_ARM_REG_R0, v)
            uc.reg_write(self.C.UC_ARM_REG_PC, lr | 1)
            return
        self.steps += 1

    def call(self, entry, *args):
        C = self.C
        self.done, self.entry, self.steps = False, entry, 0
        for k, v in enumerate(args): self.uc.reg_write(getattr(C, f"UC_ARM_REG_R{k}"), v)
        self.uc.reg_write(C.UC_ARM_REG_SP, sd.SP); self.uc.reg_write(C.UC_ARM_REG_LR, sd.RET | 1); self.uc.reg_write(C.UC_ARM_REG_BASEPRI, 0)
        self.uc.emu_start(entry | 1, 0, count=60000)
        assert self.done, f"{self.kind} {entry:#x} did not return (pc {self.reg('pc'):#x})"
        self.sim.cost[self.kind, entry].append(self.steps)
        return self.reg("r0")


STOP = object()


class Sim:
    def __init__(self, mimg=None, dimg=None, period=125, read=125, loss=.0, ack_loss=.0, seed=1, start=3, drift=0.0, hdrift=0.0, bursts=False, outage=0.0, badch=0.0, hop=40, speed=None, cap=8, jitter=0.0, sub_us=12.0, arm_us=17.0, col_us=7.5, done_us=33.0, slow=0.0, hops=None):
        self.now, self.sof0, self.egu, self.dongle_tx, self.period, self.read = 0.0, 0.0, False, False, period, read
        self.cost = collections.defaultdict(list)
        self.rng, self.mrng = random.Random(seed), random.Random(seed + 1)
        self.loss, self.ack_loss, self.trace, self.sens, self.host = loss, ack_loss, [], [], []
        self.m, self.d = Dev("mouse", self, mimg), Dev("dongle", self, dimg)
        self.done_us, self.slow, self.waited = done_us, slow, 0                   # IN complete runs done_us after the collection (the usbd thread); `slow`: share of reports whose thread hop takes 60 us more
        self.sub_us, self.arm_us, self.col_us = sub_us, arm_us, col_us      # measured 2026-11-25 (chainstat): END -> submit at least 12 us, submit -> armed 17..19, collected 7.5 us after the SOF
        self.rxt, self.stage, self.armed_at = {}, [], 0.0
        self.speed, self.jitter, self.nread = speed, jitter, 0
        self.drift, self.hdrift, self.bursts, self.outage, self.badch = 1 + drift * 1e-6, 1 + hdrift * 1e-6, bursts, outage, badch    # ppm of the mouse's / the host's clock against the dongle's
        self.brng = random.Random(seed + 2); self.active, self.next_b, self.bad, self.next_o, self.out = True, 0.0, None, 0.0, False
        self.heap, self.stat = [], collections.Counter()
        m, d = self.m, self.d
        mr.mouse(m.w, "idle"); mr.dongle(d.w, "x")
        hops = bytes(hops or [2, 26, 40, 60, 76])            # (hops: the link's five channels; one channel five times = the dongle's single mode)
        for x, a in ((m, 0x2300B3A0), (d, 0x230083C6)): x.w(a, hops)
        for x in (m, d): x.w32(RAD + 0x708, hops[0])
        m.w(0x2300A95C, b"\0"); d.w(0x2300800A, b"\0"); d.w(0x23008423, hops[:1])
        n = hop
        m.w32(0x23009E8C, n); m.w32(0x23009E90, 0); d.w32(0x23006FA4, n); d.w32(0x23006FA8, 0)
        for i in range(7): m.w(0x2300B4E9 + 0x12A * i, bytes([0, 1, 0, 0, cap if i == 2 else 24, 12]))
        m.w(0x2300B207, b"\1"); d.w(0x23008417, b"\1")
        p = period
        m.w(0x2300A962, struct.pack("<H", p))
        for o, v in ((0x54C, p), (0x548, p - 0x11), (0x544, p - 0x10), (0x554, p - 0x2F), (0x558, p - 10), (0x540, 0), (0x550, 0)): m.w32(TMR + o, v)
        m.w(0x2300B394, b"\x08"); m.w(0x2300B399, b"\1"); m.w(0x2300B39D, b"\x08"); m.w(0x2300B1FE, b"\1"); m.w(0x2300B396, bytes([0, 4, 4])); m.w(0x2300A956, struct.pack("<H", 4000)); m.w(0x2300A958, b"\0\0")
        m.w(0x2300AAC7, b"\1"); m.w32(0x5F9A5108, 0); m.w(0x2300A94C, bytes(4)); m.w(0x23009D44, bytes(4)); m.w(0x23009C74, bytes(4)); m.w(0x2300AE88, b"\0"); m.w(0x2300AB84, b"\0"); m.w(0x2300B1F7, b"\0")
        m.w(0x2300B203, b"\0\0"); m.w(0x2300B172, b"\0\0"); m.w(0x2300B1F4, bytes(8))
        # dongle: link up, window
        d.w(0x23008018, struct.pack("<HH", 2 * p, p))
        for o, v in ((0x54C, 2 * p), (0x548, 2 * p - 0x14)): d.w32(TMR + o, v)
        d.w(sd.H + 0x189, b"\6"); d.w(0x23008414, b"\0\0"); d.w(0x2300841A, bytes(3)); d.w(0x23008418, b"\0\0"); d.w(0x230083CB, b"\0\0"); d.w(0x23008012, b"\0\0"); d.w(0x23006D4C, bytes(4))
        d.w(0x230083C0, bytes([0xFF, 0xFF, 1 if start else 0, 0, 1, 1])); d.w(0x23008004, b"\0\0"); d.w32(0x5F9A354C, 250); d.w32(0x23006E0C, 0x23000CD5)
        d.w(0x2300296C, struct.pack("<I", 0x0E0C3000)); d.w(0x2300814C, b"\0"); d.w32(0x23006D5C, 0)
        # stubs
        m.stubs = {0x0E07B370: lambda x: 0, 0x0E073844: lambda x: 0, 0x0E073384: lambda x: 0, 0x0E06E448: lambda x: 1, 0x0E068B64: lambda x: 0, 0x0E068B9C: lambda x: 0, 0x0E06B964: lambda x: 0,
                   0x23001D64: lambda x: self.lost("mouse"), 0x23001DFC: lambda x: 0}
        def qget(x):
            return x.msgs.popleft() if x.msgs else STOP
        def alloc(x):
            x.heap = (x.heap + 1) % 64
            return 0x2301C000 + 32 * x.heap
        def append(x):
            x.msgs.append(x.reg("r1"))
            if x.r8(x.reg("r1") + 5) == 2: self.rxq.append(self.rx_last)
            return 0
        def submit(x):
            self.pending = bytes(x.uc.mem_read(x.reg("r2"), 8))
            hop = 0 if getattr(self, "in_done", False) else self.sub_us + (60 if self.slow and self.brng.random() < self.slow else 0)
            self.sub_at = self.now + hop; self.armed_at = self.sub_at + self.arm_us
            self.sub_rx = self.rxq.popleft() if self.rxq else self.rx_last
            return 0
        d.stubs = {0x0E0BCFE8: alloc, 0x0E0C29CE: append, 0x0E0BBC6C: qget, 0x0E0C3064: lambda x: 0, 0x0E0BFF3C: submit, 0x0E0C2692: lambda x: 0, 0x23001098: lambda x: self.lost("dongle"), 0x23001570: lambda x: 0,
                   0x0E0B4A74: lambda x: 0, 0x0E0B1DCC: lambda x: 0}
        self.rxq = collections.deque()
        self.pending, self.rx_last, self.sub_at, self.sub_rx = None, 0.0, 0.0, 0.0
        # events: (time, order, name); timers are read from the registers
        import heapq
        self.hq, self.seq = heapq, 0
        self.q = []
        self.at(read / 2, self.sensor); self.at(random.Random(seed + 3).uniform(0, 125), self.sof)
        self.mfired, self.dfired = set(), set()
        self.m.t0, self.d.t0 = 0.0, -60.0

    def lost(self, who):
        self.stat[who + " link lost"] += 1
        raise RuntimeError(f"{who}: link lost at {self.now} us")

    def at(self, t, f, *a):
        self.seq += 1
        self.hq.heappush(self.q, (t, self.seq, f, a))

    # ---- sources
    def sensor(self):
        m = self.m
        k = self.mrng.random()
        dx, dy = (0, 0) if k < .3 else (self.mrng.randint(-40, 40), self.mrng.randint(-40, 40))
        if self.speed is not None:                         # a steady hand: `speed` counts a 125 us on average, whole counts (the sensor's own accumulation)
            import math
            a = self.now / 1e6 * 5.5 * 2 * math.pi; v = self.speed * (self.read / 125) * (1 + .5 * math.cos(2 * a))
            self.fx = getattr(self, "fx", 0.0) + v * math.cos(a) + self.mrng.gauss(0, .3); self.fy = getattr(self, "fy", 0.0) + v * math.sin(a) + self.mrng.gauss(0, .3)
            dx, dy = int(self.fx), int(self.fy); self.fx -= dx; self.fy -= dy
        if self.bursts:                                    # motion for 5..60 ms, then rest for 5..120 ms
            if self.now >= self.next_b:
                self.active = not self.active; self.next_b = self.now + self.brng.uniform(5e3, 6e4 if self.active else 1.2e5)
            if not self.active: dx = dy = 0
        if self.now > self.quiet: dx = dy = 0              # (the end: what is under way arrives)
        moved = bool(dx or dy)
        m.w(sd.OUTB + 1, bytes([0x80 if moved else 0, 0xB7]) + struct.pack("<hh", dx, dy))
        m.w32(0x5F9A5108, 1); m.w(0x2300AAC7, b"\1")
        m.call(0x0E06BA8C)
        m.call(0x0E0705F8, 0x2300A966)
        if moved: self.sens.append((self.now, dx, dy))
        self.nread += 1                                    # the read's hand-over is late by up to `jitter` us (uniform; 1 in 100 up to 4x that), the grid itself is not
        late = self.brng.uniform(0, self.jitter) * (4 if self.jitter and self.brng.random() < .01 else 1)
        self.at(max(self.now, (self.read / 2 + self.nread * self.read) * self.drift + late), self.sensor)

    def sof(self):
        d = self.d
        d.call(0x23001908)
        self.at(self.now + self.col_us, self.collect)
        self.at(self.now + 125 * self.hdrift, self.sof)

    def collect(self):
        d = self.d
        if self.pending is not None and d.r32(0x23006D4C) == 1 and self.armed_at <= self.now:      # the host takes what is armed
            r, self.pending = self.pending, None
            self.host.append((self.now, r)); self.trace.append(("host", self.now, r))
            self.stage.append((self.sub_rx, self.sub_at, self.armed_at, self.now))
            self.at(self.now + self.done_us, self.complete)
        self.thread()

    def complete(self):
        self.in_done = True
        self.d.call(0x23000838)
        self.in_done = False
        self.thread()

    def thread(self):
        self.d.call(0x23000998)

    def lossnow(self, ch, base):
        """outages: every 20..80 ms, all frames lost for 1..self.outage ms; badch: one channel with this loss, another one every 100 ms"""
        if self.now > self.quiet: return 0
        if self.outage and self.now >= self.next_o:
            self.out = not self.out; self.next_o = self.now + (self.brng.uniform(1e3, self.outage * 1e3) if self.out else self.brng.uniform(2e4, 8e4))
        if self.outage and self.out: return 1
        if self.badch and [2, 26, 40, 60, 76][int(self.now / 1e5) % 5] == ch: return max(base, self.badch)
        return base

    # ---- mouse slot timer
    def mouse_cc(self):
        """next (time, cc) of the mouse's timer"""
        m, out = self.m, []
        for cc, o in ((6, 0x558), (3, 0x54C)):
            v = m.r32(TMR + o)
            if cc == 3 or (0 < v < m.r32(TMR + 0x54C)):
                if cc not in self.mfired: out.append((m.t0 + v * self.drift, 0 if cc == 6 else 1, cc))
        return min(out)

    def dongle_cc(self):
        d, out = self.d, []
        p = d.r32(TMR + 0x54C)
        for cc, v in ((2, d.r32(TMR + 0x548)), (3, p)):
            if cc not in self.dfired:
                t = d.t0 + v
                out.append((t if t >= self.now - 1e-9 else (d.t0 + v if cc == 3 else t), cc))
        return min(out) if out else (1e18, 3)

    def mouse_slot(self, cc):
        m = self.m
        if cc == 6:
            self.mfired.add(6)
            m.w32(TMR + 0x158, 1); m.call(0x23003230)
        else:
            self.trace.append(("mslot", self.now, m.r8(0x2300B394), m.r32(RAD + 0x708), m.r32(0x23009E90))); self.mfired.clear(); m.t0 = self.now              # (CC3 clears the timer)
            tx = m.r8(0x2300B394) == 4
            ch = m.r32(RAD + 0x708)
            frame = None
            if tx:
                n = m.r8(0x2300B354)
                frame = bytes(m.uc.mem_read(0x2300B354, n + 2))
            m.w32(TMR + 0x14C, 1); m.call(0x23003230)
            if frame is not None:
                self.trace.append(("air", self.now, ch, frame)); self.stat["frames"] += 1
                self.at(self.now + 14 + AIR(frame), self.mouse_txend)
                ok = self.rng.random() >= self.lossnow(ch, self.loss)
                if ok: self.at(self.now + 14, self.d_address, ch, frame)

    def mouse_txend(self):
        m = self.m
        m.w32(RAD + 0x21C, 1); m.call(0x23001E58)

    # ---- dongle radio
    def d_address(self, ch, frame):
        d = self.d
        if d.r8(sd.H + 0x189) != 6 or d.r32(RAD + 0x708) != ch:
            self.stat["not heard (state / channel)"] += 1
            return
        d.w32(RAD + 0x20C, 1); d.call(0x230019D8)
        self.dfix()
        self.at(self.now + AIR(frame), self.d_end, frame)

    def dfix(self):
        """a handler moved the dongle's slot: its compares are ahead again"""
        self.dfired = {c for c in self.dfired if self.d.t0 + self.d.r32(TMR + (0x548 if c == 2 else 0x54C)) <= self.now}

    def d_end(self, frame):
        d = self.d
        if d.r8(sd.H + 0x189) != 6: return
        d.w(sd.H + 0x149, frame); self.rx_last = self.now
        d.w32(RAD + 0xE0C, 1); d.w32(RAD + 0xE10, d.r8(0x23008417)); d.w32(RAD + 0x218, 1)
        self.dongle_tx = False
        d.call(0x230019D8)
        self.dfix()
        if self.egu:
            self.egu = False
            d.call(0x23000E6C, 0)
            self.thread()
        if d.r8(sd.H + 0x189) == 4:
            n = d.r8(sd.H + 0x149)
            ack = bytes(d.uc.mem_read(sd.H + 0x149, n + 2))
            self.trace.append(("ack", self.now, ack)); self.stat["acks"] += 1
            t = self.now + 20 + 14 + AIR(ack)
            self.at(t, self.d_acked)
            if self.rng.random() >= self.lossnow(d.r32(RAD + 0x708), self.ack_loss): self.at(t + 2, self.m_ack, ack, d.r32(RAD + 0x708))

    def d_acked(self):
        d = self.d
        if d.r8(sd.H + 0x189) != 4: return
        d.w32(RAD + 0x218, 1); d.call(0x230019D8); self.dfix()

    def m_ack(self, ack, ch):
        m = self.m
        if m.r8(0x2300B394) != 6:
            self.stat["ACK too late for the mouse"] += 1; return
        m.w(0x2300B354, ack)
        m.w32(RAD + 0xE0C, 1); m.w32(RAD + 0xE10, m.r8(0x2300B207)); m.w32(RAD + 0x21C, 1); m.call(0x23001E58)
        self.mfired = {c for c in self.mfired if m.t0 + m.r32(TMR + (0x558 if c == 6 else 0x54C)) * self.drift <= self.now}

    def dongle_slot(self, cc):
        d = self.d
        if cc == 2:
            self.trace.append(("dslot", self.now, d.r8(sd.H + 0x189), d.r32(RAD + 0x708))); self.dfired.add(2); d.w32(TMR + 0x148, 1); d.call(0x230023B4)
        else:
            self.trace.append(("dwrap", self.now)); self.dfired.clear(); d.t0 = self.now
            d.w32(TMR + 0x14C, 1); d.call(0x230023B4)
        self.dfix() if cc == 2 else None

    def run(self, until):
        self.quiet = until - 6000
        while self.now < until:
            tm, _, cm = self.mouse_cc(); td, cd = self.dongle_cc()
            te = self.q[0][0]
            t = min(tm, td, te)
            self.now = max(self.now, t)
            if te <= tm and te <= td:
                _, _, f, a = self.hq.heappop(self.q); f(*a)
            elif tm <= td: self.mouse_slot(cm)
            else: self.dongle_slot(cd)
        return self

    def ages(self):
        """Each read's age at the host: the report in which the running sum of what arrived passes it (x and y sums together identify it when nothing is lost)."""
        seen, x, y, i, out = {}, 0, 0, 0, []
        cum, cx, cy = [], 0, 0
        for t, dx, dy in self.sens:
            cx += dx; cy += dy; cum.append((t, cx, cy))
        for t, r in self.host:
            dx, dy = struct.unpack_from("<hh", r, 2); x += dx; y += dy
            for j in range(i, min(i + 40, len(cum))):
                if cum[j][1:] == (x, y):
                    out += [t - c[0] for c in cum[i:j + 1]]; i = j + 1; break
        out.sort()
        return dict(age_p50=out[len(out) // 2], age_p99=out[int(len(out) * .99)], aged=f"{len(out)}/{len(cum)}") if out else {}

    def result(self):
        x = sum(struct.unpack_from("<h", r, 2)[0] for _, r in self.host); y = sum(struct.unpack_from("<h", r, 4)[0] for _, r in self.host)
        return dict(sensed=(sum(a[1] for a in self.sens), sum(a[2] for a in self.sens)), delivered=(x, y), reads=len(self.sens), reports=len(self.host), **self.ages(), hops=len(set(t[3] for t in self.trace if t[0] == 'mslot')), aa=dict(collections.Counter(t[2][3] for t in self.trace if t[0] == 'ack' and t[2][2] == 0xAA).most_common(5)), **self.stat)


def images():
    return {d: mp.build(d)[0] for d in ("mouse", "dongle")}


def ram_of(s, imgs):
    out = []
    for x in (s.m, s.d):
        r = bytearray(x.uc.mem_read(0x23000000, 0x40000)); r[sd.STK_LO - 0x23000000:sd.STK_HI - 0x23000000] = bytes(sd.STK_HI - sd.STK_LO)
        new, img = imgs[x.kind], mp.Img(x.kind)
        for k in range(len(img.buf)):
            if new.buf[k] != img.buf[k]:
                a = new.run(new.base + k)
                if a >= 0x23000000: r[a - 0x23000000] = 0
        out.append(bytes(r))
    return out


def compare(us, **kw):
    imgs = images(); ref = None; bad = []
    for mc in (0, 1):
        for dc in (0, 1):
            s = Sim(imgs["mouse"] if mc else None, imgs["dongle"] if dc else None, **kw)
            err = None
            try: s.run(us)
            except RuntimeError as e: err = str(e)
            got = (s.trace, s.host, ram_of(s, imgs), err)
            nm = f"mouse {'C' if mc else 'stock'}, dongle {'C' if dc else 'stock'}"
            if ref is None: ref = got; res = s.result(); res["end"] = err; first = s
            else:
                for what, a, b in zip(("trace", "host reports", "RAM", "end"), ref, got):
                    if a != b:
                        k = next((i for i, (p, q) in enumerate(zip(a, b)) if p != q), None) if a and b else None
                        det = (a[k], b[k]) if what in ("trace", "host reports") and k is not None else [hex(0x23000000 + i) for i in range(0x40000) if a[k][i] != b[k][i]][:5] if what == "RAM" and k is not None else (a, b) if what == "end" else (len(a), len(b))
                        bad.append(f"{nm}: {what} differs from all-stock: {str(det)[:300]}")
    return bad, res, len(ref[0]), first


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    for n, t, v in (("us", float, 100000), ("loss", float, .05), ("ack-loss", float, .05), ("period", int, 125), ("read", int, 125), ("seed", int, 1), ("drift", float, 0), ("hdrift", float, 0), ("outage", float, 0), ("badch", float, 0), ("hop", int, 40), ("speed", float, None), ("cap", int, 8)): ap.add_argument("--" + n, type=t, default=v)
    ap.add_argument("--bursts", action="store_true"); ap.add_argument("--compare", action="store_true"); ap.add_argument("--mouse", default="stock"); ap.add_argument("--dongle", default="stock"); ap.add_argument("--trace", type=int, default=0)
    a = ap.parse_args(); kw = dict(period=a.period, read=a.read, loss=a.loss, ack_loss=a.ack_loss, seed=a.seed, drift=a.drift, hdrift=a.hdrift, bursts=a.bursts, outage=a.outage, badch=a.badch, hop=a.hop, speed=a.speed, cap=a.cap)
    if a.compare:
        bad, res, n, _ = compare(a.us, **kw)
        print(f"{n} trace events", res); print("\n".join(bad) or "all four combinations equal"); sys.exit(bool(bad))
    i = images(); s = Sim(i["mouse"] if a.mouse == "c" else None, i["dongle"] if a.dongle == "c" else None, **kw)
    try: s.run(a.us)
    except RuntimeError as e: print(e)
    for x in s.trace[:a.trace]: print(x[0], round(x[1], 1), *[y.hex() if isinstance(y, bytes) else y for y in x[2:]])
    print(s.result())
